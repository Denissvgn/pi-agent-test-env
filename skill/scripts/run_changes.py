"""`diff` and `apply`: show the change of a sealed run and bring it into the project.

`apply` writes and deletes files in the caller's own project. It checks everything
first and writes after that, so a refusal changes nothing. The run
directory is data, not authority: the paths, links and hashes of changes.json are
checked against the copy in workspace/ and against the project before any of them
is used, and no link is followed in either tree. Both commands assume that no other
program edits the project while they work; what `apply` replaces or deletes is
compared with the record once more immediately before.
"""
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import sys
from typing import NamedTuple
import unicodedata
import uuid

import change_diff
from diagnostics import LabError
import provenance
import resources
import run_cleanup
import run_store
import workspace_patch

RECORD_LIMIT = 256 * 1024 * 1024
DIFF_LIMIT = 16 * 1024 * 1024
CHUNK = 1024 * 1024
LISTED = 20  # Paths that a failure message names before it points to apply.json.
VALUE = re.compile(r'[0-7]{4}:[0-9a-f]{64}')
LINK = 'symlink:'
# Never written, under any spelling and at any depth. The last one is the short name of .git on Windows volumes.
RESERVED = frozenset({'.git', '.pi-lab', '.pi-runtime', 'git~1'})
# Code points that HFS+ ignores in a name, so that a name with one of them can still open .git.
IGNORED = dict.fromkeys((*range(0x200c, 0x2010), *range(0x202a, 0x202f), *range(0x206a, 0x2070), 0xfeff))
KINDS = ((stat.S_ISREG, 'file'), (stat.S_ISDIR, 'directory'), (stat.S_ISLNK, 'link'))


def register(subparsers):
    diff = subparsers.add_parser('diff', help="Show a run's change as a unified diff against the project")
    _common(diff)
    diff.add_argument('--project', default='.', metavar='DIR',
                      help='Project that the run copied (default: %(default)s, the current directory)')
    view = diff.add_mutually_exclusive_group()
    view.add_argument('--stat', action='store_true', help='Print the changed lines per file only (default: off)')
    view.add_argument('--patch', metavar='FILE',
                      help='Write the diff to this new file (default: none, print it); an existing file is refused')
    diff.set_defaults(handler=_handler('run_diff', show))
    apply = subparsers.add_parser('apply', help="Apply a run's change to the project, or refuse and write nothing")
    _common(apply)
    apply.add_argument('--project', required=True, metavar='DIR', help='Project that the run copied (required)')
    apply.add_argument('--check', action='store_true',
                       help='Check everything, print the actions and write nothing (default: off)')
    apply.add_argument('--allow-failed', action='store_true',
                       help='Accept a run that did not end as PASS (default: off)')
    apply.add_argument('--yes', action='store_true',
                       help='Do not ask (default: off, ask on a terminal and refuse without one)')
    apply.set_defaults(handler=_handler('run_apply', apply_run))


def _lab():
    # pi_lab runs as __main__ from the command line; never import it a second time.
    for name in ('pi_lab', '__main__'):
        module = sys.modules.get(name)
        if callable(getattr(module, 'find_run_dir', None)):
            return module
    import pi_lab
    return pi_lab


def _common(parser):
    parser.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    parser.add_argument('--results-dir', default=_lab().default_runs_dir(),
                        help='Look up runs here (default: per-user runs directory)')
    parser.add_argument('--format', choices=['text', 'json'], default='text',
                        help='Print text or one JSON document ({text,json}, default: %(default)s)')


def _handler(kind, command):
    """Run a command; under --format json stdout carries one document, also when the command fails."""
    def handler(args):
        lab = _lab()
        report = {'schema': 1, 'document_type': kind}
        try:
            command(lab, args, report)
        except KeyboardInterrupt:
            if lab.json_output():
                failure = lab.interruption()
                lab.emit_document({**report, 'status': report.get('status', failure['status']),
                                   **{key: failure[key] for key in ('reason', 'remedy', 'exit_code')}})
            raise
        except Exception as exc:
            if lab.json_output():
                failure = lab.classify_failure(exc)
                lab.emit_document({**report, 'status': report.get('status', failure['status']),
                                   **{key: failure[key] for key in ('reason', 'remedy', 'exit_code')}})
            raise
        if lab.json_output():
            lab.emit_document({**report, 'exit_code': 0})
        return 0
    return handler


# Reading a tree without following a link ---------------------------------------------------------

class Look(NamedTuple):
    kind: str                # 'missing', 'file', 'link', 'directory' or 'other'
    value: str | None        # as tree_hashes() records it, when it was asked for
    exact: bool              # every name on the way is listed with this spelling
    blocker: tuple | None    # the parent that is not a directory, when there is one


def _kind(mode):
    return next((name for test, name in KINDS if test(mode)), 'other')


class Tree:
    """A directory tree read and changed relative to its open root; no component may be a link."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.listings = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        os.close(self.fd)

    @contextmanager
    def directory(self, parts):
        fd = os.dup(self.fd)
        try:
            for part in parts:
                child = workspace_patch.directory(fd, part)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def names(self, parts):
        if parts not in self.listings:
            with self.directory(parts) as fd:
                self.listings[parts] = frozenset(os.listdir(fd))
        return self.listings[parts]

    def look(self, parts, content=False) -> Look:
        exact = True
        for index in range(1, len(parts) + 1):
            with self.directory(parts[:index - 1]) as fd:
                kind, value = leaf(fd, parts[index - 1], content and index == len(parts))
            if kind == 'missing':
                return Look('missing', None, exact, None)
            exact = exact and parts[index - 1] in self.names(parts[:index - 1])
            if index < len(parts) and kind != 'directory':
                return Look('missing', None, exact, parts[:index])
        return Look(kind, value, exact, None) if parts else Look('directory', None, True, None)


def leaf(fd, name, content=True):
    """What `name` is in an open directory, with its recorded value when `content` is asked for."""
    try:
        kind = _kind(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return 'missing', None
    if not content or kind not in ('file', 'link'):
        return kind, None
    if kind == 'link':
        return kind, LINK + os.readlink(name, dir_fd=fd)
    with opened(fd, name) as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(CHUNK), b''):
            digest.update(block)
        return kind, f'{stat.S_IMODE(os.fstat(source.fileno()).st_mode):04o}:{digest.hexdigest()}'


@contextmanager
def opened(fd, name):
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(source, 'rb') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError(errno.EINVAL, 'not a regular file')
        yield file


# The record of the run ---------------------------------------------------------------------------

class Entry(NamedTuple):
    path: str
    parts: tuple
    before: str | None
    after: str | None


class Run(NamedTuple):
    root: Path
    result: dict
    entries: list
    omitted: dict


def fold(name: str) -> str:
    """One key for every spelling that a case-insensitive or Unicode-normalising file system may join."""
    plain = unicodedata.normalize('NFD', name.translate(IGNORED))
    return unicodedata.normalize('NFD', plain.casefold())


def cause(exc) -> str:
    return getattr(exc, 'strerror', None) or str(exc)


def shown(lab, parts) -> str:
    return lab.printable('/'.join(parts))


def is_reserved(part: str) -> bool:
    return fold(part).rstrip(' .') in RESERVED


def is_link(value) -> bool:
    return value is not None and value.startswith(LINK)


def is_executable(value) -> bool:
    return int(value[:4], 8) & 0o100 != 0


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError('a name occurs twice')
    return dict(pairs)


def read_record(root: Path, name: str):
    try:
        with Tree(root) as tree, opened(tree.fd, name) as source:
            body = source.read(RECORD_LIMIT + 1)
        if len(body) > RECORD_LIMIT:
            raise ValueError('it is too large')
        return json.loads(body, object_pairs_hook=_unique)
    except (OSError, ValueError, RecursionError) as exc:
        raise LabError(f'{name} of the run cannot be used: {cause(exc)}', 'change-record-invalid') from exc


def load_run(lab, args) -> Run:
    """The sealed run with its change; every path is checked before anything looks for it on disk."""
    root = lab.find_run_dir(args)
    if not root.is_dir():
        raise LabError('No run directory there: pass the directory that the run printed', 'run-not-found')
    if not os.path.lexists(root / 'result.json'):
        raise LabError(f'The run has no sealed result yet: {lab.printable(str(root))}', 'run-not-sealed')
    result = read_record(root, 'result.json')
    if not isinstance(result, dict) or result.get('sealed') is not True:
        raise LabError(f'The result of the run is not sealed: {lab.printable(str(root))}', 'run-not-sealed')
    require_proof(lab, root, result)
    mode = result.get('workspace_mode')
    if mode == 'IN_PLACE_ORIGINAL_FILES':
        raise LabError('This run worked in place: its changes are already in the project and nothing is left to '
                       'show or apply', 'run-not-applicable')
    status = lab.printable(str(result.get('status')))
    if getattr(args, 'allow_failed', None) is False and status != 'PASS':
        raise LabError(f'The run ended as {status}, not PASS', 'run-not-passed')
    if mode != 'isolated-copy' or result.get('changes') is None:
        raise LabError('This run recorded no change to a copy of a project', 'run-not-applicable')
    return Run(root, result, read_entries(lab, root), read_omitted(result['changes']))


def require_proof(lab, root: Path, result: dict):
    """Refuse a run whose result says PASS while its owner proof is missing."""
    if result.get('status') == 'PASS' and run_store.proof_missing(root):
        raise LabError(f'The owner proof of the run is not published, so its result does not count: {lab.printable(str(root))}',
                       'run-not-sealed', 'Wait for the run to end (`status`). If nothing works on it any more, use another run, '
                       f'and see REGISTRY-RECOVERY.md, "{run_store.BLOCKED_LEASE}".')


def read_entries(lab, root: Path) -> list:
    changes = read_record(root, 'changes.json')
    if not isinstance(changes, dict):
        raise LabError('changes.json of the run is not an object', 'change-record-invalid')
    entries = []
    for path in sorted(changes):
        entry, name = changes[path], lab.printable(path)
        parts = checked_parts(lab, path)
        if not isinstance(entry, dict) or set(entry) != {'before', 'after'} or entry['before'] == entry['after']:
            raise LabError(f'changes.json has a malformed entry: {name}', 'change-record-invalid')
        for value in entry.values():
            if value is not None and not (isinstance(value, str) and (VALUE.fullmatch(value) or is_link(value))):
                raise LabError(f'changes.json has a malformed value: {name}', 'change-record-invalid')
        entries.append(Entry(path, parts, entry['before'], entry['after']))
    return entries


def checked_parts(lab, path: str) -> tuple:
    """The components of a recorded path, refused unless the path is plain, relative and not reserved."""
    parts = tuple(path.split('/'))
    try:
        os.fsencode(path)
        encodable = '\0' not in path
    except UnicodeError:
        encodable = False
    if not encodable or any(part in ('', '.', '..') for part in parts):
        raise LabError(f'changes.json names a path that is not a plain path inside the project: {lab.printable(path)}',
                       'unsafe-change-path')
    # The runner never records a path below an excluded name, so such an entry did not come from a run.
    if any(is_reserved(part) or part in lab.EXCLUDES for part in parts):
        raise LabError(f'changes.json names a path in a reserved or excluded directory: {lab.printable(path)}',
                       'unsafe-change-path')
    return parts


def read_omitted(record) -> dict:
    """How many paths the change record leaves out, by rule."""
    try:
        rows = record['omitted']
        if record['schema'] != 1 or type(rows) is not list:
            raise ValueError
        rules = {}
        for row in rows:
            if type(row['rule']) is not str:
                raise ValueError
            rules[row['rule']] = rules.get(row['rule'], 0) + 1
        total = record.get('omitted_total', len(rows))
        if type(total) is not int or total < len(rows):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise LabError('The change summary of the run is malformed', 'change-record-invalid') from None
    return {'total': total, 'rules': dict(sorted(rules.items()))}


def check_summary(run: Run):
    """The entries agree with the counts in the sealed result and with one another."""
    counts = [run.result['changes'].get(name) for name in ('added', 'modified', 'deleted', 'mode_only', 'type_changed')]
    if any(type(count) is not int for count in counts) or sum(counts) != len(run.entries):
        raise LabError('changes.json does not have the number of entries that the sealed result states',
                       'change-record-invalid')
    index = {entry.parts: entry for entry in run.entries}
    for entry in run.entries:
        for end in range(1, len(entry.parts)):
            above = index.get(entry.parts[:end])
            if above and ((above.before and entry.before) or (above.after and entry.after)):
                raise LabError(f'changes.json has a file and something below it: {above.path!r}', 'change-record-invalid')


# The checks --------------------------------------------------------------------------------------

def check_protected(lab, run: Run):
    """No entry is a protected path, lies below one or is a parent of one, under any spelling."""
    plan = read_record(run.root, 'plan.json')
    facts = run.result.get('provenance')
    if not isinstance(plan, dict) or not isinstance(facts, dict) or provenance.digest(plan) != facts.get('plan_sha256'):
        raise LabError('plan.json is not the plan that the sealed result names, so the protected paths are unknown',
                       'change-record-invalid')
    try:
        # The sealed result repeats the link targets; a target that only one of the two names counts.
        names = [*lab.effective_protected(run.root, plan['protected_paths']),
                 *(row['path'] for row in run.result['protected_inputs'].get('link_targets', []))]
        protected = {tuple(fold(part) for part in PurePosixPath(name).parts): name for name in names}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, lab.controls.ControlError) as exc:
        raise LabError('The protected paths of the run cannot be read', 'change-record-invalid') from exc
    parents = {key[:end]: name for key, name in protected.items() for end in range(len(key))}
    for entry in run.entries:
        key = tuple(fold(part) for part in entry.parts)
        name = parents.get(key) or next((protected[key[:end]] for end in range(len(key) + 1) if key[:end] in protected), None)
        if name is not None:
            raise LabError(f'The change touches {lab.printable(entry.path)}, and the plan protects {lab.printable(name)}',
                           'protected-path')


def check_passages(lab, run: Run, workspace: Tree):
    """No entry changes what a link under a protected path passes through on its way, under any spelling.

    Files in a folder on the way may change. Refused are a file or link put where the way has a folder or
    nothing, a changed or deleted link, and deletions that would take such a folder out of the project."""
    try:
        # As for the link targets, the sealed result repeats the list; a row that only one of the two names counts.
        rows = [*lab.protected_passages(run.root), *run.result['protected_inputs'].get('link_passages', [])]
        ways = {tuple(fold(part) for part in PurePosixPath(row['path']).parts): (row['path'], str(row['state']))
                for row in rows}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, lab.controls.ControlError) as exc:
        raise LabError('The protected paths of the run cannot be read', 'change-record-invalid') from exc
    parents = {key[:end]: name for key, (name, _) in ways.items() for end in range(1, len(key))}

    def folder(parts):
        try:
            return workspace.look(parts).kind == 'directory'
        except OSError:  # a folder above it can no longer be read
            return False
    for entry in run.entries:
        key = tuple(fold(part) for part in entry.parts)
        placed = entry.after is not None
        name = parents.get(key) if placed else None
        for end in range(1, len(key) + 1):
            if key[:end] not in ways:
                continue
            way, state = ways[key[:end]]
            if state.startswith('link:'):
                broken = end == len(key) or placed
            elif state in ('directory', 'closed'):
                # Below a folder any change will do, as long as the folder stays.
                broken = (placed if end == len(key)
                          else not placed and not folder(entry.parts[:end]))
            else:
                broken = placed and (end < len(key) or state != 'file' or is_link(entry.after))
            if broken:
                name = way
        if name is not None:
            raise LabError(f'The change to {lab.printable(entry.path)} alters the way of a link under a protected '
                           f'path, at {lab.printable(name)}', 'protected-path')


def check_spellings(lab, run: Run, project: Tree):
    """No two recorded paths may be one path in the project."""
    seen = {}
    for entry in run.entries:
        for index, part in enumerate(entry.parts):
            parent = entry.parts[:index]
            for other in seen.setdefault((parent, fold(part)), []):
                if other != part and not _distinct(project, parent, other, part):
                    one, two = shown(lab, (*parent, other)), shown(lab, (*parent, part))
                    raise LabError(f'The change names {one} and {two}, which can be one path in this project',
                                   'unsafe-change-path')
            if part not in seen[parent, fold(part)]:
                seen[parent, fold(part)].append(part)


def _distinct(tree: Tree, parent: tuple, one: str, two: str) -> bool:
    """Whether the project certainly keeps the two names apart: they differ in case and it is case-sensitive."""
    one, two = unicodedata.normalize('NFD', one), unicodedata.normalize('NFD', two)
    if one == two or one.casefold() != two.casefold():
        return False
    while True:
        if tree.look(parent).kind == 'directory':
            names = tree.names(parent)
            for name in names:
                other = name.swapcase()
                if name.isascii() and other != name and other not in names:
                    return tree.look((*parent, other)).kind == 'missing'
        if not parent:
            return False  # No name to try it with: take the two for one path.
        parent = parent[:-1]


def check_workspace(lab, run: Run, workspace: Tree):
    """The copy still holds exactly what the record says the run left there."""
    for entry in run.entries:
        try:
            found = workspace.look(entry.parts, content=True)
        except OSError as exc:
            found = Look(f'unreadable: {exc.strerror}', None, True, None)
        # A directory in the place of a deleted file is a file that became a directory.
        same = (found.kind in ('missing', 'directory') or not found.exact) if entry.after is None \
            else found.exact and found.value == entry.after
        if not same:
            raise LabError(f'workspace/ of the run is not what changes.json recorded: {lab.printable(entry.path)} '
                           f'({found.kind} now)', 'workspace-changed')


def check_digest(lab, run: Run, project: Path):
    facts = run.result.get('provenance')
    expected = facts.get('source_sha256') if isinstance(facts, dict) else None
    if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
        raise LabError('The sealed result does not say which project state the run copied', 'change-record-invalid')
    if provenance.digest(lab.project_hashes(project)) != expected:
        raise LabError('The project is not in the state that the run copied', 'project-changed')


def check_entries(lab, run: Run, project: Tree):
    """Every path is in the project exactly as the run copied it, or absent when the run added it.

    The copy leaves files out (secret names, --exclude, ignored directories), and the record calls
    such a path "added" although the project has it. That is refused here, never overwritten."""
    index = {entry.parts: entry for entry in run.entries}
    for entry in run.entries:
        name = lab.printable(entry.path)
        found = project.look(entry.parts, content=entry.before is not None)
        if entry.before is not None:
            if not found.exact or found.value != entry.before:
                raise LabError(f'The project does not hold what the run copied: {name}', 'project-changed')
            continue
        if not found.exact and found.kind == 'missing':
            raise LabError(f'The change adds {name} below another spelling of a directory of the project',
                           'unsafe-change-path')
        if found.blocker is not None:
            above = index.get(found.blocker)
            if above is None or above.after is not None:
                blocker = shown(lab, found.blocker)
                raise LabError(f'The change adds {name} below {blocker}, which is a link or a file in the project',
                               'unsafe-change-path')
        elif found.kind == 'directory' and found.exact:
            _check_emptied(lab, project, entry.parts, index)
        elif found.kind != 'missing':
            raise LabError(f'The project already holds {name}, which the run did not copy', 'uncopied-path-exists')


def _check_emptied(lab, project: Tree, parts: tuple, index: dict):
    """The change deletes everything in this directory, so a file can take its place."""
    names = sorted(project.names(parts))
    for name in names:
        child = (*parts, name)
        if project.look(child).kind == 'directory':
            _check_emptied(lab, project, child, index)
        elif child not in index or index[child].after is not None:
            raise LabError(f'A file would replace a directory that holds {shown(lab, child)}, which the run did not '
                           'copy', 'uncopied-path-exists')
    if not names:
        raise LabError(f'A file would replace the empty directory {shown(lab, parts)}, which the change record does '
                       'not name', 'uncopied-path-exists')


def check_links(lab, run: Run, project: Tree, workspace: Tree):
    """A new link leads, without another link on the way, to a place inside the project that the run saw."""
    index = {entry.parts: entry for entry in run.entries}
    for entry in run.entries:
        if not is_link(entry.after):
            continue
        target = entry.after[len(LINK):]
        refuse = LabError(f'The change adds a link that is not safe to create: {lab.printable(entry.path)} -> '
                          f'{lab.printable(target)}', 'unsafe-change-path')
        here = entry.parts[:-1]
        if not target or '\0' in target or target.startswith('/'):
            raise refuse
        for step in target.split('/'):
            if step in ('', '.'):
                continue
            if step == '..':
                if not here:
                    raise refuse
                here = here[:-1]
                continue
            here = (*here, step)
            if is_reserved(step):
                raise refuse
            copied, own = workspace.look(here), project.look(here)
            changed = index.get(here)
            if 'link' in (copied.kind, own.kind if changed is None else None) or not (copied.exact and own.exact):
                raise refuse
            # In the project but not in the copy: the run never saw what the link would show.
            if copied.kind == 'missing' and own.kind != 'missing' and changed is None:
                raise refuse


def open_workspace(run: Run) -> Tree:
    try:
        return Tree(run.root / 'workspace')
    except OSError as exc:
        raise LabError(f'workspace/ of the run cannot be opened: {cause(exc)}', 'workspace-changed') from exc


def open_project(path: Path) -> Tree:
    try:
        return Tree(path)
    except OSError as exc:
        raise LabError(f'The project cannot be opened: {cause(exc)}', 'invalid-project') from exc


@contextmanager
def project_errors():
    """A project file or directory that cannot be read is the caller's to repair."""
    try:
        yield
    except OSError as exc:
        raise LabError(f'The project cannot be read: {cause(exc)}', 'project-unreadable') from exc


def project_path(lab, args, run: Run) -> Path:
    project = lab.checked_path(Path(args.project))
    if not project.is_dir() or project in (Path('/'), Path(os.path.expanduser('~')).resolve()):
        raise LabError(f'--project is not a usable project directory: {lab.printable(str(args.project))}', 'invalid-project')
    root = run.root.resolve()
    if project.is_relative_to(root) or root.is_relative_to(project):
        raise LabError('The project and the run directory lie inside one another', 'path-inside-project')
    return project


# What is done, and in which order ----------------------------------------------------------------

class Step(NamedTuple):
    action: str  # 'delete', 'modify' or 'add'
    entry: Entry

    def row(self):
        return {'action': self.action, 'path': self.entry.path}


def plan_steps(entries) -> tuple[list, list]:
    """The steps in the order in which they are done, and the entries that need none.

    First the deletions that make room for a new path, then the new content, then the other
    deletions. An entry whose only difference is a permission bit other than the executable
    bit needs no step: the other bits of a project file stay as they are."""
    deletions, writes, kept = [], [], []
    for entry in entries:
        if entry.after is None:
            deletions.append(Step('delete', entry))
        elif entry.before is None:
            writes.append(Step('add', entry))
        elif is_link(entry.before) != is_link(entry.after):
            deletions.append(Step('delete', entry))
            writes.append(Step('add', entry))
        elif not is_link(entry.after) and entry.before[5:] == entry.after[5:] \
                and is_executable(entry.before) == is_executable(entry.after):
            kept.append(entry)
        else:
            writes.append(Step('modify', entry))
    written = {step.entry.parts for step in writes}
    above = {parts[:end] for parts in written for end in range(1, len(parts) + 1)}

    def in_the_way(step):
        parts = step.entry.parts
        return parts in above or any(parts[:end] in written for end in range(1, len(parts)))

    return ([step for step in deletions if in_the_way(step)] + writes
            + [step for step in deletions if not in_the_way(step)]), kept


def count_steps(steps) -> dict:
    return {name: sum(step.action == action for step in steps)
            for name, action in (('added', 'add'), ('modified', 'modify'), ('deleted', 'delete'))}


def describe(lab, step: Step) -> str:
    entry, note = step.entry, ''
    if step.action != 'delete' and is_link(entry.after):
        note = ' (link to ' + lab.printable(entry.after[len(LINK):]) + ')'
    elif step.action == 'modify' and not is_link(entry.before) and is_executable(entry.before) != is_executable(entry.after):
        note = ' (executable)' if is_executable(entry.after) else ' (no longer executable)'
    return f'{step.action} {lab.printable(entry.path)}{note}'


def omitted_line(lab, omitted: dict, ending: str) -> str:
    rules = ', '.join(f'{lab.printable(rule)} {count}' for rule, count in omitted['rules'].items())
    listed = sum(omitted['rules'].values())
    more = f'; rules of the first {listed}' if listed < omitted['total'] else ''
    return f'The change record leaves out {omitted["total"]} path(s) ({rules}{more}){ending}'


# diff --------------------------------------------------------------------------------------------

def show(lab, args, report, own_patch=False):
    """`own_patch`: --patch is a file that the runner itself adds to its run, as `delegate` does."""
    run = load_run(lab, args)
    check_summary(run)
    project = project_path(lab, args, run)
    report.update(run_id=run.result.get('run_id'), run_dir=str(run.root), run_status=run.result.get('status'),
                  project=str(project), omitted=run.omitted)
    notices = []
    with open_workspace(run) as workspace, open_project(project) as tree:
        check_workspace(lab, run, workspace)
        files = None
        try:
            with project_errors():
                check_digest(lab, run, project)
                check_entries(lab, run, tree)
                files = build_diff(run, tree, workspace)
        except LabError as exc:
            if args.patch or exc.reason not in ('project-changed', 'uncopied-path-exists', 'unsafe-change-path'):
                raise
            notices.append(f'{exc}. The run keeps no copy of the original files, so only the changed paths are listed.')
    if files is not None:
        listed = sum(file['binary'] for file in files)
        if listed:
            notices.append(f'{listed} binary or very large file(s) are listed as changed without their content; '
                           'git apply refuses such a diff, `apply` does not.')
        _, kept = plan_steps(run.entries)
        if kept:
            notices.append(f'{len(kept)} path(s) differ only in permission bits that a diff does not show.')
    if run.omitted['total']:
        notices.append(omitted_line(lab, run.omitted, '; they are not in the diff.'))
    body = None if files is None else b''.join(file.pop('text') for file in files)
    if args.patch:
        target = write_patch(lab, Path(args.patch) if own_patch else output_path(lab, run.root, args.patch, 'patch'), body)
        if target.is_relative_to(project):
            notices.append(f'{lab.printable(str(target))} is inside the project: `apply` sees a changed project until '
                           'you move it.')
    if lab.json_output():
        text = None
        if body is not None and not args.patch and not args.stat:
            try:
                text = body.decode('utf-8')
            except UnicodeDecodeError:
                notices.append('The diff is not UTF-8 text and is not in this document; write it with --patch.')
        report.update(status='SHOWN' if files is not None else 'PATHS_ONLY', files=files, patch=text,
                      patch_file=str(target) if args.patch else None, notices=notices,
                      paths=[step.row() for step in sorted_steps(run)])
        return
    for notice in notices:
        lab.note(notice)
    if files is None:
        write_out(''.join(describe(lab, step) + '\n' for step in sorted_steps(run)).encode('utf-8', 'backslashreplace'))
    elif args.stat:
        write_out(stat_text(lab, files).encode('utf-8', 'backslashreplace'))
    elif args.patch:
        print(f'Wrote {lab.printable(str(target))}')
    else:
        write_out(visible(lab, body) if sys.stdout.isatty() else body)


def sorted_steps(run: Run) -> list:
    return sorted(plan_steps(run.entries)[0], key=lambda step: step.entry.parts)


def build_diff(run: Run, project: Tree, workspace: Tree) -> list:
    files = []
    for entry in run.entries:
        sides = []
        for tree, value in ((project, entry.before), (workspace, entry.after)):
            sides.append(None if value is None else read_side(tree, entry, value))
        old, new = sides
        # A file that became a link, or a link that became a file, is a deletion and an addition.
        pairs = [(old, None), (None, new)] if old and new and is_link(entry.before) != is_link(entry.after) else [(old, new)]
        for left, right in pairs:
            if left == right:
                continue
            files.append({'path': entry.path, 'change': 'added' if left is None else 'deleted' if right is None else 'modified',
                          **change_diff.file_diff(entry.path, left, right)})
    return files


def read_side(tree: Tree, entry: Entry, value: str):
    """The mode and content that a diff shows for one side; the content is the one that was checked."""
    if is_link(value):
        return '120000', os.fsencode(value[len(LINK):])
    with tree.directory(entry.parts[:-1]) as fd, opened(fd, entry.parts[-1]) as source:
        content = source.read(DIFF_LIMIT + 1)
    mode = '100755' if is_executable(value) else '100644'
    if len(content) > DIFF_LIMIT:
        return mode, b'\0' + value[5:].encode()  # Too large to compare by line: shown like a binary file.
    if hashlib.sha256(content).hexdigest() != value[5:]:
        raise LabError(f'A file changed while the diff was made: {entry.path!r}', 'project-changed')
    return mode, content


def stat_text(lab, files) -> str:
    lines = []
    for file in files:
        change = 'binary' if file['binary'] else f'+{file["insertions"]} -{file["deletions"]}'
        lines.append(f' {lab.printable(file["path"])} | {change} ({file["change"]})\n')
    lines.append(f' {len(files)} file(s) changed, {sum(file["insertions"] for file in files)} insertion(s), '
                 f'{sum(file["deletions"] for file in files)} deletion(s)\n')
    return ''.join(lines)


def visible(lab, body: bytes) -> bytes:
    """The diff for a terminal: control characters of the files are written out, not sent."""
    text = body.decode('utf-8', 'backslashreplace')
    return '\n'.join('\t'.join(lab.printable(cell) for cell in line.split('\t'))
                     for line in text.split('\n')).encode('utf-8', 'backslashreplace')


def write_out(body: bytes):
    """Bytes to stdout; a reader that stops early (`| head`) is no failure."""
    sys.stdout.flush()
    raw = getattr(sys.stdout, 'buffer', None)
    if raw is None:
        sys.stdout.write(body.decode('utf-8', 'backslashreplace'))
        return
    try:
        raw.write(body)
        raw.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def output_path(lab, root: Path, name: str, what: str) -> Path:
    """The path of a new output file. It is never in a run directory, this one or another: later runs may check every
    file there, and `runs prune` removes them, also from a run that it has hidden."""
    path = Path(name).expanduser()
    path = path.parent.resolve() / path.name
    for folder in path.parents:
        if (run_store.HUSK.fullmatch(folder.name) or os.path.exists(folder) and os.path.samefile(folder, root)
                or run_cleanup.run_identity(folder) is not None):
            raise LabError(f'The {what} file would be inside a run directory: {lab.printable(str(path))}', 'output-invalid',
                           'Choose a file outside every run directory.')
    return path


def write_patch(lab, path: Path, body: bytes) -> Path:
    try:
        file = open(path, 'xb')
    except FileExistsError:
        raise LabError(f'The patch file already exists and is not overwritten: {lab.printable(str(path))}', 'output-exists',
                       'Choose another --patch file or remove the existing one.') from None
    except (OSError, ValueError) as exc:
        raise LabError(f'The patch file cannot be created: {cause(exc)}', 'output-invalid',
                       'Choose a --patch file in an existing, writable directory.') from None
    try:
        with file:
            file.write(body)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


# apply -------------------------------------------------------------------------------------------

@contextmanager
def hold_run(lab, args):
    """A shared lock on the run directory, from before apply reads any record until it has written its own.

    `runs prune` takes an exclusive lock on the same directory before it removes the run, so a run is never
    applied and removed at once. A run that cannot be found or opened is left to load_run to refuse; a file
    system without locks gives no lock, and prune looks at apply.json again after its rename."""
    fd = None
    try:
        fd = os.open(lab.find_run_dir(args), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (OSError, LabError):
        pass
    try:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LabError('Another command is working on this run directory: `runs prune` may be removing it',
                               'run-busy') from None
            except OSError:
                pass
        yield
    finally:
        if fd is not None:
            os.close(fd)


def apply_run(lab, args, report):
    workspace_patch.check_capabilities()
    with hold_run(lab, args):
        _apply_run(lab, args, report)


def _apply_run(lab, args, report):
    run = load_run(lab, args)
    check_unbound(run)
    project = project_path(lab, args, run)
    report.update(run_id=run.result.get('run_id'), run_dir=str(run.root), run_status=run.result.get('status'),
                  project=str(project), omitted=run.omitted)
    with open_workspace(run) as workspace, open_project(project) as tree:
        if not args.check:
            lock(tree)
        check_all(lab, run, project, tree, workspace)
        steps, kept = plan_steps(run.entries)
        counts = count_steps(steps)
        report.update(counts=counts, permissions_not_applied=[entry.path for entry in kept])
        if not lab.json_output():
            for step in steps:
                print(describe(lab, step))
            if kept:
                print(f'{len(kept)} path(s) differ only in permission bits other than the executable bit; '
                      'these bits are not applied.')
            if run.omitted['total']:
                print(omitted_line(lab, run.omitted, '; they are not applied.'))
        if args.check:
            report.update(status='CHECKED', actions=[step.row() for step in steps])
            if not lab.json_output():
                print(f'Checked, nothing written: {count_text(counts)}')
            return
        if not args.yes:
            confirm(lab, project, counts)
            # The question may have been open for a long time.
            tree.listings.clear()
            workspace.listings.clear()
            check_all(lab, run, project, tree, workspace)
        write_changes(lab, run, project, tree, workspace, steps, report)


def check_unbound(run: Run):
    """apply.json goes into the run directory: never into one that an owner proof covers, as later runs check it."""
    bound = run_store.proof_binds(run.root)
    if bound is not False:
        raise LabError('An owner proof covers every file of this run directory, so apply writes nothing there: later '
                       'runs under its lease would refuse to start' if bound else 'Whether an owner proof covers '
                       'this run directory cannot be told, so apply writes nothing there', 'run-owner-proof')


def count_text(counts: dict) -> str:
    return ' '.join(f'{name}={count}' for name, count in counts.items())


def lock(tree: Tree):
    """One apply at a time for a project. The lock is on the directory itself and leaves no file."""
    try:
        fcntl.flock(tree.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise LabError('Another apply is writing to this project', 'project-busy') from None
    except OSError:
        pass  # A file system without locks: the checks before each write still hold.


def check_all(lab, run: Run, project: Path, tree: Tree, workspace: Tree):
    """Everything that can refuse the change. Nothing is written before this returns."""
    check_protected(lab, run)
    check_passages(lab, run, workspace)
    check_summary(run)
    with project_errors():
        check_spellings(lab, run, tree)
    check_workspace(lab, run, workspace)
    with project_errors():
        check_digest(lab, run, project)
        check_entries(lab, run, tree)
        check_links(lab, run, tree, workspace)


def confirm(lab, project: Path, counts: dict):
    if lab.json_output() or sys.stdin is None or not sys.stdin.isatty():
        raise LabError('apply writes into the project and was not confirmed; pass --yes', 'confirmation-required')
    print(f'Apply to {lab.printable(str(project))} ({count_text(counts)})? [y/N] ', end='', file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in ('y', 'yes'):
        raise LabError('Not confirmed, nothing was written', 'confirmation-required')


class Interrupted(Exception):
    pass


def check_interrupt():
    """Interrupts are held while files are written; stop between two steps when one is waiting."""
    if signal.sigpending() & resources.INTERRUPT_SIGNALS:
        raise Interrupted


class Writer:
    """The write phase. `done` grows only after a step is complete, so it is true at any stop."""

    def __init__(self, project: Tree, workspace: Tree, steps: list):
        self.project, self.workspace, self.steps = project, workspace, steps
        self.done, self.temporary, self.created, self.removed = [], {}, [], []
        self.current = None

    def run(self):
        for step in self.steps:
            if step.action != 'delete':
                check_interrupt()
                self.current = step
                self.prepare(step)
        for index, step in enumerate(self.steps):
            check_interrupt()
            self.current = step
            if step.action == 'delete':
                self.delete(step)
            else:
                self.place(step)
            self.done.append(step)
        self.current = None
        for parts in self.emptied(step.entry for step in self.steps if step.action == 'delete'):
            # Only a directory that this change emptied and that the run's copy no longer has.
            if parts not in self.removed and self.workspace.look(parts).kind != 'directory':
                self.remove_directory(parts)

    def prepare(self, step):
        """Write the new content beside its destination, in the nearest directory that exists."""
        entry, base = step.entry, ()
        while len(base) < len(entry.parts) - 1 and self.project.look(entry.parts[:len(base) + 1]).kind == 'directory':
            base = entry.parts[:len(base) + 1]
        name = '.pi-apply-' + uuid.uuid4().hex
        with self.project.directory(base) as target:
            self.temporary[entry.parts] = (base, name)
            if is_link(entry.after):
                os.symlink(entry.after[len(LINK):], name, dir_fd=target)
                return
            output = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target)
            digest = hashlib.sha256()
            with os.fdopen(output, 'wb') as file, self.workspace.directory(entry.parts[:-1]) as origin, \
                    opened(origin, entry.parts[-1]) as source:
                for block in iter(lambda: source.read(CHUNK), b''):
                    check_interrupt()
                    digest.update(block)
                    file.write(block)
                file.flush()
                os.fchmod(file.fileno(), new_mode(entry))
                os.fsync(file.fileno())
        # What was copied is what was checked, even if the copy changed in between.
        if digest.hexdigest() != entry.after[5:]:
            raise OSError(errno.EIO, 'the copy in the run directory changed while it was read')

    def expect(self, fd, step, value):
        kind, found = leaf(fd, step.entry.parts[-1])
        if found != value or (value is None and kind != 'missing'):
            raise OSError(errno.EBUSY, 'the project changed while the change was applied')

    def delete(self, step):
        parts = step.entry.parts
        with self.project.directory(parts[:-1]) as fd:
            self.expect(fd, step, step.entry.before)
            os.unlink(parts[-1], dir_fd=fd)
            os.fsync(fd)

    def place(self, step):
        parts = step.entry.parts
        if step.action == 'add' and self.project.look(parts).kind == 'directory':
            for below in self.emptied(done.entry for done in self.done if done.action == 'delete'):
                if below[:len(parts)] == parts and not self.remove_directory(below):
                    raise OSError(errno.ENOTEMPTY, 'the directory that the file replaces is not empty')
        for end in range(1, len(parts)):
            with self.project.directory(parts[:end - 1]) as fd:
                try:
                    os.mkdir(parts[end - 1], 0o755, dir_fd=fd)
                    self.created.append(parts[:end])
                except FileExistsError:
                    pass  # Opened below without following a link.
        base, name = self.temporary[parts]
        with self.project.directory(base) as source, self.project.directory(parts[:-1]) as target:
            self.expect(target, step, step.entry.before if step.action == 'modify' else None)
            os.rename(name, parts[-1], src_dir_fd=source, dst_dir_fd=target)
            del self.temporary[parts]
            os.fsync(target)

    def emptied(self, entries) -> list:
        """The directories above the entries, the deepest first."""
        return sorted({entry.parts[:end] for entry in entries for end in range(1, len(entry.parts))},
                      key=lambda parts: (-len(parts), parts))

    def remove_directory(self, parts) -> bool:
        try:
            with self.project.directory(parts[:-1]) as fd:
                os.rmdir(parts[-1], dir_fd=fd)
        except OSError:
            return False  # Not empty, or not ours to remove.
        self.removed.append(parts)
        return True

    def clean(self) -> list:
        """Remove what an incomplete apply left behind; returns the temporary files that could not be removed."""
        left = []
        for base, name in self.temporary.values():
            try:
                with self.project.directory(base) as fd:
                    os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass
            except OSError:
                left.append('/'.join((*base, name)))
        # A directory made for a file that was not placed is empty; every other one stays.
        for parts in reversed(self.created):
            if self.remove_directory(parts):
                self.removed.remove(parts)
                self.created.remove(parts)
        return left


def new_mode(entry: Entry) -> int:
    """The permission bits of the written file.

    A new file gets the bits of the copy without write access for others and without special bits. An
    existing file keeps its own bits; only a changed executable bit is taken over, for those who may read."""
    after = int(entry.after[:4], 8)
    if entry.before is None or is_link(entry.before):
        return after & 0o755 | 0o600
    mode = int(entry.before[:4], 8) & 0o777
    if is_executable(entry.before) == is_executable(entry.after):
        return mode
    return mode | (mode & 0o444) >> 2 if is_executable(entry.after) else mode & ~0o111


def write_changes(lab, run: Run, project: Path, tree: Tree, workspace: Tree, steps: list, report: dict):
    record = run.root / 'apply.json'
    writer = Writer(tree, workspace, steps)
    started = lab.now()

    def state(status, error=None, left=()):
        done = len(writer.done)
        return {'status': status, 'counts': count_steps(writer.done), 'applied': [step.row() for step in writer.done],
                'not_applied': [step.row() for step in steps[done:]],
                'created_directories': ['/'.join(parts) for parts in writer.created],
                'removed_directories': ['/'.join(parts) for parts in writer.removed],
                'temporary_files_left': list(left), 'error': error, 'started_at': started,
                'finished_at': None if status == 'APPLYING' else lab.now()}

    def save(value):
        lab.save(record, {**report, **value})

    with resources.deferred_interrupts():
        # Written first: a run directory that cannot hold the record is found before the project changes,
        # and after a crash the record says that an apply was under way.
        try:
            save(state('APPLYING'))
        except OSError as exc:
            raise LabError(f'apply.json cannot be written, so nothing was applied: {cause(exc)}', 'apply-failed') from exc
        status, error, left = 'APPLIED', None, []
        try:
            writer.run()
        except Interrupted:
            status, error = 'INTERRUPTED', 'interrupted'
        except OSError as exc:
            status = 'FAILED'
            where = f' at {lab.printable(writer.current.entry.path)}' if writer.current else ''
            error = f'{cause(exc)}{where}'
        except BaseException as exc:
            status, error = 'FAILED', type(exc).__name__
            raise
        finally:
            if status != 'APPLIED':
                left = writer.clean()
            final = state(status, error, left)
            report.update(final)
            unsaved = None
            try:
                save(final)
            except (OSError, LabError) as exc:
                unsaved = exc
        outcome = outcome_text(lab, writer, steps, left)
        if unsaved is not None:
            raise LabError(f'apply.json could not be updated and is not valid ({cause(unsaved)}). Apply ended as '
                           f'{status}. {outcome}', 'apply-failed')
        if status == 'FAILED':
            raise LabError(f'The change was not applied completely: {error}. {outcome} See {lab.printable(str(record))}',
                           'apply-failed')
        if status == 'INTERRUPTED':
            lab.note(f'Interrupted. {outcome} See {lab.printable(str(record))}')
        elif not lab.json_output():
            print(f'Applied: {count_text(final["counts"])}')
            print(f'Record: {lab.printable(str(record))}')
    if status == 'INTERRUPTED':
        raise KeyboardInterrupt


def outcome_text(lab, writer: Writer, steps: list, left) -> str:
    """Which steps were done and which were not, in one or two sentences."""
    def names(rows):
        text = ', '.join(describe(lab, step) for step in rows[:LISTED])
        return (text or 'nothing') + (f' and {len(rows) - LISTED} more' if len(rows) > LISTED else '')
    text = f'Applied: {names(writer.done)}. Not applied: {names(steps[len(writer.done):])}.'
    if left:
        text += f' Temporary files that could not be removed: {", ".join(lab.printable(name) for name in left)}.'
    return text
