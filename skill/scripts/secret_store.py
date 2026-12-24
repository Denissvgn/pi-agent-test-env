"""Host-side store for model-endpoint keys.

Resolution order for a key named NAME: environment variable NAME, then the
owner-only file <store>/NAME. The store lives in the user's config directory,
never inside a project or a child mount. Values are never printed; status shows
only a short SHA-256 fingerprint so a user can confirm which key is active.
"""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
import errno
import getpass
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
import key_rules
import untrusted

NAME_RE = re.compile(r'[A-Z_][A-Z0-9_]*')
MAX_LEN = 4096
_diagnostic_values = ContextVar('diagnostic_values', default=None)


@contextmanager
def diagnostic_scope():
    """Keep resolved values available for redaction only during this command."""
    if _diagnostic_values.get() is not None:
        yield
        return
    token = _diagnostic_values.set(set())
    try:
        yield
    finally:
        _diagnostic_values.reset(token)


def remember_secrets(values):
    current = _diagnostic_values.get()
    if current is not None:
        current.update(value for value in values if value)


def diagnostic_secrets():
    return _diagnostic_values.get() or ()


class SecretError(RuntimeError):
    """A secret or its store is unusable. `reason` is a code from reasons.py; an unsafe store is the default.

    `remedy` is the next action for this cause, with the exact command and path; without it the table's text is used."""
    def __init__(self, message='', reason='secret-store-insecure', remedy=''):
        super().__init__(message)
        self.reason = reason
        self.remedy = remedy


def default_store() -> Path:
    if os.environ.get('PI_LAB_SECRETS_DIR'):
        return Path(os.environ['PI_LAB_SECRETS_DIR']).expanduser()
    base = os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
    new_dir = Path(base).expanduser() / 'pi-agent-test-env' / 'secrets'
    old_dir = Path(base).expanduser() / 'pi-agentic-development' / 'secrets'
    import lab_env  # which of the two names is there: lab_env.certainly_missing is the one test for it
    if lab_env.certainly_missing(new_dir) and not lab_env.certainly_missing(old_dir):
        return old_dir
    return new_dir


def _store(store) -> Path:
    return Path(store).expanduser() if store else default_store()


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise SecretError(f'Invalid secret name {name!r}: use an environment-variable style name such as UNSLOTH_API_KEY', 'invalid-secret')
    return name


def secret_path(name: str, store=None) -> Path:
    return _store(store) / check_name(name)


def clean_value(raw: str, remember=True) -> str:
    value = (raw or '').strip()
    if not value:
        raise SecretError('Empty secret; nothing stored', 'invalid-secret')
    if len(value) > MAX_LEN:
        raise SecretError(f'Secret longer than {MAX_LEN} characters; refusing', 'invalid-secret')
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise SecretError('Secret contains whitespace or control characters; paste only the key itself', 'invalid-secret')
    if remember:
        remember_secrets([value])
    return value


def require_length(value: str) -> None:
    """Refuse a key that is too short to be removed from output. The message never holds the key."""
    if not key_rules.redactable(value):
        raise SecretError(f'The key has fewer than {key_rules.MINIMUM_KEY_LENGTH} characters. A key this short is not removed from '
                          'output, because that would damage ordinary words, so it would stay readable in local evidence. Use a '
                          'longer key, or pass --allow-short-key to accept this', 'invalid-secret')


def fingerprint(value: str) -> str:
    """A short SHA-256 fingerprint of the key. A key that is too short to be removed from output gets none: its
    few characters are found from the fingerprint by trying them all."""
    if not key_rules.redactable(value):
        return SHORT_KEY
    return 'sha256:' + hashlib.sha256(value.encode()).hexdigest()[:10]


SHORT_KEY = f'none: fewer than {key_rules.MINIMUM_KEY_LENGTH} characters'


def _cause(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def _unreadable(path: Path, exc: OSError, folder: bool = False) -> SecretError:
    """The store or the key cannot be read. The path named is the one that is the cause: the folder when it cannot
    be opened, else the key file; a permission error gets the command that fixes it."""
    message = f'Secret store cannot be read: {path}: {_cause(exc)}'
    if isinstance(exc, PermissionError):
        mode = '700' if folder else '600'
        return SecretError(message, remedy=f'Give yourself access to {"the folder" if folder else "the key file"}: '
                                           f'chmod {mode} {untrusted.shell_quote(path)}')
    return SecretError(message)


def _cannot_change(path: Path, exc: OSError) -> SecretError:
    """The store cannot be created, written to or removed from; `path` is the folder."""
    message = f'Secret store cannot be changed: {path}: {_cause(exc)}'
    if isinstance(exc, PermissionError):
        return SecretError(message, remedy='Give yourself write access to the folder, or choose another store with '
                                           f'--secrets-dir or PI_LAB_SECRETS_DIR: chmod u+rwx {untrusted.shell_quote(path)}')
    return SecretError(message)


def _folder_without_search(fd: int) -> bool:
    """Is the open store folder the user's own, yet closed to its owner for looking up a name in it?"""
    info = os.fstat(fd)
    return info.st_uid == os.getuid() and not info.st_mode & stat.S_IXUSR


def _open_directory(directory: Path) -> int:
    """The store directory, opened without following a link."""
    try:
        return os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP) and os.path.islink(directory):
            raise SecretError(f'The secret store {directory} is a symbolic link; pass the directory it points to with '
                              '--secrets-dir or PI_LAB_SECRETS_DIR') from None
        raise


def _check_store(fd: int, directory: Path) -> None:
    """On the descriptor: the store belongs to the user and is open to nobody else."""
    info = os.fstat(fd)
    if info.st_uid != os.getuid():
        raise SecretError(f'The secret store {directory} belongs to another user; use a directory of your own '
                          'with --secrets-dir or PI_LAB_SECRETS_DIR')
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise SecretError(f'The secret store {directory} is open to other users (mode {mode:04o}); run: '
                          f'chmod 700 {untrusted.shell_quote(directory)}')


def _open_store(directory: Path, created: bool = False) -> int:
    """The checked store directory for a write. Only a directory that this process has just created gets its mode set."""
    fd = _open_directory(directory)
    try:
        if created:
            os.fchmod(fd, 0o700)
        _check_store(fd, directory)
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_value(name: str, store=None, remember=True) -> str:
    """The one reader of a stored key: '' when the store or the key is not there, else the checked value.

    Store and file are opened without following a link. On the open descriptors, both must belong to the current
    user and be open to nobody else, and the file must be a regular file with one link. Anything else raises
    SecretError with the path and the command that fixes it; the value is never part of a message. A store without
    the key is not looked at further: nothing is read from it."""
    directory = _store(store)
    path = directory / check_name(name)
    try:
        parent = _open_directory(directory)
    except (FileNotFoundError, NotADirectoryError):
        return ''
    except OSError as exc:  # a folder of the store cannot be looked at: not "no key" (Path.exists() says False or raises, by version)
        raise _unreadable(directory, exc, folder=True) from None
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return ''
        except OSError as exc:
            _check_store(parent, directory)
            if exc.errno == errno.ELOOP:
                raise SecretError(f'Secret file {path} is a symbolic link; store the key again with `secrets set {name}`') from None
            if _folder_without_search(parent):  # the folder is the cause, not the file in it
                raise _unreadable(directory, exc, folder=True) from None
            raise _unreadable(path, exc) from None
        with os.fdopen(fd, 'rb') as handle:
            _check_store(parent, directory)
            info = os.fstat(handle.fileno())
            mode = stat.S_IMODE(info.st_mode)
            if not stat.S_ISREG(info.st_mode):
                raise SecretError(f'Secret file {path} is not a regular file; store the key again with `secrets set {name}`')
            if info.st_uid != os.getuid():
                raise SecretError(f'Secret file {path} belongs to another user; store the key again with `secrets set {name}`')
            if mode & 0o077:
                raise SecretError(f'Secret file {path} is open to other users (mode {mode:04o}); run: '
                                  f'chmod 600 {untrusted.shell_quote(path)}')
            if info.st_nlink != 1:
                raise SecretError(f'Secret file {path} has {info.st_nlink} names (hard links); store the key again '
                                  f'with `secrets set {name}`')
            body = handle.read(MAX_LEN * 4 + 1)
    except OSError as exc:
        raise _unreadable(path, exc) from None
    finally:
        os.close(parent)
    again = (f'Store the key again, which replaces the file: `python3 "$SKILL_DIR/scripts/pi_lab.py" secrets set {name}`; '
             f'`secrets clear {name}` removes it.')
    if len(body) > MAX_LEN * 4:
        raise SecretError(f'Secret file {path} is longer than {MAX_LEN} characters', 'invalid-secret', again)
    try:
        return clean_value(body.decode('utf-8'), remember)
    except UnicodeDecodeError:
        raise SecretError(f'Secret file {path} is not UTF-8 text; store the key again with `secrets set {name}`',
                          'invalid-secret', again) from None


def read_secret(name: str, store=None) -> str:
    return read_value(name, store)


def write_secret(name: str, value: str, store=None) -> Path:
    """Write the key atomically and sync file and directory. An existing store keeps its mode: a wider one is refused.

    A store that cannot be made, opened or written to ends with a SecretError that names the folder and the command."""
    value = clean_value(value)
    path = secret_path(name, store)
    directory = path.parent
    try:
        directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(directory, 0o700)
            created = True
        except FileExistsError:
            created = False
    except OSError as exc:
        raise _cannot_change(directory, exc) from None
    try:
        parent = _open_store(directory, created)
    except PermissionError as exc:
        raise _unreadable(directory, exc, folder=True) from None
    tmp = f'.{name}.{os.getpid()}.tmp'
    try:
        mode = stat.S_IMODE(os.fstat(parent).st_mode)
        if not mode & stat.S_IWUSR:  # accepted for reading, but nothing can be stored in it: the person decides, nothing is changed
            raise SecretError(f'The secret store {directory} cannot be written to by you (mode {mode:04o}); nothing was stored',
                              remedy=f'Run: chmod u+w {untrusted.shell_quote(directory)}')
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(value)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                try:
                    os.unlink(tmp, dir_fd=parent)
                except FileNotFoundError:
                    pass
        except OSError as exc:
            raise _cannot_change(directory, exc) from None
    finally:
        os.close(parent)
    return path


def delete_secret(name: str, store=None) -> bool:
    """Remove the key file; True when it was there. A store that cannot be looked at or changed is an error, and
    nothing is reported as removed: only a store or key that is certainly not there means False."""
    directory = _store(store)
    check_name(name)
    try:
        parent = _open_directory(directory)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise _unreadable(directory, exc, folder=True) from None
    try:
        try:
            os.unlink(name, dir_fd=parent)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise _cannot_change(directory, exc) from None
        os.fsync(parent)
        return True
    finally:
        os.close(parent)


def has_terminal() -> bool:
    """True only when standard input is a terminal: a piped or closed input never waits for a prompt."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        with open('/dev/tty'):
            return True
    except OSError:
        return False


def prompt_secret(name: str) -> str:
    """Hidden input from the controlling terminal; never from a pipe by accident."""
    if not has_terminal():
        raise SecretError('No interactive terminal for hidden input. Run the command in your own terminal, '
                          'or pipe the key with --stdin (for example from a password manager).', 'invalid-secret')
    first = getpass.getpass(f'{name} (input hidden): ')
    second = getpass.getpass(f'Repeat {name}: ')
    if first.strip() != second.strip():
        raise SecretError('The two entries differ; nothing stored', 'invalid-secret')
    return clean_value(first)


def resolve_secret(name: str, store=None) -> tuple[str, str]:
    """Return (value, source) where source is 'env', 'store', or '' when missing."""
    check_name(name)
    value = os.environ.get(name, '').strip()
    if value:
        remember_secrets([value])
        return value, 'env'
    value = read_secret(name, store)
    if value:
        return value, 'store'
    return '', ''


def status(name: str, store=None) -> dict:
    path = secret_path(name, store)
    try:
        present = path.exists()
    except OSError:  # Python before 3.14 raises where 3.14 says False: a store that cannot be looked at has no key to report
        present = False
    result = {'name': name, 'store_path': str(path), 'env_set': bool(os.environ.get(name, '').strip()),
              'store_present': present, 'store_ok': None, 'active_source': None, 'fingerprint': None}
    try:
        value, source = resolve_secret(name, store)
        if result['store_present']:
            result['store_ok'] = True
    except SecretError as exc:
        value, source = (os.environ.get(name, '').strip(), 'env') if result['env_set'] else ('', '')
        result['store_ok'] = False
        result['store_error'] = str(exc)
        result['store_reason'] = exc.reason
        if exc.remedy:
            result['store_remedy'] = exc.remedy
    result['active_source'] = source or 'missing'
    result['fingerprint'] = fingerprint(value) if value else None
    return result


def read_stdin_secret() -> str:
    if sys.stdin.isatty():
        raise SecretError('--stdin expects piped input; for typing, omit --stdin to get a hidden prompt', 'invalid-secret')
    return clean_value(sys.stdin.read(MAX_LEN + 2))
