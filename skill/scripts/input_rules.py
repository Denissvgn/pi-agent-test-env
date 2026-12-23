"""What a plan file and an endpoint file may reach on this host.

Both files may come from somebody else. A plan may name the file of a prompt, but only one in its own
directory: the text goes to the model endpoint and into the evidence. The files of its scorers are copied into the
evidence as well, so each lies in the directory of the plan or in the project. An endpoint file may name environment
variables, but only those that hold an address or a model id for `${NAME}`, and only one whose name says that
it is a key for `api_key_env`: the first become part of a request, the second is sent to the server.
"""
import errno
import os
from pathlib import Path
import re
import stat

from diagnostics import LabError

PROMPT_BYTES = 128 * 1024
TEMPLATE = re.compile(r'\$\{([A-Z_][A-Z0-9_]*)\}')
# A name that says that its variable holds a credential. Image variables are checked with it too.
CREDENTIAL_NAME = re.compile(r'(API_KEY|ACCESS_TOKEN|AUTH_TOKEN|PASSWORD|SECRET)$')
# Words that say the same in any place of a name, as in AWS_SECRET_ACCESS_KEY, unless the name ends as an address or a
# model id does: PI_KEYCLOAK_HOST and SECRET_HOST name a host.
CREDENTIAL_WORDS = frozenset(('KEY', 'KEYS', 'TOKEN', 'TOKENS', 'SECRET', 'SECRETS', 'PASSWORD', 'PASSWD', 'PASS', 'PAT',
                              'CREDENTIAL', 'CREDENTIALS', 'AUTH', 'PWD', 'PASSPHRASE', 'APIKEY', 'SECRETKEY', 'PRIVATEKEY',
                              'PRIVATE', 'BEARER', 'JWT', 'COOKIE', 'SESSION'))
EXPANDED_SUFFIXES = ('_BASE_URL', '_HOST', '_PORT', '_MODEL')
KEY_SUFFIXES = ('_API_KEY', '_TOKEN')
EXPANSION_RULE = 'only a name that starts with PI_ or ends with _BASE_URL, _HOST, _PORT or _MODEL is expanded'
KEY_NAME_RULE = 'api_key_env is PI_API_KEY or a name that ends with _API_KEY or _TOKEN'


def key_name_allowed(name) -> bool:
    return isinstance(name, str) and name.endswith(KEY_SUFFIXES)


def credential_name(name: str) -> bool:
    """Whether the name of a variable says that it holds a credential: such a variable is never expanded."""
    return (CREDENTIAL_NAME.search(name) is not None or key_name_allowed(name)
            or not name.endswith(EXPANDED_SUFFIXES) and not CREDENTIAL_WORDS.isdisjoint(name.split('_')))


def key_name_refusal(name: str) -> str:
    """Why this variable cannot be the key of an endpoint, and what to rename it to."""
    better = (re.sub(r'_?KEY$', '', name).strip('_') or 'MODEL') + '_API_KEY'
    return (f'api_key_env names {name}, but {KEY_NAME_RULE}. The value is sent to the server of the endpoint: only if it is the '
            f'key of that server, store or export it under such a name, for example {better}, and write that name into the endpoint file (`env save --api-key-env {better}` for the saved environment)')


def require_key_name(name) -> None:
    """The variable whose value is sent to the endpoint must be named as a key."""
    if not key_name_allowed(name):
        error = LabError(key_name_refusal(name), 'invalid-endpoint')
        error.key_name = True  # commands that answer with one general message let this one through
        raise error


def expand(value) -> str:
    """The text with every `${NAME}` replaced by that environment variable, if its name is admitted."""
    if not isinstance(value, str):
        raise LabError('Expected a string parameter', 'invalid-endpoint')

    def replace(match):
        name = match.group(1)
        if credential_name(name):
            raise LabError(f'${{{name}}} is not expanded: the name says that the variable holds a credential, and a credential '
                           'never becomes part of a URL or a model id. Do not copy it into a variable with another name. The '
                           'key of the endpoint is named in api_key_env only; an address or a model id belongs in a variable whose '
                           'name ends with _BASE_URL, _HOST, _PORT or _MODEL', 'invalid-endpoint')
        if not name.startswith('PI_') and not name.endswith(EXPANDED_SUFFIXES):
            raise LabError(f'${{{name}}} is not expanded: {EXPANSION_RULE}. The value is sent to the server of the '
                           'endpoint: only if it is the address or the model id that the field needs, give the variable a '
                           'name that says so, ending with _BASE_URL, _HOST, _PORT or _MODEL, where you export it and in '
                           'the endpoint file, or write its value into the file',
                           'invalid-endpoint')
        found = os.environ.get(name, '')
        if not found:
            raise LabError(f'Export {name} or replace the template value before running', 'invalid-endpoint')
        return found
    return TEMPLATE.sub(replace, value)


def templates(document) -> list[str]:
    """The variables that an endpoint file names as `${NAME}`, in the fields that are expanded."""
    fields = [document.get(key) for key in ('base_url', 'host_base_url', 'model')] if isinstance(document, dict) else []
    return sorted({name for text in fields if isinstance(text, str) for name in TEMPLATE.findall(text)})


def refuse_expanded_secrets(names, secrets) -> None:
    """Refuse an endpoint in which a `${NAME}` was replaced by one of these resolved secrets.

    Only the caller that resolves a secret can ask this: the offline checks read no secret."""
    secrets = {value for value in secrets if value}
    for name in names or ():
        if os.environ.get(name, '').strip() in secrets:
            raise LabError(f'${{{name}}} is not expanded: its value is the key of this endpoint or an application credential, and a '
                           'secret never becomes part of a URL or a model id. Set the variable to the address or the model id that '
                           'the field needs', 'invalid-endpoint')


def _open_below(root: Path, target: Path) -> int:
    """Open `target`, a resolved path below the resolved `root`, through no symbolic link at all."""
    flags = os.O_RDONLY | os.O_NONBLOCK
    if hasattr(os, 'O_NOFOLLOW_ANY'):  # macOS: no component may be a link
        return os.open(target, flags | os.O_NOFOLLOW_ANY)
    folder = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_PATH', os.O_RDONLY)
    *parents, name = target.relative_to(root).parts
    current = os.open(root, folder)
    try:
        for part in parents:
            below = os.open(part, folder, dir_fd=current)
            os.close(current)
            current = below
        return os.open(name, flags | os.O_NOFOLLOW, dir_fd=current)
    finally:
        os.close(current)


def confine_assets(contract, check, plan_directory, project) -> None:
    """Refuse a scorer asset of a validated contract whose file is neither under the directory of the plan nor in
    the project once symbolic links are resolved. Nothing is read: the caller reads the assets after this."""
    roots = [Path(plan_directory).resolve(), Path(project).resolve()]
    for asset in contract['assets']:
        try:
            source = Path(asset['source']).resolve()
        except (OSError, RuntimeError):  # RuntimeError: a loop of links, before Python 3.13
            source = None
        if source is None or not any(source.is_relative_to(root) for root in roots):
            raise LabError(f'The scorer asset {asset["target"]} of check {check} is outside the directory of the plan and the '
                           'project once symbolic links are resolved. Copy the file into the directory of the plan', 'invalid-plan')


def read_prompt(base: Path, selected, agent) -> str:
    """The text of a plan's `prompt_file`: a relative path to a regular UTF-8 file of at most 128 KiB that
    stays under the directory of the plan after symbolic links are resolved."""
    def refuse(rule):
        return LabError(f'The prompt file of agent {agent} {rule}', 'invalid-plan')
    if not isinstance(selected, str):
        raise LabError('Prompt file must be a string path', 'invalid-plan')
    if Path(selected).is_absolute():
        raise refuse('is an absolute path; prompt_file is relative to the directory of the plan. Copy the file into that '
                     'directory and name it there, or write its text into prompt')
    try:
        root = Path(base).resolve()
        target = (root / selected).resolve()
        if not target.is_relative_to(root):
            raise refuse('is outside the directory of the plan once symbolic links are resolved. Copy the file into that '
                         'directory, or write its text into prompt')
        expected = os.lstat(target)
        if not stat.S_ISREG(expected.st_mode):
            raise refuse('is not a regular file')
        try:
            descriptor = _open_below(root, target)
        except OSError as exc:  # it was a regular file a moment ago: a link or nothing is there now
            if exc.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
                raise refuse('was replaced while it was read') from None
            raise
        with os.fdopen(descriptor, 'rb') as source:
            opened = os.fstat(source.fileno())
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
                raise refuse('was replaced while it was read')
            body = source.read(PROMPT_BYTES + 1)
        if max(opened.st_size, len(body)) > PROMPT_BYTES:
            raise refuse('is larger than 128 KiB')
        return body.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
    except (OSError, ValueError, RuntimeError) as exc:  # RuntimeError: a loop of links, before Python 3.13
        if isinstance(exc, LabError):
            raise
        raise refuse(f'cannot be read as UTF-8 text: {type(exc).__name__}') from None
