"""Host-side store for model-endpoint keys.

Resolution order for a key named NAME: environment variable NAME, then the
owner-only file <store>/NAME. The store lives in the user's config directory,
never inside a project or a child mount. Values are never printed; status shows
only a short SHA-256 fingerprint so a user can confirm which key is active.
"""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
import getpass
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
import key_rules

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
    """A secret or its store is unusable. `reason` is a code from reasons.py; an unsafe store is the default."""
    def __init__(self, message='', reason='secret-store-insecure'):
        super().__init__(message)
        self.reason = reason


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


def clean_value(raw: str) -> str:
    value = (raw or '').strip()
    if not value:
        raise SecretError('Empty secret; nothing stored', 'invalid-secret')
    if len(value) > MAX_LEN:
        raise SecretError(f'Secret longer than {MAX_LEN} characters; refusing', 'invalid-secret')
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise SecretError('Secret contains whitespace or control characters; paste only the key itself', 'invalid-secret')
    remember_secrets([value])
    return value


def require_length(value: str) -> None:
    """Refuse a key that is too short to be removed from output. The message never holds the key."""
    if not key_rules.redactable(value):
        raise SecretError(f'The key has fewer than {key_rules.MINIMUM_KEY_LENGTH} characters. A key this short is not removed from '
                          'output, because that would damage ordinary words, so it would stay readable in local evidence. Use a '
                          'longer key, or pass --allow-short-key to accept this', 'invalid-secret')


def fingerprint(value: str) -> str:
    return 'sha256:' + hashlib.sha256(value.encode()).hexdigest()[:10]


def _check_file(path: Path) -> None:
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise SecretError(f'Secret file must be a regular file, not a symlink: {path}')
    if hasattr(os, 'getuid') and st.st_uid != os.getuid():
        raise SecretError(f'Secret file is owned by another user: {path}')
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise SecretError(f'Secret file is readable by group/others; run: chmod 600 {path}')


def read_secret(name: str, store=None) -> str:
    path = secret_path(name, store)
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ''
    except OSError as exc:  # a folder of the store cannot be looked at: not "no key" (Path.exists() says False or raises, by version)
        raise SecretError(f'Secret store cannot be read: {path}: {exc.strerror or type(exc).__name__}') from None
    _check_file(path)
    return clean_value(path.read_text(encoding='utf-8'))


def write_secret(name: str, value: str, store=None) -> Path:
    value = clean_value(value)
    path = secret_path(name, store)
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink():
        raise SecretError(f'Refusing symlinked secret directory: {directory}')
    os.chmod(directory, 0o700)
    tmp = directory / f'.{name}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(value)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def delete_secret(name: str, store=None) -> bool:
    path = secret_path(name, store)
    if path.exists() or path.is_symlink():
        path.unlink()
        return True
    return False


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
    result['active_source'] = source or 'missing'
    result['fingerprint'] = fingerprint(value) if value else None
    return result


def read_stdin_secret() -> str:
    if sys.stdin.isatty():
        raise SecretError('--stdin expects piped input; for typing, omit --stdin to get a hidden prompt', 'invalid-secret')
    return clean_value(sys.stdin.read(MAX_LEN + 2))
