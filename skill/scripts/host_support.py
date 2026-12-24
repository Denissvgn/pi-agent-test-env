"""What a host must offer: no native Windows, a Docker Engine that is new enough, and the features of its platform.

The standard library is all this module needs, so it loads on a host where the runner itself cannot: the runner
imports `fcntl`, which native Windows does not have.
"""
from __future__ import annotations

import json
import re

# Every mount is written as `bind-recursive=disabled`, which Docker accepts from 25.0 on.
MINIMUM_ENGINE = (25, 0)
MINIMUM_ENGINE_TEXT = '.'.join(map(str, MINIMUM_ENGINE))
_VERSION = re.compile(r'v?(\d{1,6})\.(\d{1,6})(?!\d)')
# `ensure-image --from-image` alone needs more. It saves the base image by id, and the classic image store of 25.0.0
# to 25.0.2 writes such an archive with an index that lists no image.
LAYERED_ENGINE = (25, 0, 3)
LAYERED_ENGINE_TEXT = '.'.join(map(str, LAYERED_ENGINE))
_PATCH_VERSION = re.compile(r'v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?!\d)')

WINDOWS_REASON = 'platform-unsupported'
WINDOWS_MESSAGE = 'native Windows is not supported'
WINDOWS_REMEDY = 'Run this command inside WSL 2, where Docker Desktop offers its Linux engine.'

# The features that need a native ARM64 Docker daemon, with the words a message uses for each.
NATIVE_BUDGETS = 'native-tool-budgets'
COMPILED_PLAN = 'compiled-application-plan'
INDEXED_BUDGETS = 'indexed-native-budgets'
CHROMIUM_USERNS = 'chromium-userns'
ARM64_FEATURES = {
    NATIVE_BUDGETS: 'native tool budgets (max_tool_calls)',
    COMPILED_PLAN: 'a compiled application plan',
    INDEXED_BUDGETS: 'native tool budgets with indexed inference',
    CHROMIUM_USERNS: 'the chromium-userns browser sandbox policy',
}


def refuse_native_windows(platform: str, tokens: list[str]) -> str | None:
    """The one line that refuses native Windows, or None. Cygwin ('cygwin') and WSL ('linux') are other platforms.

    With `--format json` the line is the failure object that every command prints on stderr."""
    if platform != 'win32':
        return None
    if '--format=json' in tokens or any(pair == ('--format', 'json') for pair in zip(tokens, tokens[1:])):
        return json.dumps({'status': 'BLOCKED', 'reason': WINDOWS_REASON, 'phase': None, 'message': WINDOWS_MESSAGE,
                           'remedy': WINDOWS_REMEDY, 'exit_code': 2})
    return f'BLOCKED [{WINDOWS_REASON}]: {WINDOWS_MESSAGE}. {WINDOWS_REMEDY}'


def engine_version(text) -> tuple[int, int] | None:
    """Major and minor of a server version such as `27.3.1-rd` or `28.0.0+dfsg`; None when it names no release.

    An engine built from source without a version reports `0.0.0-dev` or a date after `0.0.0-`: that is a
    placeholder and says nothing about its age."""
    match = _VERSION.match(text.strip()) if isinstance(text, str) else None
    version = (int(match.group(1)), int(match.group(2))) if match else None
    return None if version == (0, 0) else version


def engine_too_old(text) -> bool:
    """True only for a version that can be read and is below the minimum; an unreadable one proves nothing."""
    version = engine_version(text)
    return version is not None and version < MINIMUM_ENGINE


def engine_too_old_for_layers(text) -> bool:
    """True only for a version with a patch number that can be read and is below LAYERED_ENGINE."""
    match = _PATCH_VERSION.match(text.strip()) if isinstance(text, str) else None
    version = tuple(map(int, match.groups())) if match else None
    return version is not None and version != (0, 0, 0) and version < LAYERED_ENGINE


# What `docker info` says about the seccomp profile that a container gets when its command names none.
SECCOMP_BUILTIN, SECCOMP_UNCONFINED, SECCOMP_OWN, SECCOMP_NONE, SECCOMP_UNKNOWN = 'builtin', 'unconfined', 'own', 'none', 'unknown'
SECCOMP_TEXT = {
    SECCOMP_BUILTIN: "Docker's built-in seccomp profile is the default of the daemon, and every container of this runner names it",
    SECCOMP_UNCONFINED: ("The Docker daemon gives containers no seccomp profile by default; the containers of this runner "
                         "use Docker's built-in profile instead"),
    SECCOMP_OWN: ("The Docker daemon has a seccomp profile of its own; the containers of this runner use Docker's built-in "
                  "profile instead of it"),
    SECCOMP_NONE: ("The Docker daemon reports no seccomp support, so containers run without a seccomp profile; "
                   "--network endpoint-only is refused"),
    SECCOMP_UNKNOWN: 'The Docker daemon does not say which seccomp profile it uses, so it is not known whether it supports seccomp',
}
# From here on Docker's AppArmor profile and SELinux policy also cover the 32-bit way to open an AF_VSOCK socket.
VSOCK_ENGINE = (29, 8)
VSOCK_UNSEEN = ('Not visible here: the WSL version (on Windows this needs Docker Desktop 4.98.0 and WSL 3.0.3 or later) and an '
                'SELinux policy that is too old')


def _security_options(info) -> list[str] | None:
    """The security options of the daemon; it writes an empty list as null. None when the answer has another form."""
    if not isinstance(info, dict) or 'SecurityOptions' not in info:
        return None
    options = info['SecurityOptions'] if info['SecurityOptions'] is not None else []
    return options if isinstance(options, list) and all(isinstance(item, str) for item in options) else None


def _security_option(options, name) -> str | None:
    """What follows the name of one option: '' without a profile, None without the option."""
    for item in options:
        first, _, rest = item.partition(',')
        if first == 'name=' + name:
            return rest.removeprefix('profile=')
    return None


def seccomp_profile(info) -> str:
    """One of the SECCOMP_ words. The path of a daemon's own profile is never part of the answer."""
    options = _security_options(info)
    if options is None:
        return SECCOMP_UNKNOWN
    profile = _security_option(options, 'seccomp')
    if profile is None:
        return SECCOMP_NONE
    return {'': SECCOMP_UNKNOWN, 'builtin': SECCOMP_BUILTIN, 'unconfined': SECCOMP_UNCONFINED}.get(profile, SECCOMP_OWN)


def vsock_gap(info, native_platform) -> str:
    """Why 32-bit programs on this AMD64 daemon may open AF_VSOCK sockets, or '' when nothing says so."""
    if native_platform != 'linux/amd64':
        return ''
    version = engine_version(info.get('ServerVersion'))
    options = _security_options(info) or []
    found = []
    if version is None or version < VSOCK_ENGINE:
        found.append('the version of this engine is not known' if version is None else 'this engine is older')
    if _security_option(options, 'apparmor') not in ('', 'default') and _security_option(options, 'selinux') is None:
        found.append("it reports neither Docker's AppArmor profile nor SELinux")
    if not found:
        return ''
    return ("On AMD64 Docker's seccomp profile does not stop a 32-bit program from opening AF_VSOCK sockets, which no network "
            f'mode controls. Docker Engine {".".join(map(str, VSOCK_ENGINE))}.0 or later with AppArmor or SELinux does; '
            + ' and '.join(found))


def podman_info(info) -> bool:
    """`docker info` was answered by Podman itself: the `docker` command is its shim.

    Podman's own document has the sections `host` (with `buildahVersion`), `store` and `version`; Docker's has none."""
    return (isinstance(info, dict) and 'OSType' not in info and isinstance(info.get('host'), dict)
            and 'buildahVersion' in info['host'] and isinstance(info.get('version'), dict))


def podman_message(text) -> bool:
    """A failing `docker` command that is Podman's shim: it names itself at the start of a line.

    A socket path or a context that merely contains the word is no sign."""
    return re.search(r'^(?:Error: )?(?:Cannot connect to Podman\b|Emulate Docker CLI using podman\b)', text or '', re.MULTILINE) is not None


def podman_components(text) -> bool:
    """`docker version --format '{{json .Server}}'` of a Docker client whose server is Podman's compatible API.

    That API calls its first component `Podman Engine`; Docker's is `Engine`."""
    try:
        components = json.loads(text)['Components']
        return any(component['Name'] == 'Podman Engine' for component in components)
    except (ValueError, TypeError, KeyError):
        return False


def platform_capabilities(native_platform) -> frozenset[str]:
    """The features that a Docker daemon of this native platform offers; the one list of them.

    `native_platform` is the platform of the daemon, never the one that --platform selects: an emulated
    container does not qualify."""
    return frozenset(ARM64_FEATURES) if native_platform == 'linux/arm64' else frozenset()


def missing_features(native_platform, features) -> list[str]:
    """Those of `features` that the platform does not offer, in the order of ARM64_FEATURES."""
    offered = platform_capabilities(native_platform)
    return [name for name in ARM64_FEATURES if name in set(features) - offered]


def describe(features) -> str:
    return ', '.join(text for name, text in ARM64_FEATURES.items() if name in features)
