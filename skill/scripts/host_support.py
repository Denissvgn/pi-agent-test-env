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
