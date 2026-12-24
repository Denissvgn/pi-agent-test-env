"""The run directories below one results directory: how big they are, which of them may go, and removing one.

Everything here works on open directory descriptors and never follows a link: a link in a tree is measured
or removed as a link, and a name that turns into a link between two steps is refused. A removal first
renames the run directory to a hidden name and removes its seal (result.json, identity.json); only then does
it empty the tree. A run that is only half removed therefore has neither a run name nor a seal, and the next
prune finishes it. Before the rename a marker beside the hidden name records which directory prune hid, and it
goes last: a directory that only has such a name is never touched. Nothing in this module takes a lease or
reads a clock for the caller: `Context` holds what the caller observed.

`disk_bytes` is the space the tree occupies: the blocks that lstat reports (512 bytes each) for every
directory, file and link below and including the directory, a file with several names counted once. It
does not follow links and does not enter a directory on another device.
"""
import dataclasses
import datetime as dt
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import types
import uuid

import resources
import stage_control as controls

OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
RECORD_LIMIT = 8 * 1024 * 1024
MAX_DEPTH = 200
HUSK = re.compile(r'\.pruning-[0-9a-f]{32}')
MARKER = re.compile(r'\.pruning-[0-9a-f]{32}\.json')  # beside a hidden run: prune hid that directory itself
TOLERANCE = 300  # seconds that two timestamps of one run may disagree before the host clock is not trusted

# Why a run is never removed, as the report words it. A run with any of these is "protected".
REASONS = {
    'unsealed': 'it has no sealed result',
    'link': 'it is a link, not a directory',
    'other-owner': 'it belongs to another user',
    'other-device': 'it is on another file system than the results directory',
    'unreadable': 'it cannot be opened',
    'unreadable-tree': ('a directory in its tree cannot be opened, the tree is deeper than 200 levels or it changes '
                        'while it is read: give the owner access (chmod -R u+rwX on the run directory) or, if '
                        'this is the only reason shown, remove the run yourself'),
    'stages-damaged': ('its stages/ directory, a stage directory or a stage descriptor cannot be read completely, '
                       'has more than 256 stages, has no absolute lease path, or does not hold every stage that the '
                       'rest of the run names, so the lease that guards the run is not known: if you only lack access, give '
                       'yourself access and list the runs again; otherwise leave the run as it is, because no command '
                       'can tell whether later runs still need its files'),
    'cleanup-unconfirmed': ('its records say that a container was not confirmed gone, and the registry that could tell '
                            'what became of it is missing or not known: see whether a container of this run still '
                            'exists (`docker ps -a`), remove it, then, if this is the only reason shown, remove the run '
                            'yourself'),
    'record-damaged': 'a record of it (identity.json, result.json) is missing, damaged or not of a known form',
    'identity-mismatch': 'its name, its identity.json and its result disagree: it was moved, renamed or copied',
    'latest': 'the latest link names it',
    'latest-unknown': 'the latest link cannot be read',
    'experiment': 'it belongs to an experiment',
    'registry-pending': ('the host registry holds a record of it that is not released, which the next run settles, or '
                         'an owner-proof or application-helper record, which keeps it for good: do not remove or '
                         'change such a run yourself, later runs check its files and refuse to start without them'),
    'registry-unknown': 'the host registry cannot be read',
    'applying': 'an apply of its change is unfinished or its record cannot be read',
    'supervisor-active': 'the host lease of the run is held, so a supervisor may be working',
    'lease-unknown': ('the host lease of the run cannot be examined: see that the admission_lock_file in its '
                      'stages/*/descriptor.json is a plain file that you can read'),
    'clock': 'its times disagree or lie in the future, so the host clock cannot be trusted for it',
}


class StoreError(Exception):
    """A tree or a name is not safe to measure or remove; `reason` is a short stable word."""

    def __init__(self, message, reason='unsafe'):
        super().__init__(message)
        self.reason = reason


def error_name(exc):
    """The errno name of an OSError, for a record that must not carry a path."""
    return errno.errorcode.get(getattr(exc, 'errno', None) or 0, type(exc).__name__)


# Walking and removing a tree ---------------------------------------------------------------------

def _entries(fd, repair=False):
    """(name, lstat) of every entry of an open directory. With `repair` a directory of ours that its owner
    cannot list gets its owner bits back, once."""
    for attempt in (0, 1):
        try:
            with os.scandir(fd) as found:
                return [(entry.name, entry.stat(follow_symlinks=False)) for entry in found]
        except PermissionError:
            if attempt or not repair:
                raise
            os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | 0o700)
    return []


def _grant_owner(fd, name, info):
    """Give the owner rwx on the directory `name` of the open directory `fd`, which lstat saw as `info`.

    Where the platform can change the mode of the name itself (`follow_symlinks=False`), a name that was
    swapped for a link changes the link and nothing else. Elsewhere (Linux has no such chmod) the name is
    looked at once more right before the call. What remains there is the time between that look and the
    chmod: a name swapped for a link in that moment gives the owner access to the target, if it is ours,
    and changes nothing else; nothing is read or removed through it, because the open that follows refuses
    a link and the identity check refuses another directory."""
    mode = stat.S_IMODE(info.st_mode) | 0o700
    if os.chmod in os.supports_follow_symlinks:
        os.chmod(name, mode, dir_fd=fd, follow_symlinks=False)
        return
    now = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISDIR(now.st_mode) or (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):
        raise PermissionError(errno.EACCES, 'the directory was replaced')
    os.chmod(name, mode, dir_fd=fd)


def _open_child(fd, name, info, repair=False):
    """An open descriptor of the directory `name`, which must still be the one that lstat saw.

    With `repair` a directory of ours that its owner cannot open gets its owner bits back first."""
    try:
        try:
            child = os.open(name, OPEN_DIR, dir_fd=fd)
        except PermissionError:
            if not repair or info.st_uid != os.geteuid():
                raise
            _grant_owner(fd, name, info)
            child = os.open(name, OPEN_DIR, dir_fd=fd)
    except PermissionError as exc:
        raise StoreError(f'{name!r} cannot be opened ({error_name(exc)})', 'unreadable') from None
    except OSError as exc:
        raise StoreError(f'{name!r} is no longer a plain directory ({error_name(exc)})', 'changed') from None
    now = os.fstat(child)
    if (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):
        os.close(child)
        raise StoreError(f'{name!r} was replaced while it was read', 'changed')
    return child


def _walk(fd, device, strict, depth, seen, total):
    if depth > MAX_DEPTH:
        raise StoreError('the tree is deeper than %d levels' % MAX_DEPTH, 'too-deep')
    try:
        entries = _entries(fd)
    except OSError as exc:
        if strict:
            raise StoreError(f'a directory cannot be listed ({error_name(exc)})', 'unreadable') from None
        total['unreadable'] += 1
        return
    for name, info in entries:
        total['entries'] += 1
        if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
            if (info.st_dev, info.st_ino) in seen:
                continue
            seen.add((info.st_dev, info.st_ino))
        total['bytes'] += getattr(info, 'st_blocks', 0) * 512 if hasattr(info, 'st_blocks') else info.st_size
        if not stat.S_ISDIR(info.st_mode):
            continue
        if info.st_dev != device:
            if strict:
                raise StoreError('a directory of the tree is another file system (a mount)', 'other-device')
            total['mounts'] += 1
            continue
        try:
            child = _open_child(fd, name, info)
        except StoreError as exc:
            if strict or exc.reason != 'unreadable':
                raise
            total['unreadable'] += 1
            continue
        try:
            _walk(child, device, strict, depth + 1, seen, total)
        finally:
            os.close(child)


def walk(fd, strict=False):
    """`bytes` (disk_bytes of the tree below `fd`, the directory itself included), `entries`, `mounts`,
    `unreadable`. With `strict` a mount, a directory that cannot be listed, a change while reading or a
    tree deeper than MAX_DEPTH raises StoreError."""
    info = os.fstat(fd)
    total = {'bytes': getattr(info, 'st_blocks', 0) * 512 if hasattr(info, 'st_blocks') else info.st_size,
             'entries': 0, 'mounts': 0, 'unreadable': 0}
    _walk(fd, info.st_dev, strict, 0, set(), total)
    return total


def disk_bytes(path):
    """disk_bytes of the directory at `path`, which is opened without following a link."""
    fd = os.open(path, OPEN_DIR)
    try:
        return walk(fd)['bytes']
    finally:
        os.close(fd)


def _unlink(fd, name, directory=False):
    remove = (lambda: os.rmdir(name, dir_fd=fd)) if directory else (lambda: os.unlink(name, dir_fd=fd))
    try:
        remove()
    except PermissionError:
        # The parent is ours but not writable for its owner: give the owner write access, once.
        os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | 0o700)
        remove()


def _empty(fd, device, depth):
    if depth > MAX_DEPTH:
        raise StoreError('the tree is deeper than %d levels' % MAX_DEPTH, 'too-deep')
    for name, info in _entries(fd, repair=True):
        if stat.S_ISDIR(info.st_mode):
            if info.st_dev != device:
                raise StoreError('a directory of the tree is another file system (a mount)', 'other-device')
            child = _open_child(fd, name, info, repair=True)
            try:
                _empty(child, device, depth + 1)
            finally:
                os.close(child)
            _unlink(fd, name, directory=True)
        else:
            _unlink(fd, name)


def remove_contents(fd):
    """Remove everything below the open directory `fd`; links are removed, never followed."""
    _empty(fd, os.fstat(fd).st_dev, 0)


def remove_entry(parent_fd, name):
    """Remove `name` below an open directory: a directory with its tree, or a file or link by itself.

    Returns False when it was not there."""
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        _unlink(parent_fd, name)
        return True
    child = _open_child(parent_fd, name, info, repair=True)
    try:
        remove_contents(child)
    finally:
        os.close(child)
    _unlink(parent_fd, name, directory=True)
    return True


def remove_below(parent, name):
    """remove_entry for the entry `name` of the directory at `parent`, which is itself not followed."""
    fd = os.open(parent, OPEN_DIR)
    try:
        return remove_entry(fd, name)
    finally:
        os.close(fd)


# Score copies of one run ---------------------------------------------------------------------------

def _copies(attempt):
    return attempt.record.setdefault('score_copies', {'kept': False, 'removed': [], 'failed': [], 'stayed': []})


def keep_score_copy(attempt, name, reason):
    """Name a copy that stays in the run directory, and why."""
    _copies(attempt)['stayed'].append({'name': name, 'reason': reason})


def drop_score_copy(args, attempt, name, note=None):
    """Remove the copy `name` of the run directory unless --keep-score-copies asked to keep it.

    It never raises and never changes how the run ends: a copy that cannot be removed stays and is named
    in the record under score_copies (`failed` with the errno name, `stayed` with the reason) and on
    stderr. Every copy that stays is under `stayed`."""
    record = _copies(attempt)
    if getattr(args, 'keep_score_copies', False):
        record['kept'] = True
        if os.path.lexists(attempt.root / name):
            keep_score_copy(attempt, name, 'keep-score-copies')
        return
    try:
        with resources.deferred_interrupts():
            removed = remove_below(attempt.root, name)
    except (OSError, StoreError) as exc:
        cause = error_name(exc) if isinstance(exc, OSError) else exc.reason
        record['failed'].append({'name': name, 'error': cause})
        keep_score_copy(attempt, name, 'removal-failed')
        if note:
            if proof_binds(attempt.root) is not False:
                advice = (f'leave {name} and the rest of the run directory as they are: later runs under the same '
                          'lease check its files and refuse to start when one of them changed')
            elif cause in ('too-deep', 'unreadable', 'other-device', 'changed'):
                advice = (f'remove {name} from the run directory yourself: `runs prune` leaves a run whose tree '
                          'it cannot read in full')
            else:
                advice = (f'remove {name} from the run directory yourself, or fix the cause and let '
                          '`runs prune` remove it with the run')
            note(f'Could not remove {name} ({cause}); {advice}.')
        return
    if removed:
        record['removed'].append(name)


# What the caller observed --------------------------------------------------------------------------

@dataclasses.dataclass
class Context:
    """What `examine` needs from the host, observed once by the caller.

    results_fd/results_path: the open results directory and its canonical path. `lease`: the lease path
    that the command was given. `owned`: True while the caller holds that lease exclusively (a lease that
    the caller holds cannot be probed from the same process). `now`: seconds since the epoch.
    """
    results_fd: int
    results_path: Path
    lease: Path
    owned: bool
    now: float
    uid: int = dataclasses.field(default_factory=lambda: os.geteuid())
    device: int = 0
    experiment: bool = False
    latest_names: frozenset = frozenset()
    latest_idents: frozenset = frozenset()
    latest_unknown: bool = False
    _registries: dict = dataclasses.field(default_factory=dict)
    _unproven: dict = dataclasses.field(default_factory=dict)

    def __post_init__(self):
        self.device = os.fstat(self.results_fd).st_dev
        self.experiment = any(_present(folder / 'experiment.json')
                              for folder in (self.results_path, *self.results_path.parents))
        self.read_latest()

    def read_latest(self):
        """Which run the `latest` link names; a link that is broken still names a run by its last component."""
        self.latest_names, self.latest_idents, self.latest_unknown = frozenset(), frozenset(), False
        try:
            target = os.readlink('latest', dir_fd=self.results_fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            if exc.errno != errno.EINVAL:  # not a link: an ordinary entry named latest, which is no run
                self.latest_unknown = True
            return
        self.latest_names = frozenset(filter(None, {os.path.basename(target.rstrip('/')),
                                                    os.path.basename(os.path.normpath(target))}))
        try:
            info = os.stat('latest', dir_fd=self.results_fd)
            self.latest_idents = frozenset({(info.st_dev, info.st_ino)})
        except OSError:
            pass  # broken link: the name above is all there is

    def registry(self, lease):
        """('ok', texts of the records that keep a run), ('missing', []) or ('unknown', why) for the registry of a
        lease file."""
        key = os.path.realpath(lease)
        if key not in self._registries:
            self._registries[key] = _read_registry(key)
        return self._registries[key]

    def without_proof(self, lease):
        """The run directories whose owner proof is known to be missing in the registry of a lease file."""
        key = os.path.realpath(lease)
        if key not in self._unproven:
            import ownership_registry
            try:
                registry = ownership_registry.Registry(Path(key + '.registry'), create=False)
                self._unproven[key] = {os.path.realpath(record['runroot']) for record in registry.load(observe=True)
                                       if record.get('application_helper') is True and isinstance(record.get('runroot'), str)
                                       and _without_proof(registry, record)}
            except Exception:  # its records are not known, which `registry` says
                self._unproven[key] = set()
        return self._unproven[key]


def _present(path):
    """Whether something is at `path`. Only a missing path (or a missing parent) is absent: a path that cannot
    be looked at counts as present, so that an experiment that cannot be seen protects its runs."""
    try:
        os.lstat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _read_registry(lease):
    import ownership_registry
    import registry_diagnostics
    root = Path(lease + '.registry')
    try:
        os.lstat(root)
    except FileNotFoundError:
        return 'missing', []
    except OSError as exc:
        return 'unknown', error_name(exc)
    try:
        records = ownership_registry.Registry(root, create=False).load(observe=True)
        # Only the records that keep a run matter, and each is searched as text once for every run.
        return 'ok', [json.dumps(record) for record in records if _holds(record)]
    except Exception as exc:  # whatever fails while the registry is read: its records are not known
        return 'unknown', type(exc).__name__


def _helper_records(root, lease):
    """([(registry, record)] of the application helpers of the run directory `root`, whether every registry was read).

    The registries are those of the leases that the stages of the run name, and of `lease` when it is given."""
    try:
        fd = os.open(os.path.realpath(root), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return [], False
    try:
        stages, known = read_stages(fd)
    finally:
        os.close(fd)
    import ownership_registry
    here = os.path.realpath(root)
    rows = []
    leases = [value['admission_lock_file'] for value in stages] + ([lease] if lease is not None else [])
    for path in sorted({os.path.realpath(path) for path in leases}):
        if not _present(path + '.registry'):
            continue
        try:
            registry = ownership_registry.Registry(Path(path + '.registry'), create=False)
            records = registry.load(observe=True)
        except Exception:  # whatever fails while the registry is read: its records are not known
            known = False
            continue
        rows += [(registry, record) for record in records if record.get('application_helper') is True
                 and isinstance(record.get('runroot'), str) and os.path.realpath(record['runroot']) == here]
    return rows, known


def proof_published(root, lease=None):
    """Whether an owner proof about the run directory `root` is known to be published.

    That happens when the lease of the run closes, so such a run is over. A live run with a helper has a record in the
    registry, for which `proof_binds` says True, and no proof yet."""
    import application_owner_cleanup
    return any(os.path.lexists(application_owner_cleanup._index(registry, record))
               for registry, record in _helper_records(root, lease)[0])


# The section of REGISTRY-RECOVERY.md with the way out for a lease that is blocked for good.
BLOCKED_LEASE = 'When an application helper keeps the lease blocked'


def _whole_index(path):
    """Whether the index file of a proof is there and can be read: a full disk or a crash can leave an empty or cut one."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            return stat.S_ISREG(os.fstat(stream.fileno()).st_mode) and isinstance(json.loads(stream.read(1 << 20)), dict)
    except (OSError, ValueError, RecursionError):
        return False


def _without_proof(registry, record):
    import application_owner_cleanup
    return (os.path.lexists(application_owner_cleanup._custody_path(registry, record))
            and not _whole_index(application_owner_cleanup._index(registry, record)))


def proof_missing(root):
    """Whether the owner proof of the run directory `root` is known to be still missing.

    A run is sealed just before its proof is published, so a result that says PASS counts only with the proof: its
    runner still closes the lease, or it ended before it could publish the proof or take the result back."""
    return any(_without_proof(registry, record) for registry, record in _helper_records(root, None)[0])


def proof_binds(root, lease=None):
    """Whether an owner proof covers the run directory `root`: True, False, or None when that cannot be told.

    Such a proof records every file of the directory, and every later run under its lease refuses to start
    once one of them was added, changed or removed. It belongs to an application-helper record of the
    registry of a lease that a stage of the run names, or of `lease`, for a caller that knows one: a run
    without a stage names none. Nothing is created or changed."""
    rows, known = _helper_records(root, lease)
    return True if rows else False if known else None


def _holds(record):
    """A released record that proves something about a run is kept like an unreleased one."""
    return (record.get('status') != 'released' or record.get('application_helper') is True
            or record.get('schema') == 3 or 'owner_cleanup_contract' in record)


# Looking at one run --------------------------------------------------------------------------------

@dataclasses.dataclass
class Run:
    name: str
    path: str
    ident: tuple = ()
    run_id: str | None = None
    attempt_id: str | None = None
    started_at: str | None = None
    started: float | None = None
    outcome: str = 'UNKNOWN'
    exit_code: int | None = None
    sealed: bool = False
    size_bytes: int | None = None
    disk_bytes: int | None = None
    reasons: list = dataclasses.field(default_factory=list)

    @property
    def protected(self):
        return bool(self.reasons)

    def protect(self, reason):
        if reason not in self.reasons:
            self.reasons.append(reason)

    def row(self):
        """The run as `runs list` and the prune report print it."""
        return {'id': self.name, 'run_id': self.run_id, 'started_at': self.started_at, 'outcome': self.outcome,
                'sealed': self.sealed, 'size_bytes': self.size_bytes, 'disk_bytes': self.disk_bytes,
                'protected': list(self.reasons)}

    def candidate(self):
        """The dict that run_retention.select takes."""
        return {'id': self.name, 'started': self.started if self.started is not None else 0.0,
                'sealed': self.sealed, 'protected': self.protected}


def _read(fd, name):
    """The JSON of a regular file `name` below `fd`, and the modification time of that file."""
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_LIMIT:
            raise StoreError(f'{name} is not a regular file of a plausible size', 'record-damaged')
        data = b''
        while len(data) <= info.st_size:
            block = os.read(handle, 1024 * 1024)
            if not block:
                break
            data += block
    finally:
        os.close(handle)
    try:
        return json.loads(data), info.st_mtime
    except (ValueError, RecursionError):
        raise StoreError(f'{name} is not JSON', 'record-damaged') from None


def _time(value):
    """Seconds since the epoch of an ISO 8601 text with a zone, else None."""
    if not isinstance(value, str):
        return None
    try:
        moment = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo is not None else None


def _outcome_of(fd):
    try:
        summary, _ = _read(fd, 'summary.json')
    except (OSError, StoreError):
        return 'UNKNOWN', None
    if not isinstance(summary, dict) or not isinstance(summary.get('status'), str):
        return 'UNKNOWN', None
    return summary['status'], summary.get('exit_code') if type(summary.get('exit_code')) is int else None


MAX_STAGES = 256
# The log directories of stages. A project may hold a process.json of its own, so workspace/ is not asked.
STAGE_LOGS = re.compile(r'boundary|browser|preflight(-[0-9]+)?|(setup|agent|check)-[0-9]+-.*', re.DOTALL)


def read_stages(fd):
    """(descriptors of the stages of the run that could be read, whether every stage was read completely).

    Without stages/ there is no descriptor; whether that is right, `_stages_agree` asks the rest of the run.
    Anything else that cannot be read completely is not known: stages/ that is no directory or cannot be
    opened or listed, more than MAX_STAGES entries, an entry that is no directory, a stage directory that
    cannot be opened, a descriptor.json that is missing, unreadable or no object, or one whose
    admission_lock_file is not an absolute path (the runner writes one into every descriptor)."""
    try:
        info = os.stat('stages', dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return [], True
    except OSError:
        return [], False
    if not stat.S_ISDIR(info.st_mode):
        return [], False
    found = []
    try:
        stages = _open_child(fd, 'stages', info)
    except StoreError:
        return [], False
    try:
        try:
            entries = _entries(stages)
        except OSError:
            return [], False
        if len(entries) > MAX_STAGES:
            return [], False
        known = True
        for name, entry in entries:
            value = None
            if stat.S_ISDIR(entry.st_mode):
                try:
                    stage = _open_child(stages, name, entry)
                    try:
                        value, _ = _read(stage, 'descriptor.json')
                    finally:
                        os.close(stage)
                except (OSError, StoreError):
                    pass
            lease = value.get('admission_lock_file') if isinstance(value, dict) else None
            if isinstance(lease, str) and os.path.isabs(lease):
                found.append(value)
            else:
                known = False  # the other stages still say which leases the run had
    finally:
        os.close(stages)
    return found, known


def _rows(result, name):
    """The rows of `agents` or `checks` of a result; a list that is absent or malformed raises StoreError."""
    rows = result.get(name)
    if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get('logs'), str)
                                             and isinstance(row.get('process'), dict) for row in rows):
        raise StoreError(f'{name} of the result is not a list of stages', 'record-damaged')
    return rows


def _stages_agree(fd, result, found):
    """Whether `found` holds every stage that the rest of the run names: the agents and checks of the sealed
    result, the number of agent stages it attempted, and each log directory with a process.json.

    A check that names why it was not started has no stage. Stages that nothing names are no contradiction: a
    stage that was interrupted before it wrote a log leaves only its descriptor."""
    named = {row['logs'] for name in ('agents', 'checks') for row in _rows(result, name)
             if not row['process'].get('not_started')}
    for name, info in _entries(fd):
        if stat.S_ISDIR(info.st_mode) and STAGE_LOGS.fullmatch(name):
            child = _open_child(fd, name, info)
            try:
                if _has(child, 'process.json') is not False:
                    named.add(name)
            finally:
                os.close(child)
    attempted = result['invocation'].get('attempted_stages') if isinstance(result.get('invocation'), dict) else None
    if type(attempted) is not int:
        raise StoreError('the result does not say how many stages it attempted', 'record-damaged')
    return (named <= {value.get('label') for value in found}
            and attempted <= sum(value.get('kind') == 'agent' for value in found)
            and (bool(found) or not result.get('last_process')))


def _cleanup_confirmed(fd, result):
    """Whether the run says that every container it started is gone: the stages in the sealed result, how it
    ended, its relay network, and the receipts of the image probe, which the result does not repeat."""
    processes = [row['process'] for name in ('agents', 'checks') for row in _rows(result, name)]
    if result.get('last_process'):
        processes.append(result['last_process'])
    ending, network = result.get('termination'), result.get('network')
    if not isinstance(ending, dict) or 'cleanup_error' in (ending.get('reason'), ending.get('trigger')):
        return False
    relay = network.get('cleanup') if isinstance(network, dict) else None
    if relay is not None and not (isinstance(relay, dict) and relay.get('confirmed') is True):
        return False
    try:
        info = os.stat('image-probes', dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        info = None  # no image probe was started
    if info is not None:
        probes = _open_child(fd, 'image-probes', info)
        try:
            for name, _ in _entries(probes):
                receipt, _ = _read(probes, name)
                processes.append(receipt.get('process') if isinstance(receipt, dict) else None)
        finally:
            os.close(probes)
    return all(isinstance(process, dict) and process.get('cleanup_confirmed') is True for process in processes)


def _check_host(run, fd, path, context, result):
    """Reasons that come from the stages, the leases and the registries of the run."""
    import run_cleanup
    found, known = read_stages(fd)
    found = found if known else []
    confirmed = True
    if result is not None:  # a run without a sealed result is protected already
        try:
            known = known and _stages_agree(fd, result, found)
        except OSError:
            known = False
        except StoreError as exc:
            known = False
            if exc.reason == 'record-damaged':
                run.protect('record-damaged')
        try:
            confirmed = _cleanup_confirmed(fd, result)
        except (OSError, StoreError):
            confirmed = False
    if not known:
        run.protect('stages-damaged')
    recorded = {os.path.realpath(value['admission_lock_file']) for value in found}
    own = os.path.realpath(context.lease) if context.owned else None
    for lease in sorted(recorded | {os.path.realpath(context.lease)}):
        if lease != own:
            held = run_cleanup.lease_held(lease)
            if held is True:
                run.protect('supervisor-active')
            elif held is None:
                run.protect('lease-unknown')
        state, records = context.registry(lease)  # records: the texts of those that keep a run
        if state == 'unknown':
            run.protect('registry-unknown')
            continue
        if state == 'missing' and lease in recorded and not confirmed:
            run.protect('cleanup-unconfirmed')
        needles = [needle for needle in (run.run_id, run.name, str(path)) if needle]
        if any(needle in text for text in records for needle in needles):
            run.protect('registry-pending')
            if run.sealed and run.outcome == 'PASS' and os.path.realpath(path) in context.without_proof(lease):
                # Sealed as a pass whose proof is missing: not complete (see proof_missing).
                run.sealed, run.outcome, run.exit_code = False, 'RUNNING', None
                run.protect('unsealed')
    if not recorded and not confirmed:
        run.protect('cleanup-unconfirmed')  # no stage names the lease, so its registry is not known


APPLY_STATUSES = frozenset({'APPLIED', 'FAILED', 'INTERRUPTED'})


def examine(name, context, measure=True):
    """The Run that `name` below the results directory is, with every reason that protects it.

    Returns None only for an entry that is no run: a name that has vanished since the listing, a file or
    other non-directory, or a directory whose name is no run id and that has no identity.json. Every other
    outcome ends in a Run, and every error or default on the way ends in "protected": a look that fails, a
    record that is missing, unreadable or of another form, a part that is of another type or a link, a value
    that is absent, and a state that cannot be told. Nothing is created or changed; nothing is followed.
    A reason is only dropped where the code can name why the part is legitimately absent."""
    path = context.results_path / name
    run = Run(name=name, path=str(path))
    try:
        info = os.stat(name, dir_fd=context.results_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None  # gone since the listing
    except OSError:
        run.protect('unreadable')
        run.protect('unsealed')
        return run
    if stat.S_ISLNK(info.st_mode):
        run.protect('link')
        run.protect('unsealed')
        return run
    if not stat.S_ISDIR(info.st_mode):
        return None  # a file or another entry is no run directory
    run.ident = (info.st_dev, info.st_ino)
    if info.st_uid != context.uid:
        run.protect('other-owner')
    if info.st_dev != context.device:
        run.protect('other-device')
    try:
        fd = os.open(name, OPEN_DIR, dir_fd=context.results_fd)
    except OSError:
        run.protect('unreadable')
        run.protect('unsealed')
        return run
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != run.ident:
            run.protect('unreadable')
        if not uuid_name(name) and _has(fd, 'identity.json') is False:
            return None  # a directory that is no run at all
        result = _examine_records(run, fd, context)
        if measure:
            try:
                total = walk(fd)
                run.size_bytes = total['bytes']
                if total['unreadable']:
                    run.protect('unreadable-tree')
                if total['mounts']:
                    run.protect('other-device')
            except (OSError, StoreError):
                run.protect('unreadable-tree')
        _check_host(run, fd, path, context, result)
    finally:
        os.close(fd)
    if context.latest_unknown:
        run.protect('latest-unknown')
    if name in context.latest_names or run.ident in context.latest_idents:
        run.protect('latest')
    if context.experiment:
        run.protect('experiment')
    return run


def uuid_name(name):
    return controls.valid_id(name)


def _has(fd, name):
    """False when `name` is missing, True when something is there, None when that cannot be told."""
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _examine_records(run, fd, context):
    """Reasons that come from the records of the run. Returns its sealed result, or None without a valid one."""
    name = run.name
    try:
        identity, _ = _read(fd, 'identity.json')
    except (OSError, StoreError):  # missing, unreadable, a link or of another type, too large, not JSON
        identity = None
        run.protect('record-damaged')
    if identity is not None:
        if (not isinstance(identity, dict) or not controls.valid_id(identity.get('run_id'))
                or not controls.valid_id(identity.get('attempt_id'))):
            run.protect('record-damaged')
            identity = None
        else:
            run.run_id, run.attempt_id = identity['run_id'], identity['attempt_id']
            if run.run_id != name:
                run.protect('identity-mismatch')
    try:
        result, written = _read(fd, 'result.json')
    except FileNotFoundError:
        run.protect('unsealed')  # no seal: the run has not ended, or its supervisor was lost
        run.outcome, run.exit_code = _outcome_of(fd)
        _examine_apply(run, fd)
        return None
    except (OSError, StoreError):
        run.protect('unsealed')
        run.protect('record-damaged')
        _examine_apply(run, fd)
        return None
    valid = (isinstance(result, dict) and result.get('document_type') == 'run_result' and result.get('schema') == 2
             and result.get('sealed') is True and isinstance(result.get('status'), str)
             and identity is not None and result.get('run_id') == run.run_id
             and result.get('attempt_id') == run.attempt_id
             # every sealed result carries both keys; without them membership of an experiment is not known
             and 'experiment_id' in result and 'trial_id' in result)
    started = _time(result.get('started_at')) if isinstance(result, dict) else None
    finished = _time(result.get('finished_at')) if isinstance(result, dict) else None
    if not valid or started is None or finished is None:
        run.protect('unsealed')
        run.protect('record-damaged')
        _examine_apply(run, fd)
        return None
    run.sealed = True
    run.outcome = result['status']
    run.exit_code = result['exit_code'] if type(result.get('exit_code')) is int else None
    run.started_at, run.started = result['started_at'], started
    run.disk_bytes = result['disk_bytes'] if type(result.get('disk_bytes')) is int else None
    if result['experiment_id'] or result['trial_id']:
        run.protect('experiment')
    if started > context.now + TOLERANCE or finished < started or written < started - TOLERANCE:
        run.protect('clock')
    _examine_apply(run, fd)
    return result


def _examine_apply(run, fd):
    """A missing apply.json means that nothing was applied. Anything else must say that it ended."""
    try:
        record, _ = _read(fd, 'apply.json')
    except FileNotFoundError:
        return
    except (OSError, StoreError):
        run.protect('applying')
        return
    if not isinstance(record, dict) or record.get('status') not in APPLY_STATUSES:
        run.protect('applying')  # APPLYING, no status, or a status that is not known


# Scanning and removing ------------------------------------------------------------------------------

def listing(context, measure=True):
    """(runs oldest first, other entries counted, names of runs that are partly removed)."""
    runs, other, partial = [], 0, []
    for name in sorted(os.listdir(context.results_fd)):
        if name == 'latest':
            continue
        if HUSK.fullmatch(name) or MARKER.fullmatch(name):
            if HUSK.fullmatch(name) and _ours(context, name):
                partial.append(name)
            elif not MARKER.fullmatch(name) or _marker(context, name[:-5])[0] not in ('ours', 'empty'):
                other += 1  # not hidden by prune: left alone like every other entry
            continue
        run = examine(name, context, measure)
        if run is None:
            other += 1
        else:
            runs.append(run)
    runs.sort(key=lambda run: (run.started if run.started is not None else float('inf'), run.name))
    return runs, other, partial


def _restore(context, husk, name):
    """Give a hidden run its name back, if the name is free. True when it has it."""
    try:
        os.stat(name, dir_fd=context.results_fd, follow_symlinks=False)
        return False  # something else is there now
    except FileNotFoundError:
        pass
    except OSError:
        return False
    try:
        os.rename(husk, name, src_dir_fd=context.results_fd, dst_dir_fd=context.results_fd)
    except OSError:
        return False
    return True


def _marker(context, husk):
    """(state, identity) of the marker beside `husk`: absent, empty, foreign, or ours with (device, inode)."""
    try:
        fd = os.open(husk + '.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=context.results_fd)
    except FileNotFoundError:
        return 'absent', None
    except OSError:
        return 'foreign', None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            return 'foreign', None
        data = os.read(fd, 4097)
    finally:
        os.close(fd)
    if not data:
        return 'empty', None  # a prune that was killed while it wrote it: it hid nothing yet
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return 'foreign', None
    if (isinstance(value, dict) and set(value) == {'schema', 'document_type', 'hidden_as', 'device', 'inode'}
            and value['schema'] == 1 and value['document_type'] == 'run_prune_marker' and value['hidden_as'] == husk
            and type(value['device']) is int and type(value['inode']) is int):
        return 'ours', (value['device'], value['inode'])
    return 'foreign', None


def _mark(context, husk, ident):
    """Before a run is hidden as `husk`: the marker that says prune hid the directory `ident` (device, inode)."""
    body = json.dumps({'schema': 1, 'document_type': 'run_prune_marker', 'hidden_as': husk,
                       'device': ident[0], 'inode': ident[1]}).encode()
    fd = os.open(husk + '.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=context.results_fd)
    try:
        os.write(fd, body)
        os.fsync(fd)
    finally:
        os.close(fd)


def _unmark(context, husk):
    """Remove the marker of `husk` once nothing is hidden under that name; one that stays goes with the next prune."""
    try:
        os.unlink(husk + '.json', dir_fd=context.results_fd)
    except OSError:
        pass


def _ours(context, husk):
    """Whether prune hid the directory that is `husk` now: its marker names this very directory."""
    state, ident = _marker(context, husk)
    try:
        info = os.stat(husk, dir_fd=context.results_fd, follow_symlinks=False)
    except OSError:
        return False
    return state == 'ours' and stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == ident


def hidden(context):
    """The hidden names that a prune left to finish: its own hidden directories, and markers left without one."""
    names = set()
    for name in os.listdir(context.results_fd):
        if HUSK.fullmatch(name) and _ours(context, name):
            names.add(name)
        elif MARKER.fullmatch(name) and _marker(context, name[:-5])[0] in ('ours', 'empty'):
            try:
                os.stat(name[:-5], dir_fd=context.results_fd, follow_symlinks=False)
            except FileNotFoundError:
                names.add(name[:-5])
    return sorted(names)


def _hidden(message, husk):
    error = StoreError(message, 'partial')
    error.partial = husk
    return error


def finish_partial(context, names, removed, restored):
    """Finish the removals that were cut short, or give back a run that was hidden but is whole.

    Only a directory that prune hid itself is touched: its marker names that very directory. Anything else
    with such a name is left alone, and a marker whose directory is gone is removed. A hidden directory that
    still has its result.json lost nothing: it gets its run name back (its identity.json names it), and the
    rules decide again whether it goes. Every other one is emptied and removed. Returns the failures, one row
    each: whatever is wrong with one of them never stops the others."""
    failed = []

    def refuse(name, error, message):
        failed.append({'id': name, 'error': error, 'message': message, 'left': name})
    for name in names:
        try:
            try:
                info = os.stat(name, dir_fd=context.results_fd, follow_symlinks=False)
            except FileNotFoundError:
                if _marker(context, name)[0] in ('ours', 'empty'):
                    _unmark(context, name)  # killed before the rename or after the removal: nothing is hidden
                continue
            if not _ours(context, name):
                continue  # not hidden by prune
            child = _open_child(context.results_fd, name, info)
            try:
                try:
                    os.stat('result.json', dir_fd=child, follow_symlinks=False)
                    whole = True
                except FileNotFoundError:
                    whole = False
                identity = _read(child, 'identity.json')[0] if whole else None
            finally:
                os.close(child)
            if whole:
                run_id = identity.get('run_id') if isinstance(identity, dict) else None
                if not uuid_name(run_id):
                    refuse(name, 'record-damaged', f'{name} is a whole run whose identity.json names no run id')
                    continue
                with resources.deferred_interrupts():
                    if _restore(context, name, run_id):
                        restored.append(run_id)
                        _unmark(context, name)
                    else:
                        refuse(name, 'whole-run-hidden', f'{name} is the whole run {run_id}, which cannot be given its '
                                                         'name back: something else has the name, or the rename failed')
                continue
            with resources.deferred_interrupts():
                remove_entry(context.results_fd, name)
                removed.append(name)  # inside: a signal that was held is raised only after this line
                _unmark(context, name)
        except Exception as exc:
            cause = exc.reason if isinstance(exc, StoreError) else error_name(exc)
            refuse(name, cause, f'{name} could not be finished or given back ({cause})')
    return failed


def remove_run(context, chosen, done):
    """Remove the run `chosen` after looking at it again. Appends to `done` once the run is gone.

    Raises StoreError and nothing else. Its reason is `changed` when the run is no longer one that may go,
    an errno name when the system refused a step, and `partial` when the run is left hidden (`partial`
    names it). Before the rename nothing has changed whatever the reason; after it the run is either
    given its name back, or hidden: whole, with its seal, or without it and half emptied."""
    try:
        _remove_run(context, chosen, done)
    except OSError as exc:  # a step that no handler below knew, before anything was renamed
        raise StoreError(f'{chosen.name} was not removed ({error_name(exc)})', error_name(exc)) from None


def _remove_run(context, chosen, done):
    # The directory that was selected, not whatever has the name now.
    selected = types.SimpleNamespace(st_dev=chosen.ident[0], st_ino=chosen.ident[1], st_uid=context.uid, st_mode=0)
    fd = _open_child(context.results_fd, chosen.name, selected)
    try:
        # apply holds a shared lock on the run directory from before it reads the record until its record is
        # written: while it works the run is not removed, and once this lock is held no apply can begin. A file
        # system without locks gives no answer here; apply.json is then looked at again after the rename.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StoreError(f'{chosen.name} is in use by another command (apply?) and is left alone', 'busy') from None
        except OSError:
            pass  # no locks on this file system
        context.read_latest()  # what the link names now, not what it named when the run was selected
        now = examine(chosen.name, context, measure=False)
        if (now is None or not now.sealed or now.protected or now.ident != chosen.ident
                or now.attempt_id != chosen.attempt_id or now.started != chosen.started):
            why = ','.join(now.reasons) if now is not None and now.reasons else 'changed'
            raise StoreError(f'{chosen.name} is no longer a run that may be removed ({why})', 'changed')
        try:
            walk(fd, strict=True)
        except StoreError as exc:
            # The look that selected this run found a tree that could be read in full without repair.
            raise StoreError(f'{chosen.name} changed since it was looked at: {exc}', 'changed') from None
        with resources.deferred_interrupts():
            husk = '.pruning-' + uuid.uuid4().hex
            # The marker first: a prune that is killed after the rename finds what it hid by the marker, never
            # by a name alone, and leaves a directory that someone else gave such a name alone.
            try:
                _mark(context, husk, chosen.ident)
            except OSError as exc:
                if not isinstance(exc, FileExistsError):  # not ours to remove
                    _unmark(context, husk)
                raise StoreError(f'{chosen.name} cannot be marked for removal, so it is left whole ({error_name(exc)})',
                                 error_name(exc)) from None
            try:
                os.rename(chosen.name, husk, src_dir_fd=context.results_fd, dst_dir_fd=context.results_fd)
            except OSError as exc:
                _unmark(context, husk)
                raise StoreError(f'{chosen.name} cannot be renamed, so it is left whole ({error_name(exc)})',
                                 error_name(exc)) from None
            # From here the run has a hidden name and still its seal.
            try:
                there = os.stat(husk, dir_fd=context.results_fd, follow_symlinks=False)
                mine = os.fstat(fd)
                same = (there.st_dev, there.st_ino) == (mine.st_dev, mine.st_ino)
            except OSError:
                same = False
            if not same:
                # Another object had the name, or the check failed: put the object back and touch nothing.
                if _restore(context, husk, chosen.name):
                    _unmark(context, husk)
                    raise StoreError(f'{chosen.name} was replaced while it was removed', 'changed')
                raise _hidden(f'{chosen.name} could not be put back and is left whole, hidden as {husk}', husk)
            begun = Run(name=chosen.name, path='')
            _examine_apply(begun, fd)
            if begun.protected:
                # An apply began after the look and could not be kept out by a lock: give the name back.
                if _restore(context, husk, chosen.name):
                    _unmark(context, husk)
                    raise StoreError(f'an apply of {chosen.name} has begun: it is left whole', 'changed')
                raise _hidden(f'an apply of {chosen.name} has begun and the run could not be put back: it is whole, '
                              f'hidden as {husk}; the next prune gives it its name back', husk)
            try:
                os.unlink('result.json', dir_fd=fd)
            except OSError as exc:
                if _restore(context, husk, chosen.name):  # still sealed and whole: give it its name back
                    _unmark(context, husk)
                    raise StoreError(f'the seal of {chosen.name} cannot be removed ({error_name(exc)})',
                                     error_name(exc)) from None
                raise _hidden(f'the seal of {chosen.name} cannot be removed ({error_name(exc)}) and the run could '
                              f'not be put back: it is whole, hidden as {husk}; the next prune gives it its name back',
                              husk) from None
            try:
                _unlink(fd, 'identity.json')
                remove_contents(fd)
            except (OSError, StoreError) as exc:
                cause = error_name(exc) if isinstance(exc, OSError) else exc.reason
                raise _hidden(f'{chosen.name} is only partly removed ({cause}); it is hidden as {husk}', husk) from None
            os.close(fd)
            fd = None
            try:
                os.rmdir(husk, dir_fd=context.results_fd)
            except OSError as exc:
                raise _hidden(f'{chosen.name} is only partly removed ({error_name(exc)}); it is hidden as {husk}',
                              husk) from None
            _unmark(context, husk)
            done.append(chosen)
    finally:
        if fd is not None:
            os.close(fd)
