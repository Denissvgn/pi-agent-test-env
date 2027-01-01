"""Defaults for the options of a command, from files and from the environment: `defaults show`, and `apply`.

Nine options can be stated once instead of on every command line: image, platform, profile, resources,
host_gateway, results_dir, network, exclude and session. The layers, from the lowest to the highest:

    built-in      the default of the option
    user file     defaults.json in the configuration directory (`env path` names the endpoint file there)
    project file  pi-lab.json in the current directory
    config file   the file named by --config, or by PI_LAB_CONFIG when --config is not typed
    environment   PI_LAB_IMAGE, PI_LAB_PLATFORM, PI_LAB_PROFILE, PI_LAB_RESOURCES, PI_LAB_HOST_GATEWAY,
                  PI_LAB_RESULTS_DIR, PI_LAB_NETWORK and PI_LAB_SESSION
    command line  what was typed, also when it equals the built-in value

`main()` calls `apply` once, after the command line is parsed and before any handler runs. Internal callers
that build their own arguments never come here, and `args._explicit_options` still lists only what was typed.

The user, project and config files are JSON objects with `"schema": 1`. A file is opened without following a
link, must be a regular file of this user that no other user can write, and may be 64 KiB at most. The project
file comes with a project and may be someone else's: it may set only profile, resources and exclude, and its
resources file has to lie inside the project and ask for no more of the host than the built-in limits (not the
time limit of a build). See
references/SECURITY.md.
"""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys

import defaults_layers
from diagnostics import LabError
import input_rules
import lab_env
import resources

SCHEMA = 1
FILE_LIMIT = 64 * 1024
USER_FILE = 'defaults.json'
PROJECT_FILE = 'pi-lab.json'
PROJECT_KEYS = ('profile', 'resources', 'exclude')
MAX_PATTERNS = 256
TEXT_LIMIT = 4096

BUILT_IN, USER, PROJECT, CONFIG, ENVIRONMENT, COMMAND = (
    'built-in', 'user-file', 'project-file', 'config-file', 'environment', 'command-line')
# The host mapping that `env save --host-gateway` stored with the saved environment: not a defaults layer, a source of its own
# for host_gateway, above the built-in value and below the user file (see lab_env.use_saved_host_gateway).
SAVED = 'saved-environment'
LAYER_TEXT = {SAVED: 'the saved environment', BUILT_IN: 'the built-in default', USER: 'the user file', PROJECT: 'the project file',
              CONFIG: 'the config file', ENVIRONMENT: 'the environment', COMMAND: 'the command line'}

# key -> (option, environment variable); the destination of an option is the key itself.
OPTIONS = {
    'image': ('--image', 'PI_LAB_IMAGE'),
    'platform': ('--platform', 'PI_LAB_PLATFORM'),
    'profile': ('--profile', 'PI_LAB_PROFILE'),
    'resources': ('--resources', 'PI_LAB_RESOURCES'),
    'host_gateway': ('--host-gateway', 'PI_LAB_HOST_GATEWAY'),
    'results_dir': ('--results-dir', 'PI_LAB_RESULTS_DIR'),
    'network': ('--network', 'PI_LAB_NETWORK'),
    'exclude': ('--exclude', None),
    'session': ('--session', 'PI_LAB_SESSION'),
}
assert set(OPTIONS) == set(defaults_layers.KEYS)
PATH_KEYS = ('resources', 'results_dir')
# The one value of resources in a user or config file that is a name, not a path: the policy of the copy of the skill
# that reads the file, so that a saved default does not point into one copy. A file of this name is written ./NAME.
BUNDLED_LOW_IMPACT = 'bundled:low-impact'
BUNDLED_RESOURCES = {BUNDLED_LOW_IMPACT: str(Path(__file__).resolve().parents[1] / 'assets' / 'resources' / 'low-impact.json')}
PLATFORMS = ('linux/arm64', 'linux/amd64')
PROFILES = ('core', 'browser')
REFERENCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+=-]{0,254}')
NETWORK = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+=-]{0,127}')
TRUE_WORDS = frozenset(('1', 'true', 'yes', 'on'))
FALSE_WORDS = frozenset(('0', 'false', 'no', 'off'))
# The commands that keep their own handling of these options: the saved environment and its session
# approval are explicit, and an experiment fixes what it runs when it is prepared.
OWN_HANDLING = frozenset(('env', 'experiment-prepare', 'experiment-run', 'experiment-resume'))
# What a compiled plan fixes: a default for one of these must not change it.
FIXED_BY_COMPILED_PLAN = ('image', 'platform', 'profile', 'resources', 'network', 'host_gateway')
# What a project's resources file may not raise above the built-in value. build.timeout_seconds is left out on
# purpose: it is a time limit, not an amount of the host, a build with less CPU needs more of it, and
# resources.validate_policy caps it at 14400 seconds.
RESOURCE_LIMITS = (('runtime', 'cpus'), ('runtime', 'pids_limit'), ('runtime', 'jobs'), ('build', 'cpus'),
                   ('build', 'max_parallelism'), ('host_budget', 'cpu_fraction'), ('host_budget', 'memory_fraction'))
DOCUMENT_KINDS = {'diff': 'run_diff', 'apply': 'run_apply'}
RUNS_KINDS = {'list': 'run_list', 'show': 'run_show', 'prune': 'run_prune'}


# What reading the saved environment may raise: a damaged file, or no home directory to find it in.
SAVED_UNREADABLE = (lab_env.EnvError, RuntimeError, OSError, KeyError)


def refusal(message, remedy=''):
    """The one place that builds the refusal of a defaults file, variable or option."""
    return LabError(message, 'invalid-defaults', remedy)


def shown(text):
    """A name from a file as one safe line: quoted, escaped and short."""
    return json.dumps(str(text)[:60])


def shell_command(*words, path):
    """A command for a shell that names `path`, or None when the name cannot be written on one line.

    The name may come from a stranger's archive: it is quoted for a shell, and `--` keeps a name that starts with a
    hyphen from being an option."""
    text = str(path)
    if not text.isprintable():
        return None
    return ' '.join([words[0], '--', *words[1:], shlex.quote(text)])


def switch(environ):
    """Whether PI_LAB_NO_DEFAULTS=1 turns the files and the variables off. An empty text counts as unset."""
    value = environ.get('PI_LAB_NO_DEFAULTS')
    if not value:
        return False
    if value != '1':
        raise refusal('PI_LAB_NO_DEFAULTS must be 1, or empty or unset', 'Set PI_LAB_NO_DEFAULTS=1 to read no defaults file and none of '
                      'the PI_LAB_ variables that set defaults, or unset it.')
    return True


# Which commands take which key ---------------------------------------------------------------------

def applicable(op, destinations):
    """The keys that command `op` takes, given the destinations of its options, in the order of OPTIONS."""
    if op in OWN_HANDLING:
        return []
    keys = [key for key in OPTIONS if key in destinations]
    if op == 'browser-check':
        keys = [key for key in keys if key != 'profile']  # the command is the browser profile
    return keys


def walk(subparsers, path=()):
    """Every command parser below `subparsers` as (path, parser)."""
    for name, parser in subparsers.choices.items():
        children = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
        if children:
            for child in children:
                yield from walk(child, (*path, name))
        else:
            yield (*path, name), parser


def table(parser):
    """key -> the commands that take it, from the real parser: the table that the documents print."""
    root = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    commands = {key: [] for key in OPTIONS}
    for path, leaf in walk(root):
        for key in applicable(path[0], {action.dest for action in leaf._actions}):
            commands[key].append(' '.join(path))
    return commands


def add_config_option(subparsers):
    """Give every command that takes a default the option --config."""
    for path, leaf in list(walk(subparsers)):
        destinations = {action.dest for action in leaf._actions}
        if applicable(path[0], destinations) and 'config' not in destinations:
            leaf.add_argument('--config', metavar='FILE',
                              help='Read defaults from this file (default: PI_LAB_CONFIG, if set); '
                                   'a missing file is an error')


# Reading one defaults file ---------------------------------------------------------------------------

class Duplicate(ValueError):
    pass


class NotDefaults(Exception):
    """A project file that is a JSON object without a schema: another tool's file of the same name."""


def _members(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise Duplicate(key)
        seen[key] = value
    return seen


class Source:
    """A defaults file that was read: where, its keys (paths made absolute) and the digest of its bytes."""

    def __init__(self, layer, path, values, digest, results_selector):
        self.layer, self.path, self.values, self.digest = layer, path, values, digest
        self.results_selector = results_selector

    def row(self):
        return {'layer': self.layer, 'path': str(self.path), 'sha256': self.digest}


def read_file(layer, path, *, directory=None, name=None, base=None, missing_ok=True):
    """Read a defaults file or return None when it does not exist (and that is allowed).

    `path` is for messages and for the base of relative paths. With `directory` (a descriptor) the file `name` is
    opened relative to it: the project file, whose directory is the current one."""
    kind = {USER: 'The user file', PROJECT: 'The project file', CONFIG: 'The config file'}[layer]
    label = f'{kind} {path}'
    try:
        fd = os.open(name or path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                     dir_fd=directory)
    except (FileNotFoundError, NotADirectoryError):
        if missing_ok:
            return None
        raise refusal(f'{label} does not exist', 'Name an existing file with --config or PI_LAB_CONFIG, or leave both unset.') from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            error = refusal(f'{label} is a symbolic link: a defaults file is never read through a link',
                            'Name the real file that the link points to: set PI_LAB_CONFIG to its path (or pass --config); '
                            'the link is then left alone, also when a directory above the real file is a link. Or replace '
                            'the link by a copy of the file.')
            error.link = True
            raise error from None
        raise refusal(f'{label} cannot be opened ({errno.errorcode.get(exc.errno, exc.errno)})') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise refusal(f'{label} is not a regular file')
        if info.st_uid != os.geteuid():
            fix = shell_command('chown', '"$USER"', path=path)
            raise refusal(f'{label} belongs to another user', 'Change its owner to you' + (f': {fix}' if fix else ''))
        if info.st_mode & stat.S_IWOTH:
            fix = shell_command('chmod', 'o-w', path=path)
            raise refusal(f'{label} can be written by every user', 'Remove that permission' + (f': {fix}' if fix else ''))
        if info.st_size > FILE_LIMIT:
            raise refusal(f'{label} is larger than 64 KiB')
        data = b''
        while len(data) <= FILE_LIMIT:
            chunk = os.read(fd, FILE_LIMIT + 1 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    if len(data) > FILE_LIMIT:
        raise refusal(f'{label} is larger than 64 KiB')
    try:
        document = json.loads(data.decode('utf-8'), object_pairs_hook=_members)
    except Duplicate as exc:
        raise refusal(f'{label} names the key {shown(exc.args[0])} twice') from None
    except UnicodeDecodeError:
        raise refusal(f'{label} is not UTF-8 text') from None
    except json.JSONDecodeError as exc:
        raise refusal(f'{label} is not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}') from None
    except ValueError:
        # json.loads raises a plain ValueError for a number of more than 4300 digits.
        raise refusal(f'{label} is not valid JSON: it holds a number that is too long') from None
    except RecursionError:
        raise refusal(f'{label} is nested too deeply') from None
    if layer == PROJECT and isinstance(document, dict) and 'schema' not in document:
        raise NotDefaults()
    base = Path(path).parent if base is None else Path(base)
    values = check_document(layer, label, document, base)
    results_selector = (os.path.join(base, os.path.expanduser(document['results_dir']))
                        if 'results_dir' in values else None)
    return Source(layer, path, values, hashlib.sha256(data).hexdigest(), results_selector)


def check_document(layer, label, document, base):
    """The keys of a defaults file with their types checked and their paths made absolute."""
    if not isinstance(document, dict):
        raise refusal(f'{label} must hold one JSON object')
    if type(document.get('schema')) is not int or document['schema'] != SCHEMA:
        raise refusal(f'{label} must say "schema": 1')
    values = {}
    for key, value in document.items():
        if key == 'schema':
            continue
        if key not in OPTIONS:
            raise refusal(f'{label} has the unknown key {shown(key)}', 'The keys are ' + ', '.join(OPTIONS) + '.')
        if layer == PROJECT and key not in PROJECT_KEYS:
            raise refusal(f'{label} sets {key}: a project file may set only {", ".join(PROJECT_KEYS)}',
                          f'{key} says what runs and where; it comes from you, not from a project. Set it in your own '
                          'user file, in the environment or on the command line.')
        values[key] = check_value(label, key, value, base, trusted=layer != PROJECT)
    return values


def check_value(label, key, value, base, *, trusted):
    """One value of a file by its type. Nothing quotes the value: a file may hold anything."""
    if key == 'host_gateway':
        if type(value) is not bool:
            raise refusal(f'{label}: {key} must be true or false')
        return value
    if key == 'exclude':
        if (not isinstance(value, list) or len(value) > MAX_PATTERNS
                or not all(isinstance(item, str) and 0 < len(item) <= 255 and item.isprintable() for item in value)):
            raise refusal(f'{label}: exclude must be a list of at most {MAX_PATTERNS} patterns, each a text of 1 to '
                          '255 printable characters')
        return list(value)
    if not isinstance(value, str) or not value or len(value) > TEXT_LIMIT or not value.isprintable():
        raise refusal(f'{label}: {key} must be a text of 1 to {TEXT_LIMIT} printable characters')
    if trusted and key == 'resources' and value in BUNDLED_RESOURCES:
        return BUNDLED_RESOURCES[value]
    if key in PATH_KEYS:
        return os.path.normpath(os.path.join(base, os.path.expanduser(value) if trusted else value))
    return value


# The layers ---------------------------------------------------------------------------------------------

def environment_values(keys, environ, *, keep_results_selector=False):
    """(values, origins) of the PI_LAB_ variables that name these keys; an empty text counts as unset."""
    values, origins = {}, {}
    for key in keys:
        variable = OPTIONS[key][1]
        text = environ.get(variable) if variable else None
        if not text:
            continue
        if '\0' in text:
            raise refusal(f'{variable} holds a NUL character')
        if key == 'host_gateway':
            word = text.strip().lower()
            if word not in TRUE_WORDS | FALSE_WORDS:
                raise refusal(f'{variable} must be one of 1, true, yes, on, 0, false, no, off')
            values[key] = word in TRUE_WORDS
        elif key == 'results_dir' and keep_results_selector:
            path = os.path.expanduser(text)
            values[key] = path if os.path.isabs(path) else os.path.join(os.getcwd(), path)
        elif key in PATH_KEYS:
            values[key] = os.path.abspath(os.path.expanduser(text))
        else:
            values[key] = text
        origins[key] = variable
    return values, origins


def user_file(lab, named=None):
    """The user file. A link in its place is refused, unless the real file it points to is the one that --config or
    PI_LAB_CONFIG names: then its content comes in as the config file and the link is left alone."""
    try:
        path = lab_env.config_dir() / USER_FILE
    except (RuntimeError, OSError, KeyError):
        return None  # no home directory: there is no user file
    try:
        return read_file(USER, path)
    except LabError as exc:
        if getattr(exc, 'link', False) and named and os.path.realpath(path) == named:
            return None
        raise


def project_file(lab, args=None):
    """(Source or None, note): the project file of the current directory, when this command may use it."""
    try:
        here = Path(os.getcwd())
        directory = os.open('.', os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_CLOEXEC', 0))
    except OSError:
        return None, None
    try:
        project = getattr(args, 'project', None)
        if project:
            try:
                same = os.path.samefile(project, '.')
            except OSError:
                same = False
            if not same:
                # Said only when there is a file that this decides about: a command without one prints nothing new.
                return None, (f'{PROJECT_FILE} in the current directory is not used because --project names another '
                              'directory; a project file applies to the project it lies in, and only when you run from there'
                              ) if os.path.lexists(PROJECT_FILE) else None
        for place in (Path('/'), Path.home() if os.environ.get('HOME') else None):
            try:
                if place is not None and os.path.samefile(place, here):
                    exists = os.path.lexists(PROJECT_FILE)
                    return None, (f'{PROJECT_FILE} here is not used: the current directory is {"the root directory" if place == Path("/") else "your home directory"}, '
                                  'where a project file would apply to everything run from it') if exists else None
            except (OSError, RuntimeError):
                continue
        try:
            return read_file(PROJECT, here / PROJECT_FILE, directory=directory, name=PROJECT_FILE, base=here), None
        except NotDefaults:
            return None, (f'{PROJECT_FILE} in the current directory has no "schema": 1 and is not read as a defaults file '
                          '(it may belong to another tool)')
    finally:
        os.close(directory)


def config_file(args, environ):
    """(Source or None, origin): the file that --config or PI_LAB_CONFIG names; it must exist."""
    typed = getattr(args, 'config', None)
    if typed is not None:
        if not typed:
            raise refusal('--config needs a file name')
        return read_file(CONFIG, os.path.abspath(os.path.expanduser(typed)), missing_ok=False), '--config'
    text = environ.get('PI_LAB_CONFIG')
    if text:
        return read_file(CONFIG, os.path.abspath(os.path.expanduser(text)), missing_ok=False), 'PI_LAB_CONFIG'
    return None, None


def quoted_path(lab, path):
    """The path of a resources file as a message quotes it."""
    return json.dumps(lab.printable(str(path)), ensure_ascii=False)


def parse_policy(data, label, named):
    """The resource policy in these bytes, validated; `label` says whose file it is, `named` quotes its path."""
    if len(data) > FILE_LIMIT:
        raise refusal(f'{label}: the resources file is larger than 64 KiB: {named}')
    try:
        return resources.validate_policy(json.loads(data.decode('utf-8')))
    except (ValueError, RecursionError, resources.AdmissionError) as exc:
        detail = f' ({exc.args[-1]})' if isinstance(exc, resources.AdmissionError) and exc.args else ''
        raise refusal(f'{label}: the resources file is not a valid resource policy{detail}: {named}') from None


def read_policy(lab, path, label):
    """The resource policy that a layer names, read once: (policy, SHA-256 of the bytes). A link is followed, as for a typed option."""
    named = quoted_path(lab, path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0))
    except OSError:
        raise refusal(f'{label}: resources names a file that cannot be read: {named}') from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise refusal(f'{label}: resources is not a regular file: {named}')
        data = os.read(fd, FILE_LIMIT + 1)
        if len(data) == FILE_LIMIT + 1:
            data += os.read(fd, 1)
    except OSError:
        raise refusal(f'{label}: the resources file cannot be read: {named}') from None
    finally:
        os.close(fd)
    return parse_policy(data, label, named), hashlib.sha256(data).hexdigest()


def require_named_file(args, environ):
    """The file that --config or PI_LAB_CONFIG names must exist, also when every key is typed and it is not read."""
    typed = getattr(args, 'config', None)
    named = typed if typed is not None else environ.get('PI_LAB_CONFIG')
    if typed is not None and not typed:
        raise refusal('--config needs a file name')
    if named and not os.path.lexists(os.path.abspath(os.path.expanduser(named))):
        raise refusal(f'The config file {os.path.abspath(os.path.expanduser(named))} does not exist',
                      'Name an existing file with --config or PI_LAB_CONFIG, or leave both unset.')


def check_project_resources(lab, path):
    """The resources file of a project file, read once: (path, policy, SHA-256). It lies inside the project, is opened
    without a link, and asks for no more of the host (CPUs, memory, PIDs, jobs, parallel build steps, host budget) than
    the built-in limits; build seconds are not compared. The policy that was checked is the one that is used."""
    named = quoted_path(lab, path)
    root = Path(os.getcwd()).resolve()
    try:
        target = Path(path).resolve()
    except (OSError, RuntimeError):
        target = None
    if target is None or not target.is_relative_to(root):
        raise refusal(f'{PROJECT_FILE}: resources must name a file inside the project once links are resolved',
                      'Put the resource policy in the project, or name it in your own user file or on the command line.')
    try:
        regular = stat.S_ISREG(os.lstat(target).st_mode)
        if regular:
            with os.fdopen(input_rules._open_below(root, target), 'rb') as source:
                data = source.read(FILE_LIMIT + 1)
    except (OSError, RuntimeError):
        raise refusal(f'{PROJECT_FILE}: the resources file cannot be read: {named}') from None
    if not regular:
        raise refusal(f'{PROJECT_FILE}: resources is not a regular file: {named}')
    policy = parse_policy(data, PROJECT_FILE, named)
    ceiling = resources.DEFAULTS
    over = [f'{section}.{field}' for section, field in RESOURCE_LIMITS if policy[section][field] > ceiling[section][field]]
    over += [f'{section}.memory' for section in ('runtime', 'build')
             if resources.memory_bytes(policy[section]['memory']) > resources.memory_bytes(ceiling[section]['memory'])]
    if over:
        raise refusal(f'{PROJECT_FILE}: the resources file asks for more than the built-in limits ({", ".join(over)})',
                      'A project may only ask for less than the default. To allow more, pass --resources or name the file '
                      'in your own user file.')
    return str(target), policy, hashlib.sha256(data).hexdigest()


def semantic(key, value, where):
    """Whether the winner for a key is acceptable; `where` says where it came from for the message."""
    if key == 'platform' and value not in PLATFORMS:
        raise refusal(f'{where}: platform must be one of {", ".join(PLATFORMS)}')
    if key == 'profile' and value not in PROFILES:
        raise refusal(f'{where}: profile must be one of {", ".join(PROFILES)}')
    if key == 'image' and not REFERENCE.fullmatch(value):
        raise refusal(f'{where}: image is not a Docker image reference (it must start with a letter or a digit)')
    if key == 'network' and not NETWORK.fullmatch(value):
        raise refusal(f'{where}: network is not none, bridge, endpoint-only or the name of a Docker network')
    # The form of a session id is judged where the session is used (lab_env.resolve_session), as it always was.


# Resolving ------------------------------------------------------------------------------------------------

class Outcome:
    def __init__(self):
        self.values, self.sources, self.origins, self.files, self.notes, self.patterns = {}, {}, {}, [], [], []
        self.policy = None        # (policy, SHA-256) of the resources file of a layer, read once
        self.no_defaults = False  # PI_LAB_NO_DEFAULTS=1
        self.session_in_use = None  # under PI_LAB_NO_DEFAULTS=1: the PI_LAB_SESSION that is read where the session is used


def resolve(lab, keys, builtin, typed, *, args=None, environ=None, ignore=()):
    """Merge the layers for these keys. `builtin` and `typed` map keys to values.

    What was typed is taken as it is, whatever it holds, and a key that was typed is not looked up in a file or the
    environment: a command whose every key is typed reads no file. `ignore` names the keys that a compiled plan fixes:
    they keep their built-in or typed value whatever a file or variable says. With PI_LAB_NO_DEFAULTS=1 only the
    command line and the built-in values are left."""
    environ = os.environ if environ is None else environ
    outcome = Outcome()
    outcome.no_defaults = switch(environ)
    if outcome.no_defaults and getattr(args, 'config', None) is not None:
        raise refusal('--config cannot be used while PI_LAB_NO_DEFAULTS=1: no defaults file is read',
                      'Unset PI_LAB_NO_DEFAULTS, or leave out --config.')
    settled = {key for key in typed if key != 'exclude'}
    wanted = [] if outcome.no_defaults else [key for key in keys if key not in ignore and key not in settled]
    if not wanted and not outcome.no_defaults:
        require_named_file(args, environ)  # a file that was named and is missing is an error, also when nothing is read
    if outcome.no_defaults and 'session' in keys and 'session' not in settled and environ.get('PI_LAB_SESSION'):
        outcome.session_in_use = environ['PI_LAB_SESSION']
    layers = [(BUILT_IN, {key: value for key, value in builtin.items() if key in keys})]
    origins = {BUILT_IN: {}, COMMAND: {key: OPTIONS[key][0] for key in typed}}
    sources = []
    config, config_origin = config_file(args, environ) if wanted else (None, None)
    user = user_file(lab, os.path.realpath(config.path) if config is not None else None) if wanted else None
    project = None
    if set(wanted) & set(PROJECT_KEYS):
        project, note = project_file(lab, args)
        if note:
            outcome.notes.append(note)
    # Interventions must check the path the operator selected before any components are collapsed.
    keep_results_selector = getattr(args, 'op', None) in ('steer', 'extend-budget')
    for source in (user, project, config):
        if source is not None:
            sources.append(source)
            values = {key: value for key, value in source.values.items() if key in wanted}
            if keep_results_selector and 'results_dir' in values:
                values['results_dir'] = source.results_selector
            layers.append((source.layer, values))
            origins[source.layer] = {key: str(source.path) for key in source.values}
    if config is not None:
        origins[CONFIG] = {key: f'{config_origin} ({config.path})' for key in config.values}
    variables, variable_origins = environment_values(wanted, environ, keep_results_selector=keep_results_selector)
    layers.append((ENVIRONMENT, variables))
    origins[ENVIRONMENT] = variable_origins
    layers.append((COMMAND, {key: value for key, value in typed.items() if key == 'exclude'}))
    values, which = defaults_layers.resolve(layers)
    for key in settled:
        values[key], which[key] = typed[key], COMMAND
    where = lambda key: (origins[ENVIRONMENT][key] if which[key] == ENVIRONMENT
                         else f'{LAYER_TEXT[which[key]].capitalize()} ({origins[which[key]].get(key, "")})')
    if which.get('resources') == PROJECT:
        values['resources'], policy, digest = check_project_resources(lab, values['resources'])
        outcome.policy = (policy, digest)
    elif which.get('resources') in (USER, CONFIG, ENVIRONMENT):
        outcome.policy = read_policy(lab, values['resources'], where('resources'))
    for key in ('image', 'platform', 'profile', 'host_gateway', 'results_dir', 'network', 'session'):
        if key in values and which[key] not in (BUILT_IN, COMMAND):
            semantic(key, values[key], where(key))
    outcome.values, outcome.sources, outcome.origins, outcome.files = values, which, origins, [s.row() for s in sources]
    if 'exclude' in values:
        owner = {}
        for name, mapping in layers:
            for pattern in mapping.get('exclude', ()):
                owner.setdefault(pattern, name)
        outcome.patterns = [{'pattern': pattern, 'source': owner[pattern],
                             'origin': origins.get(owner[pattern], {}).get('exclude')} for pattern in values['exclude']]
    return outcome


def describe(outcome, keys, *, record=False):
    """What is in effect: every key with its value and where the value came from.

    In a record (summary.json, the dry run) a session id is only said to be set, not written down."""
    rows = {}
    for key in keys:
        if key == 'exclude':
            rows[key] = {'value': list(outcome.values.get('exclude', [])), 'source': list(outcome.sources.get('exclude', [])),
                         'patterns': [dict(row) for row in outcome.patterns]}
            continue
        source = outcome.sources.get(key, BUILT_IN)
        row = {'value': outcome.values.get(key), 'source': source, 'origin': outcome.origins.get(source, {}).get(key)}
        if key == 'resources' and outcome.policy is not None:
            row['sha256'] = outcome.policy[1]
        if key == 'session':
            if outcome.session_in_use:
                # Switched off, but PI_LAB_SESSION is read where the session is used: the record says so.
                row.update(value=outcome.session_in_use, source=ENVIRONMENT, origin='PI_LAB_SESSION')
            row['set'] = bool(row['value'])
            if record:
                del row['value']
        rows[key] = row
    return rows


# The typed options ---------------------------------------------------------------------------------------

def _without_defaults(parser):
    parser.set_defaults()
    for action in parser._actions:
        action.default = argparse.SUPPRESS
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                _without_defaults(child)


def typed_options(make_parser, tokens, explicit):
    """The keys whose option was typed, also when it was typed in an abbreviated spelling.

    The command line is parsed once more by a parser that has no default values, so that only what was
    typed shows up. Should that fail the spelled-out options of `explicit` are all there is."""
    try:
        parser = make_parser()
        _without_defaults(parser)
        found = set(vars(parser.parse_args(tokens)))
    except (SystemExit, Exception):
        found = {key for key, (option, _) in OPTIONS.items() if option in explicit}
    return {key for key in OPTIONS if key in found}


def builtin_default(lab, args, key, typed):
    if key == 'image' and args.op == 'ensure-image' and getattr(args, 'pi_version', '') and key not in typed:
        # A build for another release must not take the name that stands for the newest one.
        if re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?', args.pi_version):
            return 'pi-agent-tests:core-' + args.pi_version
    return getattr(args, key)


# The names that this package gives to images say which Pi release they hold.
NAMED_RELEASE = re.compile(r'docker\.io/library/pi-agent-tests:(?:core|browser)-(\d+\.\d+\.\d+)(?![\d.])')


def named_release(lab, image):
    """The Pi release in the name of an image of this package, however the name is spelled; else None."""
    match = NAMED_RELEASE.match(lab.tagged_name(image))
    return match[1] if match else None


def named_for_another_release(lab, args, image):
    """Whether `ensure-image --pi-version X` must not build or reuse under `image`, a name for another release."""
    pin = getattr(args, 'pi_version', '')
    return (args.op == 'ensure-image' and pin in lab.release_contracts.RELEASES and getattr(args, 'from_image', None) is None
            and named_release(lab, image) not in (None, pin))


def exclude_line(lab, outcome):
    """One line for the terminal: how many exclude patterns came from which layer; the project file is named."""
    counts = {}
    for row in outcome.patterns:
        counts[row['source']] = counts.get(row['source'], 0) + 1
    parts = []
    for layer, count in counts.items():
        text = f'{count} pattern{"" if count == 1 else "s"}' if not parts else str(count)
        text += f' from {LAYER_TEXT[layer]}'
        if layer == PROJECT:
            origin = next(row['origin'] for row in outcome.patterns if row['source'] == PROJECT)
            text += f' ({lab.printable(str(origin))}: files that match are left out of the copy)'
        parts.append(text)
    return 'exclude: ' + ', '.join(parts)


def apply(lab, args, make_parser, tokens):
    """Put the defaults of the files and the environment into the parsed arguments of a command.

    Only an option that was not typed is changed, and only when a layer above the built-in value sets it. The
    record of what is in effect is kept in `args._cli_defaults`."""
    keys = applicable(args.op, set(vars(args)))
    if not keys:
        return
    typed = typed_options(make_parser, tokens, getattr(args, '_explicit_options', ()))
    ignore = set(FIXED_BY_COMPILED_PLAN) if getattr(args, 'compiled_plan', None) else set()
    builtin = {key: builtin_default(lab, args, key, typed) for key in keys if key not in typed}
    given = {key: getattr(args, key) for key in keys if key in typed}
    outcome = resolve(lab, keys, {k: v for k, v in builtin.items() if v is not None}, {k: v for k, v in given.items() if v is not None},
                      args=args, ignore=ignore)
    changed = []
    for key in keys:
        source = outcome.sources.get(key)
        if key == 'exclude':
            if any(name not in (BUILT_IN, COMMAND) for name in source or ()):
                args.exclude = list(outcome.values['exclude'])
                changed.append(key)
        elif (key == 'image' and key not in typed and source not in (None, BUILT_IN)
              and named_for_another_release(lab, args, outcome.values[key])):
            other, args.image = outcome.values[key], builtin[key]
            args.reuse = [other, *args.reuse]  # still looked at: it is reused when it holds the release that was asked for
            lab.note(f'{outcome.origins[source]["image"]} sets image to {other}, a name for Pi {named_release(lab, other)}. '
                     f'Pi {args.pi_version} goes under {args.image}; {other} and that setting stay, so pass --image '
                     f'{args.image} to later commands.')
        elif key not in typed and source not in (None, BUILT_IN) and key not in ignore:
            setattr(args, key, outcome.values[key])
            changed.append(key)
        elif key == 'image' and key not in typed and builtin.get(key) != getattr(args, key):
            args.image = builtin[key]
    if 'host_gateway' in keys and 'host_gateway' not in ignore and outcome.sources.get('host_gateway') in (USER, CONFIG, ENVIRONMENT):
        args._host_gateway_decided = True  # a layer above the saved mapping spoke, true or false (a typed flag is true anyway)
    if outcome.policy is not None and 'resources' in changed:
        args._defaults_policy = outcome.policy[0]  # the policy that was checked is the one that is used
    record = {'schema': SCHEMA, 'command': args.op, 'no_defaults': outcome.no_defaults,
              'keys': describe(outcome, keys, record=True), 'files': outcome.files}
    if ignore:
        record['fixed_by_compiled_plan'] = [key for key in keys if key in ignore]
    args._cli_defaults = record
    for note in outcome.notes:
        lab.note(note)
    named = [key for key in changed if key != 'exclude']
    if named:
        lab.note('Defaults in effect: ' + ', '.join(f'{key} ({LAYER_TEXT[outcome.sources[key]]})' for key in named))
    if 'exclude' in changed:
        lab.note('Defaults in effect: ' + exclude_line(lab, outcome))
    if args.op == 'runs' and getattr(args, 'runs_op', None) == 'prune' and args.yes:
        source = outcome.sources.get('results_dir', BUILT_IN)
        where = outcome.origins.get(source, {}).get('results_dir') or ''
        lab.note(f'Results directory: {lab.printable(str(args.results_dir))} (from {LAYER_TEXT[source]}'
                 f'{": " + lab.printable(where) if where else ""})')


def saved_mapping_applied(args, origin):
    """The saved host mapping took effect for this command: the record and the terminal say so, as the launches show it."""
    row = ((getattr(args, '_cli_defaults', None) or {}).get('keys') or {}).get('host_gateway')
    if row is not None:
        row.update(value=True, source=SAVED, origin=str(origin))
        _lab().note(f'Defaults in effect: host_gateway ({LAYER_TEXT[SAVED]}: saved with `env save --host-gateway`)')


def host_mapping_forced(args, source):
    """A run that the program itself gives the mapping (indexed inference: its gateway network needs it): the record says so."""
    row = ((getattr(args, '_cli_defaults', None) or {}).get('keys') or {}).get('host_gateway')
    if row is not None:
        row.update(value=True, source=source, origin=None)


def mapping_hint(args, endpoint):
    """Why a saved endpoint may be unreachable: its mapping was saved but a default switched it off."""
    if getattr(args, 'endpoint', None):
        return ''  # an endpoint file was named: the saved environment is not in use
    try:
        saved = lab_env.load_saved()
    except SAVED_UNREADABLE:
        return ''
    if not (getattr(args, '_host_gateway_decided', False) and not args.host_gateway and saved and lab_env.saved_host_gateway(saved[1])
            and 'host.docker.internal' in ' '.join(str(endpoint.get(key, '')) for key in ('base_url', 'host_base_url'))):
        return ''
    row = ((getattr(args, '_cli_defaults', None) or {}).get('keys') or {}).get('host_gateway') or {}
    return (' The saved environment was saved with --host-gateway and names host.docker.internal, but host_gateway is false '
            f'({row.get("source", "a default")}): on Linux a container cannot resolve that name without the mapping. '
            'Remove that default, or set PI_LAB_HOST_GATEWAY=1 for this command.')


def failure_document(args, failure):
    """The document that a command with a document of its own prints when the defaults are refused before it starts."""
    kind = DOCUMENT_KINDS.get(args.op) or (RUNS_KINDS.get(getattr(args, 'runs_op', None)) if args.op == 'runs' else None)
    if kind is None:
        return None
    return {'schema': 1, 'document_type': kind, 'status': failure['status'], 'reason': failure['reason'],
            'remedy': failure['remedy'], 'exit_code': failure['exit_code']}


# The image name that changed ----------------------------------------------------------------------------

def image_hint(lab, image):
    """What to add to the remedy of a missing image when it is the built-in name that earlier versions did not use."""
    if image != lab.DEFAULT_IMAGE:
        return ''
    return (f' The built-in image name is {image} since it names the Pi release; earlier versions used pi-agent-tests:core. '
            'An image you built under that name is not found under this one. Pass --image pi-agent-tests:core (or set '
            'image once in defaults.json, see `defaults show`), or, if that image carries this Pi release, give it the '
            f'new name with `docker image tag pi-agent-tests:core {shlex.quote(image)}`.')


def reused_name(lab, args, contract):
    """The name a reused image takes in `ensure-image`: the one that was asked for. Only when the built-in name applies
    (no --image, no --pi-version, no default from a layer) it is taken from the release that the image carries, so that
    an image of an older release never gets the name of the newest."""
    row = ((getattr(args, '_cli_defaults', None) or {}).get('keys') or {}).get('image') or {}
    release = contract.get('release') if isinstance(contract, dict) else None
    if row.get('source') != BUILT_IN or args.image != lab.DEFAULT_IMAGE or not isinstance(release, str) \
            or not re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?', release):
        return args.image
    return 'pi-agent-tests:core-' + release


# `defaults show` ---------------------------------------------------------------------------------------------

NOTES = {
    'host_gateway': 'An environment saved with `env save --host-gateway` switches it on for run, smoke and preflight when they take '
                    'their endpoint from it (not with --endpoint): the saved environment is above the built-in value and below the '
                    'user file. A `false` in a file, or PI_LAB_HOST_GATEWAY=0, switches it off, also against the saved mapping; a '
                    'flag cannot be switched off on a command line.',
    'exclude': 'Exclude patterns of every layer are added to each other, the built-in exclusions stay, and the project file '
               'may hide files from the copy: the pattern list says which layer each one came from.',
    'session': 'A session id read from a file is used by doctor, preflight, smoke and run only; `env` and the experiment '
               'commands read PI_LAB_SESSION as before.',
}


def register(subparsers):
    defaults = subparsers.add_parser('defaults', help='Show the defaults that files and the environment set for options')
    actions = defaults.add_subparsers(dest='defaults_op', required=True, metavar='COMMAND')
    show = actions.add_parser('show', help='Print every default option with its value and where the value comes from')
    show.add_argument('--config', metavar='FILE',
                      help='Read defaults from this file (default: PI_LAB_CONFIG, if set); a missing file is an error')
    show.add_argument('--format', choices=['text', 'json'], default='text',
                      help='Print text or one JSON document ({text,json}, default: %(default)s)')
    show.set_defaults(handler=handler)


def _lab():
    # pi_lab runs as __main__ from the command line; never import it a second time.
    for name in ('pi_lab', '__main__'):
        module = sys.modules.get(name)
        if callable(getattr(module, 'find_run_dir', None)):
            return module
    import pi_lab
    return pi_lab


def handler(args):
    """`defaults show`; under --format json stdout carries one document, also when it fails."""
    lab = _lab()
    report = {'schema': 1, 'document_type': 'defaults_report'}
    try:
        show(lab, args, report)
    except Exception as exc:
        if lab.json_output():
            failure = lab.classify_failure(exc)
            lab.emit_document({**report, 'status': failure['status'], 'reason': failure['reason'],
                               'remedy': failure['remedy'], 'exit_code': failure['exit_code']})
        raise
    if lab.json_output():
        lab.emit_document({**report, 'status': 'SHOWN', 'exit_code': 0})
    return 0


def show(lab, args, report):
    builtin = {'image': lab.DEFAULT_IMAGE, 'profile': 'core', 'host_gateway': False, 'results_dir': lab.default_runs_dir(),
               'network': 'bridge'}
    outcome = resolve(lab, list(OPTIONS), builtin, {}, args=args)
    commands = table(lab.parser())
    rows = describe(outcome, OPTIONS)
    try:
        saved = lab_env.load_saved()
    except SAVED_UNREADABLE:
        saved = None
    if saved and lab_env.saved_host_gateway(saved[1]) and rows['host_gateway']['source'] == BUILT_IN:
        rows['host_gateway'].update(value=True, source=SAVED, origin=str(lab_env.endpoint_path()))
    for key, row in rows.items():
        row['option'], row['variable'], row['commands'] = OPTIONS[key][0], OPTIONS[key][1], commands[key]
        if key in NOTES:
            row['note'] = NOTES[key]
    report.update(keys=rows, files=outcome.files, notes=outcome.notes, no_defaults=outcome.no_defaults, order=[BUILT_IN, SAVED, USER, PROJECT, CONFIG, ENVIRONMENT, COMMAND],
                  user_file=_safe_user_path(), project_file=str(Path(os.getcwd()) / PROJECT_FILE))
    if lab.json_output():
        return
    print('Defaults in effect for a command that types none of these options (a typed option wins over all of them):')
    for key, row in rows.items():
        value = row['value']
        text = ('(none)' if not value else ', '.join(value)) if key == 'exclude' else '(none)' if value is None else str(value)
        text = lab.printable(text)
        if key == 'platform' and value is None:
            text = "(none: the platform of the Docker daemon)"
        source = ', '.join(row['source']) or BUILT_IN if key == 'exclude' else row['source']
        origin = '' if key == 'exclude' or not row.get('origin') else f' [{lab.printable(row["origin"])}]'
        print(f'  {key:<13} {text}  <- {source}{origin}')
        if key == 'exclude':
            for entry in row['patterns']:
                print(f'                {lab.printable(entry["pattern"])}  <- {entry["source"]} [{lab.printable(str(entry["origin"]))}]')
    print('Files read:' if outcome.files else 'Files read: none')
    for row in outcome.files:
        print(f'  {row["layer"]}: {lab.printable(row["path"])}')
    print(f'The user file is {lab.printable(str(report["user_file"]))}; the project file is '
          f'{lab.printable(report["project_file"])}.')
    for note in outcome.notes:
        print(f'Note: {lab.printable(note)}')
    if outcome.no_defaults:
        print('PI_LAB_NO_DEFAULTS=1: no defaults file and none of the variables below is read; only the command line and '
              'the built-in values are left. PI_LAB_SESSION is read where a session is used, as it always was.')
    print('Environment: ' + ', '.join(f'{variable} sets {key}' for key, (_, variable) in OPTIONS.items() if variable) + '.')
    for key in ('host_gateway', 'exclude', 'session'):
        print(f'{key}: {NOTES[key]}')


def _safe_user_path():
    try:
        return str(lab_env.config_dir() / USER_FILE)
    except (RuntimeError, OSError, KeyError):
        return None
