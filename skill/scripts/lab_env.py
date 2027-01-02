"""Saved model-endpoint environment with per-session confirmation.

Two layers of state, both outside any project and never containing a secret:

* the **saved environment** (config dir): `endpoint.json` in the runner's endpoint schema plus
  `environment.json` metadata (its name and whether containers need the Linux host mapping). It survives
  across sessions. Only the endpoint is part of the fingerprint.
* the **session record** (state dir): which saved environment, identified by fingerprint, the user
  confirmed in this agent session. A new session id therefore always starts unconfirmed, and editing the
  saved environment invalidates earlier confirmations.

Resulting states (`evaluate`): no-environment, needs-confirmation, ready, broken. The agent protocol that
uses them is documented in SKILL.md ("Setup once (environment gate)").
"""
from __future__ import annotations
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request

import secret_store
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from context_contract import interpret_context, check_context
import container_route
import input_rules
import key_rules
import no_redirects
import pi_contract
from reasons import remedy
import untrusted

SESSION_RE = re.compile(r'[A-Za-z0-9_.-]{1,64}')
SESSION_TTL_SECONDS = 7 * 24 * 3600
EXIT_NO_ENV, EXIT_NEEDS_CONFIRM, EXIT_BROKEN = 10, 11, 12
DUMMY_KEY = 'local-no-auth'
LARGE_CONTEXT_MIN = 32768
LARGE_REPLY_CAP = 10240
SMALL_REPLY_CAP_MAX = 4096
SMALL_REPLY_CAP_RULE = f'the smaller of {SMALL_REPLY_CAP_MAX} and one eighth of the context window (rounded down)'
DEFAULT_REPLY_LIMIT_HELP = (f'{LARGE_REPLY_CAP} tokens for a context window of at least {LARGE_CONTEXT_MIN} tokens, '
                            f'otherwise {SMALL_REPLY_CAP_RULE}')
# No address here: the printer of quickstart hides every URL, and would hide the one to use.
LOOPBACK_ADVICE = ('Inside Docker this address is the container. In --base-url write host.docker.internal in place of its '
                   'host name, and keep this address as --host-base-url.')


class EndpointResponseError(ValueError):
    """The model server answered, but not in the shape its API promises."""


class EnvError(RuntimeError):
    """`advice` is fixed text, printed as `next`: unlike the message it holds no value, so it is not redacted."""
    def __init__(self, message, state='broken', reason='', advice=''):
        super().__init__(message)
        self.state = state
        self.reason = reason
        self.advice = advice


# --------------------------------------------------------------------------- paths

EARLIER_NAME = 'pi-agentic-development'
CURRENT_NAME = 'pi-agent-test-env'


def certainly_missing(path) -> bool:
    """True only when the path is certainly not there (FileNotFoundError, NotADirectoryError).

    Anything else that keeps it from being looked at (no permission, a link loop, an I/O error) means it is there but
    cannot be examined, and a name that is there must not be passed over for the other name: Path.exists() answers
    False for that from Python 3.14 on and raises before. This is the one test that chooses between the earlier and
    the current name, for the state, the configuration, the runs directory, the lease and the secrets."""
    try:
        os.stat(path)
        return False
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False


def _pick(current: Path, earlier: Path) -> tuple[Path, str]:
    """The earlier-named directory only while the current name does not exist and the earlier one does."""
    if certainly_missing(current) and not certainly_missing(earlier):
        return earlier, 'earlier-name'
    return current, 'current-name'


def config_location() -> dict:
    """Where the saved environment lives, and why: path, source, and both candidate names."""
    if os.environ.get('PI_LAB_CONFIG_DIR'):
        path = Path(os.environ['PI_LAB_CONFIG_DIR']).expanduser()
        return {'path': path, 'source': 'PI_LAB_CONFIG_DIR', 'current': path, 'earlier': None}
    base = Path(os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')).expanduser()
    current, earlier = base / CURRENT_NAME / 'environment', base / EARLIER_NAME / 'environment'
    path, source = _pick(current, earlier)
    return {'path': path, 'source': source, 'current': current, 'earlier': earlier}


def state_location() -> dict:
    """Where the session records and the host state live, and why: path, source, and both candidate names."""
    if os.environ.get('PI_LAB_STATE_DIR'):
        path = Path(os.environ['PI_LAB_STATE_DIR']).expanduser()
        return {'path': path, 'source': 'PI_LAB_STATE_DIR', 'current': path, 'earlier': None}
    current = Path.home() / '.local/state' / CURRENT_NAME
    earlier = Path.home() / '.local/state' / EARLIER_NAME
    path, source = _pick(current, earlier)
    return {'path': path, 'source': source, 'current': current, 'earlier': earlier}


def config_dir() -> Path:
    return config_location()['path']


def state_dir() -> Path:
    return state_location()['path']


def endpoint_path() -> Path:
    return config_dir() / 'endpoint.json'


def meta_path() -> Path:
    return config_dir() / 'environment.json'


def session_path(session: str) -> Path:
    return state_dir() / 'sessions' / f'{session}.json'


def resolve_session(value: str | None) -> str:
    session = value or os.environ.get('PI_LAB_SESSION') or ''
    if not session:
        raise EnvError('No session id. Generate one with `env new-session`, then pass --session ID '
                       '(or export PI_LAB_SESSION) on every call during this conversation.',
                       'needs-session', 'missing-session')
    if not SESSION_RE.fullmatch(session):
        raise EnvError('Session id must match [A-Za-z0-9_.-]{1,64}', 'needs-session', 'invalid-session')
    return session


def new_session_id() -> str:
    return 'pl-' + hashlib.sha256(os.urandom(16)).hexdigest()[:16]


# --------------------------------------------------------------------------- storage

def _write_json(path: Path, value, mode=0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(value, handle, indent=2)
        handle.write('\n')
    os.replace(tmp, path)


def fingerprint_of(endpoint: dict) -> str:
    canonical = json.dumps(endpoint, sort_keys=True, separators=(',', ':'))
    return 'env:' + hashlib.sha256(canonical.encode()).hexdigest()[:12]


def _folder_cause(path: Path) -> Path:
    """The folder above `path` that its user cannot search, else the one that holds it: the one to fix."""
    for folder in reversed(Path(path).parents):
        if not os.access(folder, os.X_OK):
            return folder
    return Path(path).parent


def _cannot_reach(path: Path, exc: OSError, action: str) -> EnvError:
    """The saved environment cannot be looked at, read or removed. Never "there is none" and never a stack trace."""
    message = f'The saved environment cannot be {action}: {path}: {exc.strerror or type(exc).__name__}'
    folder = path.parent if action == 'removed' else _folder_cause(path)
    advice = ''
    if isinstance(exc, PermissionError):
        if action == 'read' and os.access(folder, os.R_OK | os.X_OK):  # the folder is open: the file is the cause
            advice = f'Give yourself access to the file: chmod u+rw {untrusted.shell_quote(path)}.'
        else:
            advice = (f'Give yourself access to the folder: chmod u+rwx {untrusted.shell_quote(folder)}. `env clear` cannot remove '
                      'what cannot be reached.')
    return EnvError(message, 'broken', 'environment-corrupt', advice)


def present(path: Path) -> bool:
    """Is the file there? False only when it certainly is not (not found, or a path that is no folder). A folder that
    cannot be looked at is an error: Path.exists() says False for it from Python 3.14 on and raises before."""
    try:
        os.stat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise _cannot_reach(Path(path), exc, 'looked at') from None


def load_saved() -> tuple[dict, dict] | None:
    """Return (endpoint, meta) or None. A corrupt file is reported as broken, not hidden."""
    if not present(endpoint_path()):
        return None
    try:
        endpoint = json.loads(endpoint_path().read_text(encoding='utf-8'))
        meta = json.loads(meta_path().read_text(encoding='utf-8')) if present(meta_path()) else {}
    except OSError as exc:
        raise _cannot_reach(Path(exc.filename or endpoint_path()), exc, 'read') from None
    except ValueError as exc:
        raise EnvError(f'Saved environment is unreadable: {exc}', 'broken', 'environment-corrupt') from None
    if not isinstance(endpoint, dict) or not isinstance(meta, dict):
        raise EnvError('Saved environment has an unexpected structure', 'broken', 'environment-corrupt')
    return endpoint, meta


def saved_host_gateway(meta: dict) -> bool:
    return meta.get('host_gateway') is True


def use_saved_host_gateway(args) -> None:
    """Turn on --host-gateway for a command that takes its endpoint from the saved environment, if it was saved so.

    Docker refuses a host mapping together with the network of another container, whose own mapping counts."""
    try:
        saved = load_saved()
    except EnvError:
        return  # the gate of the command reports it
    if saved and saved_host_gateway(saved[1]) and not str(getattr(args, 'network', '')).startswith('container:'):
        # A default that a layer or the command line set above the saved mapping decides, also when it is false: the
        # mapping widens what a container reaches, so it must be possible to switch it off (see cli_defaults).
        if getattr(args, '_host_gateway_decided', False):
            return
        if not getattr(args, 'host_gateway', False):
            import cli_defaults
            cli_defaults.saved_mapping_applied(args, endpoint_path())
        args.host_gateway = True


def save_environment(endpoint: dict, name: str = 'default', host_gateway: bool = False) -> dict:
    meta = {'schema': 1, 'name': name, 'saved_at': int(time.time()), 'fingerprint': fingerprint_of(endpoint)}
    if host_gateway:
        meta['host_gateway'] = True  # outside the endpoint: the mapping changes no address, so no new confirmation
    _write_json(endpoint_path(), endpoint)
    _write_json(meta_path(), meta)
    return meta


def clear_environment() -> bool:
    """Remove the saved environment; True when something was there. What cannot be looked at or removed is an error:
    nothing is reported as removed that is still there."""
    found = [path for path in (endpoint_path(), meta_path()) if present(path)]
    for path in found:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise _cannot_reach(path, exc, 'removed') from None
    return bool(found)


def purge_old_sessions(now: float | None = None) -> None:
    root = state_dir() / 'sessions'
    if not root.is_dir():
        return
    now = now or time.time()
    for path in root.glob('*.json'):
        try:
            if now - path.stat().st_mtime > SESSION_TTL_SECONDS:
                path.unlink()
        except OSError:
            pass


def read_session(session: str) -> dict:
    path = session_path(session)
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def confirm_session(session: str, fingerprint: str) -> dict:
    record = {'session': session, 'confirmed_fingerprint': fingerprint, 'confirmed_at': int(time.time())}
    purge_old_sessions()
    _write_json(session_path(session), record)
    return record


def confirm_session_once(session: str, fingerprint: str) -> dict:
    """Record a fresh explicit confirmation without TTL maintenance or replacement.

    Consent and endpoint selection remain the caller's responsibility. Ordinary
    confirmation retains its existing behavior. This path is useful for bounded
    controlled environments that must preserve all other session evidence.
    """
    session = resolve_session(session)
    if type(fingerprint) is not str or re.fullmatch(r'env:[a-f0-9]{12}', fingerprint) is None:
        raise EnvError('Invalid confirmation fingerprint', 'broken', 'confirmation-invalid')
    record = {'session': session, 'confirmed_fingerprint': fingerprint, 'confirmed_at': int(time.time())}
    path = session_path(session).absolute()
    if '..' in path.parts:
        raise EnvError('Invalid confirmation directory', 'broken', 'confirmation-invalid')
    parent = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in path.parent.parts[1:]:
            try:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            except FileNotFoundError:
                os.mkdir(component, 0o700, dir_fd=parent)
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent); parent = child
            if os.fstat(parent).st_uid not in (0, os.getuid()):
                raise EnvError('Unowned confirmation directory', 'broken', 'confirmation-invalid')
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise EnvError('Insecure confirmation directory', 'broken', 'confirmation-invalid')
        try:
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        except FileExistsError:
            raise EnvError('Confirmation already exists', 'broken', 'confirmation-conflict') from None
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(record, stream, indent=2); stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.fsync(parent)
    finally:
        os.close(parent)
    return record


def forget_session(session: str) -> bool:
    path = session_path(session)
    if path.exists():
        path.unlink()
        return True
    return False


# --------------------------------------------------------------------------- HTTP

def _opener():
    return no_redirects.opener(ProxyHandler({}))


def http_json(url: str, key: str = '', timeout: float = 10.0, body: dict | None = None):
    headers = {'Content-Type': 'application/json'} if body is not None else {}
    if key:
        headers['Authorization'] = key_rules.authorization(key)
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers=headers, method='POST' if body is not None else 'GET')
    with _opener().open(request, timeout=timeout) as response:
        return untrusted.loads(response.read(8 * 1024 * 1024))


def normalize_base_url(value: str) -> str:
    value = (value or '').strip().rstrip('/')
    parts = urlsplit(value)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment:
        raise EnvError('base_url must be http(s)://host[:port][/v1] without credentials, query, or fragment',
                       'invalid-input', 'invalid-base-url')
    path = parts.path.rstrip('/')
    if not path:
        path = '/v1'  # the most common server layout; the user can override by passing the full path
    if not path.endswith('/v1'):
        raise EnvError('This runner needs an OpenAI Chat Completions base_url ending in /v1',
                       'invalid-input', 'invalid-base-url')
    return urlunsplit((parts.scheme, parts.netloc, path, '', ''))


def redacted(text: str) -> str:
    """Hide resolved keys and endpoint URLs, as the command failure printer does."""
    from application_credentials import Redactor
    from diagnostics import failure_text
    return failure_text(text, Redactor(secret_store.diagnostic_secrets()))


def redacted_row(row: dict) -> dict:
    """A doctor row with every text in it redacted, nested texts included; its check, status, reason and remedy stay."""
    def walk(value):
        if isinstance(value, str):
            return redacted(value)
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value
    return {key: item if key in ('check', 'status', 'reason', 'remedy') else walk(item) for key, item in row.items()}


def cause(exc: Exception) -> str:
    """What went wrong with an answer. The text of an HTTPException is text of the server; its name is not."""
    return f'malformed HTTP response ({type(exc).__name__})' if isinstance(exc, HTTPException) else str(exc)


def classify_http(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, no_redirects.EndpointRedirected):
        return 'endpoint-redirected', exc.reason
    if isinstance(exc, HTTPError):
        return ('endpoint-auth-failed' if exc.code in (401, 403) else 'endpoint-unreachable'), f'HTTP {exc.code}'
    if isinstance(exc, (URLError, OSError, TimeoutError)):
        return 'endpoint-unreachable', str(getattr(exc, 'reason', exc))
    return 'endpoint-unreachable', f'unreadable response: {cause(exc)}'


# --------------------------------------------------------------------------- discovery

META_KEYS = ('n_ctx_train', 'n_params', 'size', 'n_vocab')


def model_summary(item, models=None, props=None):
    context=interpret_context(item.get('id'),models or [item],props)
    sources=context['effective_sources']
    meta=item.get('meta') if isinstance(item.get('meta'),dict) else {}
    out={'id':item.get('id'),'owned_by':item.get('owned_by'),
            'context_window_hint':context['effective_limit'],
            'context_hint_source':next((x['source'].removeprefix('models.') for x in sources if x['value']==context['effective_limit']),None),
            'context':context,'meta':{k:v for k,v in meta.items() if k in META_KEYS}}
    architecture=item.get('architecture') if isinstance(item.get('architecture'),dict) else {}
    modalities=item.get('capabilities') or architecture.get('input_modalities')
    if modalities:out['capabilities_hint']=modalities
    return out


def fetch_props(base_url,key,timeout):
    try:return http_json(base_url[:-3]+'/props',key,timeout)
    except Exception:return None


def discover(base_url: str, api_key_env: str, timeout: float = 10.0, store=None) -> dict:
    base_url = normalize_base_url(base_url)
    require_key_name(api_key_env, 'invalid-input')
    key, source = secret_store.resolve_secret(api_key_env, store)
    attempts = [(key, source or 'none')] if not key else [(key, source), ('', 'none')]
    last = None
    for attempt_key, label in attempts:
        try:
            listing = http_json(base_url + '/models', attempt_key, timeout)
            last = None
            break
        except Exception as exc:  # noqa: BLE001 - classified below
            last = exc
            if isinstance(exc, no_redirects.EndpointRedirected):
                break  # the same address would answer the same without the key
    if last is not None:
        reason, detail = classify_http(last)
        if reason == 'endpoint-auth-failed' and not key:
            detail += f'; no key found in {api_key_env}. Store it with `secrets set {api_key_env}`'
        raise EnvError(f'Cannot list models at {base_url}/models: {detail}', 'broken', reason)
    items = [m for m in listing.get('data', []) if isinstance(m, dict) and isinstance(m.get('id'), str) and m['id']] \
        if isinstance(listing, dict) else []
    if not items:
        raise EnvError(f'{base_url}/models answered but listed no models', 'broken', 'model-not-found')
    result = {'base_url': base_url, 'api_key_env': api_key_env,
              'auth': 'key' if label != 'none' else 'not-required (request succeeded without a key)',
              'key_source': label, 'models': []}
    props=fetch_props(base_url,attempt_key,timeout)
    result['models']=[model_summary(m,items,props) for m in items]
    return result


# --------------------------------------------------------------------------- health

def model_entries(listing):
    if not isinstance(listing, dict) or not isinstance(listing.get('data'), list):
        raise EndpointResponseError('/models must return a JSON object with a data array')
    return listing['data']


def require_key_name(name, state) -> None:
    """The rule of api_key_env, before the value of the variable is read or sent."""
    secret_store.check_name(name)
    if not input_rules.key_name_allowed(name):
        raise EnvError(input_rules.key_name_refusal(name), state, 'invalid-endpoint')


def health_check(endpoint: dict, store=None, timeout: float = 15.0, chat: bool = True) -> dict:
    """Host-side check of the saved environment. Raises EnvError(state='broken') with a reason code."""
    base_url, name = endpoint.get('host_base_url',endpoint.get('base_url','')), endpoint.get('api_key_env','')
    try:
        require_key_name(name, 'broken')
        key, source = secret_store.resolve_secret(name, store)
    except secret_store.SecretError as exc:
        raise EnvError(str(exc), 'broken', 'secret-store-insecure', exc.remedy) from None
    if not key:
        raise EnvError(f'Key variable {name} is not set in the environment or the secret store', 'broken',
                       'missing-secret')
    try:
        listing = http_json(base_url.rstrip('/') + '/models', key, timeout)
    except Exception as exc:  # noqa: BLE001
        reason, detail = classify_http(exc)
        raise EnvError(f'{base_url}/models: {detail}', 'broken', reason) from None
    items = model_entries(listing)
    ids = [m.get('id') for m in items if isinstance(m, dict)]
    if endpoint.get('model') not in ids:
        raise EnvError(f'Model {untrusted.printable(str(endpoint.get("model")))} is no longer listed; server offers {ids[:8]}', 'broken',
                       'model-not-found')
    context=interpret_context(endpoint['model'],items,fetch_props(base_url,key,timeout))
    try:check_context(context,endpoint['context_window'])
    except ValueError as exc:raise EnvError(str(exc),'broken','context-too-small') from None
    detail = {'models_listed': len(ids), 'key_source': source, 'chat': 'skipped','context':context}
    if not key_rules.redactable(key):
        detail['redaction'] = key_rules.SKIPPED
    if chat:
        body = {'model': endpoint['model'], 'messages': [{'role': 'user', 'content': 'Reply with OK.'}],
                endpoint.get('compat', {}).get('maxTokensField', 'max_tokens'): 16, 'stream': False}
        try:
            reply = http_json(base_url.rstrip('/') + '/chat/completions', key, max(timeout, 60.0), body)
        except Exception as exc:  # noqa: BLE001
            reason, text = classify_http(exc)
            raise EnvError(f'Chat completion failed: {text}', 'broken', 'chat-failed' if reason == 'endpoint-unreachable' else reason) from None
        if not isinstance(reply, dict) or not reply.get('choices'):
            raise EnvError('Chat completion returned no choices', 'broken', 'chat-failed')
        detail['chat'] = 'ok'
    return detail


# --------------------------------------------------------------------------- state machine

def summary(endpoint: dict) -> dict:
    return {k: endpoint.get(k) for k in ('base_url', 'host_base_url', 'model', 'api_key_env', 'context_window', 'max_tokens', 'input', 'reasoning','sampling','server_provenance','transient_retries')}


def evaluate(session: str | None, check: bool = True, store=None, chat: bool = False) -> dict:
    session = resolve_session(session)
    try:
        saved = load_saved()
    except EnvError as exc:
        return {'state': 'broken', 'reason': exc.reason, 'detail': redacted(str(exc)), 'session': session,
                'next': exc.advice or 'Ask the user to set up a new environment (discover, then save) or clear the corrupt one.',
                **({'advice': exc.advice} if exc.advice else {})}
    if not saved:
        return {'state': 'no-environment', 'session': session,
                'next': 'Ask the user for the server base URL only; use PI_API_KEY from the environment/store, then run `env discover`. '
                        'Only if authentication fails, have the user enter PI_API_KEY securely in their own terminal. Let the user choose a live-listed model, then `env save`.'}
    endpoint, meta = saved
    fingerprint = fingerprint_of(endpoint)
    report = {'session': session, 'fingerprint': fingerprint, 'environment': summary(endpoint),
              'saved_name': meta.get('name'), 'saved_at': meta.get('saved_at'), 'host_gateway': saved_host_gateway(meta)}
    if read_session(session).get('confirmed_fingerprint') != fingerprint:
        report.update(state='needs-confirmation',
                      next='Show the environment to the user and ask: use it, or set up a new one? '
                           'On "use", run `env confirm`; on "new", run discover/save.')
        return report
    if check:
        try:
            report['health'] = health_check(endpoint, store, chat=chat)
        except EnvError as exc:
            report.update(state='broken', reason=exc.reason, detail=redacted(str(exc)),
                          next='Tell the user what failed and ask: fix the variable (key/URL/model) or set up a '
                               'new environment. Do not silently fall back to another server or model.')
            return report
    report['state'] = 'ready'
    return report


def _must_be_ready(report: dict) -> None:
    if report['state'] != 'ready':
        raise EnvError(report.get('detail') or report['next'], report['state'], report.get('reason', ''), report.get('advice', ''))


def require_ready(session: str | None, store=None) -> Path:
    """Gate for commands that run children without an explicit --endpoint."""
    _must_be_ready(evaluate(session, check=True, store=store))
    return endpoint_path()


def require_confirmed(session: str | None, store=None):
    """The saved (endpoint, meta), after it was found saved and confirmed for the session: no server is contacted."""
    _must_be_ready(evaluate(session, check=False, store=store))
    return load_saved()


EXIT_CODES = {'ready': 0, 'no-environment': EXIT_NO_ENV, 'needs-confirmation': EXIT_NEEDS_CONFIRM,
              'broken': EXIT_BROKEN}


# --------------------------------------------------------------------------- CLI

def add_parser(sub) -> None:
    env = sub.add_parser('env', help='Manage model environments')
    ops = env.add_subparsers(dest='env_op', required=True, metavar='COMMAND')
    ops.add_parser('new-session', help='Print a new conversation session ID')
    st = ops.add_parser('status', help='Check environment readiness for a session')
    st.add_argument('--session', help='Check readiness for this session (default: PI_LAB_SESSION)')
    st.add_argument('--no-check', action='store_true',
                    help='Skip the live check for the saved environment (default: check when confirmed)')
    st.add_argument('--chat', action='store_true',
                    help='Include a small chat completion in the saved environment check (default: list models only)')
    cf = ops.add_parser('confirm', help='Record approval of an environment')
    cf.add_argument('--session', help='Record approval for this session (default: PI_LAB_SESSION)')
    for command in (st, cf):
        command.add_argument('--id', help='Use offline state for this indexed environment (default: use the saved environment)')
        command.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
        command.add_argument('--secrets-dir', help='Use this indexed secret store (default: PI_LAB_SECRETS_DIR or per-user store)')

    ds = ops.add_parser('discover', help='List models and parameters from a server')
    ds.add_argument('--base-url', required=True, help='List models at this server base URL (required)')
    ds.add_argument('--api-key-env', default='PI_API_KEY', help='Look up the API key by this name (default: %(default)s)')
    ds.add_argument('--timeout', type=float, default=10.0, help='Set the discovery timeout in seconds (default: %(default)s)')

    sv = ops.add_parser('save', help='Save an environment and record approval')
    sv.add_argument('--base-url', required=True,
                    help='Set the server base URL used inside containers (required). There localhost is the container itself: '
                         'a server on this host is host.docker.internal.')
    sv.add_argument('--host-base-url', help='Set the host discovery and health-check URL (default: --base-url, with 127.0.0.1 '
                                            'in place of host.docker.internal)')
    sv.add_argument('--host-gateway', action='store_true',
                    help='Map host.docker.internal to this host in every command that uses the saved environment; Docker on '
                         'Linux needs it (default: no extra host mapping)')
    sv.add_argument('--model', required=True, help='Set the model ID listed by the server (required)')
    sv.add_argument('--api-key-env', default='PI_API_KEY', help='Look up the API key by this name (default: %(default)s)')
    sv.add_argument('--context-window', type=int,
                    help='Declare the model context window in tokens (default: the context that the server reports for the model). '
                         'Required when the server reports none and with --no-verify.')
    sv.add_argument('--max-tokens', type=int,
                    help='Declare the maximum output tokens per response (default: unset). '
                         f'If omitted, the saved reply cap is {DEFAULT_REPLY_LIMIT_HELP}.')
    sv.add_argument('--image-input', action='store_true',
                    help='Declare support for text and image input across the full path (default: text only)')
    sv.add_argument('--reasoning', action='store_true',
                    help='Enable reasoning with default settings (default: disabled unless requested by --reasoning-level)')
    sv.add_argument('--reasoning-level', choices=['off', 'minimal', 'low', 'medium', 'high'],
                    help='Set the thinking level (default: no explicit level)')
    sv.add_argument('--reasoning-budget', type=int,
                    help='Refused, whatever the value (default: unset). '
                         'No reviewed Pi release accepts a numeric budget.')
    sv.add_argument('--transient-retries', type=int, choices=range(pi_contract.TRANSIENT_RETRY_MAX + 1), metavar='N',
                    help=f'Let Pi repeat a request that failed with a transient provider error up to N times, 0 to '
                         f'{pi_contract.TRANSIENT_RETRY_MAX} (default: unset, no retry). '
                         f'Reviewed for Pi {", ".join(pi_contract.TRANSIENT_RETRY_RELEASES)}; a run on another release refuses it.')
    sv.add_argument('--max-tokens-field', choices=['max_tokens', 'max_completion_tokens'], default='max_tokens',
                    help='Select the request field for the output token limit (default: %(default)s)')
    sv.add_argument('--sampling', help='Declare bounded qualified sampling controls as a JSON object (default: no overrides)')
    sv.add_argument('--server-provenance', help='Record user-declared server metadata as a JSON object (default: none)')
    sv.add_argument('--name', default='default', help='Label the saved environment (default: %(default)s)')
    sv.add_argument('--no-auth', action='store_true',
                    help='Allow a server without authentication by storing a dummy value if the key is missing '
                         '(default: require a key)')
    sv.add_argument('--allow-short-key', action='store_true',
                    help=f'Accept a key of fewer than {key_rules.MINIMUM_KEY_LENGTH} characters, which is not removed from output and '
                         'stays readable in local evidence (default: disabled)')
    sv.add_argument('--no-verify', action='store_true',
                    help='Skip the live health check before saving (default: verify before saving)')
    sv.add_argument('--session', help='Record approval for this session after saving (default: PI_LAB_SESSION, if set)')

    ck = ops.add_parser('check', help='Run a live environment health check')
    ck.add_argument('--id', help='Check this indexed environment through the bounded broker (default: use the saved environment)')
    ck.add_argument('--session', help='Use this session for indexed admission (required with --id)')
    ck.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
    ck.add_argument('--secrets-dir', help='Use this indexed secret store (default: PI_LAB_SECRETS_DIR or per-user store)')
    ck.add_argument('--image', help='Use this trusted image for indexed admission (required with --id)')
    ck.add_argument('--resources', help='Use this resource policy JSON for indexed admission (required with --id)')
    ck.add_argument('--platform', choices=['linux/arm64', 'linux/amd64'],
                    help='Select the platform for indexed admission (default: none). With --id and no platform, '
                         'admission uses linux/arm64; without --id the flag is ignored.')
    ck.add_argument('--no-chat', action='store_true',
                    help='Only list models when checking the saved environment (default: also test chat)')

    cl = ops.add_parser('clear', help='Delete the saved environment')
    cl.add_argument('--session', help='Also forget approval for this session (default: leave session approvals in place)')
    ops.add_parser('path', help='Print the saved endpoint file path')

    listing = ops.add_parser('list', help='List indexed environment metadata offline')
    listing.add_argument('--json', action='store_true', help='Request JSON output (default: off; output is always JSON)')
    listing.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
    listing.add_argument('--secrets-dir', help='Use this store to check key availability (default: PI_LAB_SECRETS_DIR or per-user store)')

    inspect = ops.add_parser('inspect', help='Inspect an indexed environment offline')
    inspect.add_argument('--id', help='Select an entry by ID (default: unset). Use --id or --index.')
    inspect.add_argument('--index', type=int,
                         help='Select an entry by its one-based list index (default: unset). Requires --catalog-revision.')
    inspect.add_argument('--catalog-revision', type=int,
                         help='Match the catalog revision shown by env list (default: unset). Required with --index.')
    inspect.add_argument('--private', action='store_true',
                         help='Include private configuration and identity details (default: metadata only)')
    inspect.add_argument('--json', action='store_true', help='Request JSON output (default: off; output is always JSON)')
    inspect.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
    inspect.add_argument('--secrets-dir', help='Use this store to check key availability (default: PI_LAB_SECRETS_DIR or per-user store)')

    for name, help_text in (
        ('register', 'Register an indexed environment offline'),
        ('update', 'Update an indexed environment offline'),
        ('revoke', 'Revoke an indexed environment offline'),
        ('delete', 'Remove an indexed environment offline'),
    ):
        indexed = ops.add_parser(name, help=help_text)
        indexed.add_argument('--id', required=True, help='Select this indexed environment ID (required)')
        indexed.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
        indexed.add_argument('--secrets-dir', help='Use this indexed secret store (default: PI_LAB_SECRETS_DIR or per-user store)')
        if name in ('register', 'update'):
            indexed.add_argument('--config', required=True, help='Read the environment configuration from this JSON file (required)')
            indexed.add_argument('--default', action='store_true',
                                 help='Make this environment the catalog default (default: keep the current selection)')
        if name != 'register':
            indexed.add_argument('--expected-revision', type=int, required=True,
                                 help='Require the existing entry to have this revision (required)')


def run(args, validate_endpoint, note, store=None) -> int:
    """`validate_endpoint(path) -> dict` is the runner's load_endpoint and `note(text)` prints a line for people;
    both are injected to avoid a circular import."""
    def out(value):
        print(untrusted.json_text(value, indent=2))

    op = args.env_op
    if op in ('list','inspect','register','update','revoke','delete') or getattr(args,'id',None) is not None:
        import inference_catalog
        return inference_catalog.command(args)
    try:
        if op == 'new-session':
            print(new_session_id())
            return 0
        if op == 'path':
            print(endpoint_path())
            return 0
        if op == 'status':
            report = evaluate(args.session, check=not args.no_check, store=store, chat=args.chat)
            out(report)
            return EXIT_CODES.get(report['state'], 2)
        if op == 'confirm':
            session = resolve_session(args.session)
            saved = load_saved()
            if not saved:
                raise EnvError('No saved environment to confirm', 'no-environment', 'environment-missing')
            record = confirm_session(session, fingerprint_of(saved[0]))
            out({'confirmed': True, 'session': session, 'fingerprint': record['confirmed_fingerprint']})
            return 0
        if op == 'discover':
            out(discover(args.base_url, args.api_key_env, args.timeout, store))
            return 0
        if op == 'check':
            saved = load_saved()
            if not saved:
                raise EnvError('No saved environment', 'no-environment', 'environment-missing')
            out({'ok': True, **health_check(saved[0], store, chat=not args.no_chat)})
            return 0
        if op == 'clear':
            removed = clear_environment()
            forgotten = forget_session(resolve_session(args.session)) if args.session else False
            out({'cleared': removed, 'session_forgotten': forgotten})
            return 0
        return save(args, validate_endpoint, store, out, note)
    except EnvError as exc:
        out({'state': exc.state, 'reason': exc.reason, 'detail': redacted(str(exc)), **({'next': exc.advice} if exc.advice else {})})
        return EXIT_CODES.get(exc.state, 2)
    except secret_store.SecretError as exc:
        out({'state': 'broken', 'reason': 'secret-store-insecure', 'detail': redacted(str(exc)), **({'next': exc.remedy} if exc.remedy else {})})
        return EXIT_BROKEN


def refuse_loopback(base_url: str) -> None:
    """Refuse a base URL that a container would take for itself; `env save` and `quickstart` ask here."""
    if container_route.loops_back(base_url):
        raise EnvError('The base URL is a loopback address, which a container cannot use to reach this host', 'invalid-input',
                       'base-url-loopback', LOOPBACK_ADVICE)


def discovered_context(endpoint: dict, store) -> tuple[int | None, str]:
    """The context that the server reports for the model, with the field that says so; asked over the host route."""
    listed = discover(endpoint['host_base_url'], endpoint['api_key_env'], store=store)['models']
    found = next((item for item in listed if item['id'] == endpoint['model']), None)
    if found is None:
        raise EnvError(f'Model {untrusted.printable(endpoint["model"])} is not listed; server offers {[item["id"] for item in listed[:8]]}', 'broken',
                       'model-not-found')
    return found['context_window_hint'], f'reported by the server as {found["context_hint_source"]}'


def default_limits(args, endpoint: dict, store) -> dict:
    """The limits that the command line leaves out: {field: {'value', 'source'}}."""
    chosen, context = {}, args.context_window
    if context is None:
        # --no-verify promises that no request is sent, so nothing is discovered either.
        context, source = (None, '') if args.no_verify else discovered_context(endpoint, store)
        if context is None:
            why = 'it is not asked with --no-verify' if args.no_verify else 'the server does not report it'
            raise EnvError(f'The context window of the model {endpoint["model"]} is unknown: {why}.',
                           'invalid-input', 'context-unknown', remedy('context-unknown'))
        chosen['context_window'] = {'value': context, 'source': source}
    if args.max_tokens is None:
        if context >= LARGE_CONTEXT_MIN:
            chosen['max_tokens'] = {'value': LARGE_REPLY_CAP,
                                    'source': f'default for a context window of at least {LARGE_CONTEXT_MIN} tokens'}
        else:
            chosen['max_tokens'] = {'value': min(SMALL_REPLY_CAP_MAX, context // 8), 'source': SMALL_REPLY_CAP_RULE}
    return chosen


def save(args, validate_endpoint, store, out, note) -> int:
    if args.reasoning_budget is not None:
        raise EnvError('No reviewed Pi release accepts a numeric reasoning budget, so every run would refuse this environment. Leave '
                       'out --reasoning-budget; --reasoning-level sets the thinking level', 'invalid-input', 'unsupported-pi-settings')
    base_url = normalize_base_url(args.base_url)
    name = secret_store.check_name(args.api_key_env)
    # Values for limits that are left out, only to check everything else before a request is sent.
    endpoint = {'base_url': base_url, 'api_key_env': name, 'model': args.model,
                'context_window': 2 ** 31 if args.context_window is None else args.context_window,
                'max_tokens': 1 if args.max_tokens is None else args.max_tokens,
                'input': ['text', 'image'] if args.image_input else ['text'],
                'compat': {'maxTokensField': args.max_tokens_field}}
    if args.host_base_url:endpoint['host_base_url']=normalize_base_url(args.host_base_url)
    if args.reasoning_level:
        endpoint['reasoning'] = {'level': args.reasoning_level, 'enabled': args.reasoning_level != 'off'}
    elif args.reasoning:
        endpoint['reasoning'] = True
    if args.transient_retries is not None:
        endpoint['transient_retries'] = args.transient_retries
    for field in ('sampling','server_provenance'):
        if getattr(args,field,None):
            try:endpoint[field]=json.loads(getattr(args,field))
            except ValueError:raise EnvError(f'{field} must be valid JSON','invalid-input','invalid-endpoint') from None

    def validated(value):
        candidate = config_dir() / '.candidate.json'
        _write_json(candidate, value)
        try:
            return validate_endpoint(candidate)
        except Exception as exc:  # noqa: BLE001 - the runner's validation message is the useful part
            raise EnvError(f'Invalid environment: {exc}', 'invalid-input', 'invalid-endpoint') from None
        finally:
            candidate.unlink(missing_ok=True)
    templates = input_rules.templates(endpoint)
    endpoint = validated(endpoint)
    refuse_loopback(endpoint['base_url'])
    key, _ = secret_store.resolve_secret(name, store)
    if not args.allow_short_key:
        try:
            secret_store.require_length(key or DUMMY_KEY)
        except secret_store.SecretError as exc:
            raise EnvError(str(exc), 'invalid-input', 'invalid-secret') from None
    try:
        input_rules.refuse_expanded_secrets(templates, [key])
    except input_rules.LabError as exc:
        raise EnvError(f'Invalid environment: {exc}', 'invalid-input', 'invalid-endpoint') from None
    defaults = {}
    if not args.host_base_url and container_route.classify(endpoint['base_url']) == 'docker-host':
        endpoint['host_base_url'] = container_route.host_route(endpoint['base_url'])
        defaults['host_base_url'] = {'value': endpoint['host_base_url'], 'source': '--base-url, whose host is this host seen from a container'}
    defaults.update(default_limits(args, endpoint, store))
    for field, chosen in defaults.items():
        note(f'--{field.replace("_", "-")} is not given: {chosen["value"]} ({chosen["source"]})')
    if defaults:
        endpoint = validated({**endpoint, **{field: chosen['value'] for field, chosen in defaults.items()}})
    if not key and args.no_auth:
        secret_store.write_secret(name, DUMMY_KEY, store)
    if not args.no_verify:
        health_check(endpoint, store, chat=True)
    meta = save_environment(endpoint, args.name, args.host_gateway)
    result = {'saved': True, 'path': str(endpoint_path()), 'fingerprint': meta['fingerprint'],
              'environment': summary(endpoint), 'host_gateway': saved_host_gateway(meta), **({'defaults': defaults} if defaults else {})}
    session = args.session or os.environ.get('PI_LAB_SESSION')
    if session:
        confirm_session(resolve_session(session), meta['fingerprint'])
        result['confirmed_for_session'] = session
    out(result)
    return 0
