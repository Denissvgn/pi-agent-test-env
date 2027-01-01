#!/usr/bin/env python3
"""Host-side orchestration for real Pi agents. Python 3.12+, local Docker daemon.

The parent has Docker access; children do not. Results live outside the child mount.
See SKILL.md and references/SECURITY.md before use.
"""
from __future__ import annotations
import argparse
import collections
import contextlib
import copy
import datetime as dt
import errno
import fnmatch
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from typing import Any
from urllib.parse import urlsplit
import uuid

import host_support
# Before the first import that fails on native Windows (resources needs fcntl), so that every command says why.
if (_refusal := host_support.refuse_native_windows(sys.platform, sys.argv[1:])) is not None:
    print(_refusal, file=sys.stderr)
    sys.exit(2)

from evidence import analyze
from resources import configure, requested_policy, thread_environment, admission_lock, admission_diagnostic, AdmissionError, TMP_MOUNT
import resources
from builder import limited_build, resolve_base, buildkit_reference, digest_of, layered_build, first_from, LAYER_BASE
import secret_store
import application_credentials
import ownership_registry
import browser_security
import pr_review_gate
import lab_env
import container_route
import stage_control as controls
import input_rules
import workspace_patch
import outcomes
import reply_diagnostics
import reasons
import run_store
import scoring
import segments
import experiments
import agent_profiles
import provenance
import egress
import cli_defaults
import image_contract
from usage_contract import combine as combine_usage, summarize as summarize_usage
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'runtime'))
import key_rules
import no_redirects
import pi_contract
import release_contracts
import untrusted
from untrusted import json_text, printable, printable_command, printable_line, printable_lines, shell_quote
from diagnostics import ContainerStartError, ENVIRONMENT_STATE_CODES, LabError, classify_docker_error, failure_text, first_line, remedy

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'runtime'
# The name says which Pi release the image is for: the newest reviewed one (an earlier name was pi-agent-tests:core).
DEFAULT_IMAGE = 'pi-agent-tests:core-%s' % release_contracts.RELEASES[-1]
DEFAULT_VERSION = ''  # Builds require an explicitly selected, verified Pi version.
TOOLS = {'read', 'write', 'edit', 'bash', 'grep', 'find', 'ls'}
EXCLUDES = {'.git', '.pi', '.agents', '.pi-runtime', '.pi-lab', 'node_modules',
            '.venv', 'venv', '__pycache__', '.DS_Store', '.npmrc', '.netrc', '.ssh', '.aws', '.kube'}
SECRET_PATTERNS = ['.env', '.env.*', '*.pem', '*.key', 'id_rsa*', 'id_ed25519*', 'id_ecdsa*', 'id_dsa*']
# A snapshot never takes these back, whatever --include says. Names are compared in lower case:
# a case-insensitive file system lists ID_RSA and .ENV under the name that was created.
NEVER_INCLUDED = ('*.pem', '*.key', 'id_*')
VERSION_CONTROL = frozenset({'.git'})
_BUILT_IN_EXCLUDES = frozenset(name.casefold() for name in EXCLUDES)
_SECRET_FOLDED = tuple(pattern.casefold() for pattern in SECRET_PATTERNS)
# The reasons a snapshot leaves a path out, in the order the one-line summary names them.
SKIP_CLASSES = (('symbolic link', 'symbolic links'), ('version-control directory', 'version-control directories'),
                ('secret pattern', 'secret patterns'), ('excluded name', 'excluded names'),
                ('--exclude pattern', '--exclude patterns'), ('special file', 'special files'),
                ('unreadable path', 'unreadable paths'), ('changed during copy', 'changed during copy'))
ACTIVE: set[str] = set()
EXIT_NEEDS_SECRET = 3
# The output of the running command. main() sets it from --format and the command name; cli() resets it.
# In json format a failure is one object on stderr, a document is one object on stdout, and human notes
# are not printed on stderr at all, so a failing command's stderr parses as a single JSON document.
OUTPUT = outcomes.OUTPUT
# The commands whose stdout is always one JSON document, with the document type each prints.
DOCUMENT_TYPES = {'ensure-image': 'image_receipt', 'doctor': 'doctor_report', 'preflight': 'preflight_report',
                  'run': 'run_result', 'smoke': 'run_result'}


def json_output() -> bool:
    return OUTPUT['format'] == 'json'


def note(text: str) -> None:
    """Human text for the terminal: stderr, unless the command's output is JSON."""
    if not json_output():
        print(printable_lines(text), file=sys.stderr)


def emit_document(value: dict, **options) -> None:
    """Print one JSON document on stdout; the failure path checks that it printed one."""
    OUTPUT['document'] = True
    print(json_text(value, **{'indent': 2, **options}))


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save(path: Path, value: Any) -> None:
    """Atomic parent-side JSON write. Never call this on a child-writable path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise LabError(f'Refusing symlinked parent record: {path}', 'symlink-refused')
    temp = path.with_name('.' + path.name + '-' + uuid.uuid4().hex)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', errors='backslashreplace') as output:  # half of a character, as JSON allows it, is written as its escape
            output.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def command(argv: list[str], timeout: int = 30, required: bool = True):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LabError(f'{argv[0]}: {exc}', 'command-failed') from exc
    if required and result.returncode:
        raise LabError(result.stderr.strip() or result.stdout.strip() or f'Command exited {result.returncode}: {argv[0]}', 'command-failed')
    return result


def norm_arch(value: str) -> str:
    return {'aarch64': 'arm64', 'arm64': 'arm64', 'x86_64': 'amd64', 'amd64': 'amd64'}.get(value, value)


def docker_failure(prefix: str, text: str, reason: str) -> LabError:
    """A Docker blocker whose message keeps the first line to 300 characters, cut after known keys are hidden.

    The uncut line travels in `uncut` so that `doctor`, which learns its keys later, can hide them before it cuts."""
    line = first_line(text, None)
    shown = application_credentials.Redactor(secret_store.diagnostic_secrets()).value(line)[:300]
    error = LabError(f'{prefix}: {shown}', reason, remedy(reason))
    error.uncut = (prefix, line)
    return error


def docker_info() -> dict:
    """`docker info`, with permission/daemon/CLI failures turned into actionable blockers."""
    if not shutil.which('docker'):
        raise LabError('Docker CLI not found on this host.', 'docker-cli-missing', remedy('docker-cli-missing'))
    try:
        result = command(['docker', 'info', '--format', '{{json .}}'], timeout=30, required=False)
    except LabError as exc:
        raise docker_failure('Docker check failed', str(exc), classify_docker_error(str(exc))) from None
    if getattr(result, 'returncode', 0):
        text = (getattr(result, 'stderr', '') or '') + '\n' + (getattr(result, 'stdout', '') or '')
        if host_support.podman_message(text):
            raise LabError(PODMAN_MESSAGE, 'unsupported-engine', remedy('unsupported-engine'))
        raise docker_failure('Docker daemon is not usable', getattr(result, 'stderr', '') or text,
                             classify_docker_error(text))
    try:
        info = json.loads(result.stdout)
    except ValueError:
        raise LabError('docker info returned non-JSON output', 'docker-error', remedy('docker-error')) from None
    if info.get('ServerErrors'):
        # A lone surrogate in the JSON answer cannot be encoded: keep it visible as an escape instead.
        text = ' '.join(map(str, info['ServerErrors'])).encode('utf-8', 'backslashreplace').decode('utf-8')
        raise docker_failure('Docker daemon is not usable', text, classify_docker_error(text))
    return info


PODMAN_MESSAGE = 'The docker command is answered by Podman, which this runner does not support'
# The reasons of an engine that cannot run any container of this runner. No image and no build changes them.
ENGINE_REASONS = frozenset({'docker-cli-missing', 'docker-context-invalid', 'docker-daemon-unavailable',
                            'docker-permission-denied', 'docker-remote', 'docker-resources-unusable', 'docker-too-old',
                            'docker-unavailable', 'unsupported-engine'})


def require_engine(info: dict) -> str:
    """Refuse an engine that is Podman or older than the minimum; returns what could not be established, or ''.

    Only a version that can be read refuses: one that is missing or has another form is no proof of an old
    engine, so it is admitted and named, and the image probe, the first container, shows what the engine does."""
    version = info.get('ServerVersion')
    if host_support.podman_info(info):
        raise LabError(PODMAN_MESSAGE, 'unsupported-engine', remedy('unsupported-engine'))
    if host_support.engine_version(version) is not None and not host_support.engine_too_old(version):
        return ''
    # Podman numbers its own releases, so behind a Docker client it looks like an old engine. Ask only here.
    try:
        server = command(['docker', 'version', '--format', '{{json .Server}}'], required=False)
        podman = server.returncode == 0 and host_support.podman_components(server.stdout)
    except LabError:
        podman = False
    if podman:
        raise LabError(PODMAN_MESSAGE, 'unsupported-engine', remedy('unsupported-engine'))
    shown = repr(version[:64]) if isinstance(version, str) else 'no version'
    if host_support.engine_too_old(version):
        raise LabError(f'Docker Engine {shown} is older than {host_support.MINIMUM_ENGINE_TEXT}, the minimum of this runner',
                       'docker-too-old', remedy('docker-too-old'))
    return (f'The Docker engine reports {shown}, which cannot be compared with the minimum, '
            f'{host_support.MINIMUM_ENGINE_TEXT}')


def daemon_platform(info: dict) -> str:
    """The native platform of the daemon; the host's machine stands in only when the daemon names none."""
    return 'linux/' + (norm_arch(info.get('Architecture', '')) or norm_arch(platform.machine()))


def required_features(args, plan: dict | None = None) -> set[str]:
    """The platform-bound features (host_support.ARM64_FEATURES) that these options and this plan use."""
    features = set()
    if any(egress.NATIVE_BUDGET_FIELDS & set(task) for task in (plan or {}).get('agents', [])):
        features.add(host_support.NATIVE_BUDGETS)
        if any(getattr(args, name, None) for name in ('inference_env', '_indexed_plan_selection', '_indexed_session')):
            features.add(host_support.INDEXED_BUDGETS)
    if getattr(args, 'compiled_plan', None):
        features.add(host_support.COMPILED_PLAN)
    if getattr(args, 'browser_sandbox_policy', 'docker-default') == 'chromium-userns':
        features.add(host_support.CHROMIUM_USERNS)
    return features


def require_platform_features(args, features) -> None:
    """Refuse, right after the host check and before any container, a feature the daemon's platform does not offer."""
    native = getattr(args, 'native_platform', None) or 'unknown'
    missing = host_support.missing_features(native, features)
    if missing:
        raise LabError(f'A native linux/arm64 Docker daemon is needed for {host_support.describe(missing)}; '
                       f'this daemon is {native}', 'feature-requires-arm64', remedy('feature-requires-arm64'))


def require_run_user(args) -> None:
    """Containers never run as root: a user or group id that the options give is refused from the options alone."""
    if args.uid <= 0 or args.gid < 0:
        raise LabError('Use a non-root host user (or explicitly choose a nonzero --uid and prepare ownership).', 'root-user-refused')


def require_supported_platform(platform: str) -> None:
    """The container platforms of this skill; a platform that the options name is decided without the daemon."""
    if platform not in ('linux/arm64', 'linux/amd64'):
        raise LabError(f'This skill supports linux/arm64 and linux/amd64, found {platform}', 'platform-unsupported')


def note_kernel_filters(args, info: dict) -> None:
    """One line for each command about a daemon whose containers have another seccomp profile, or a known gap in it."""
    if OUTPUT['kernel_filters']:
        return
    OUTPUT['kernel_filters'] = True
    profile = host_support.seccomp_profile(info)
    if profile not in (host_support.SECCOMP_BUILTIN, host_support.SECCOMP_UNKNOWN):
        note('Note: ' + host_support.SECCOMP_TEXT[profile] + '.')
    gap = host_support.vsock_gap(info, args.native_platform) if getattr(args, 'network', None) == egress.MODE else ''
    if gap:
        note(f'Note: {gap}. {host_support.VSOCK_UNSEEN}.')


def require_host(args) -> dict:
    info = docker_info()
    unknown = require_engine(info)
    if info.get('OSType') != 'linux':
        raise LabError('A Linux container engine is required', 'docker-unavailable')
    if unknown:
        note(unknown + '. Continuing; the image probe shows whether the engine accepts the mounts.')
    context = command(['docker', 'context', 'show']).stdout.strip()
    ctx = json.loads(command(['docker', 'context', 'inspect', context]).stdout)[0]
    endpoint = os.environ.get('DOCKER_HOST') or ctx.get('Endpoints', {}).get('docker', {}).get('Host', '')
    if endpoint.startswith(('ssh://', 'tcp://', 'http://', 'https://')):
        raise LabError('Remote Docker daemon not supported by this runner: bind sources must exist on the daemon host.',
                       'docker-remote', remedy('docker-remote'))
    require_run_user(args)
    host_machine = norm_arch(platform.machine())
    daemon_arch = norm_arch(info.get('Architecture', ''))
    if getattr(args, 'browser_sandbox_policy', 'docker-default') == 'chromium-userns' and daemon_arch != 'arm64':
        raise LabError('chromium-userns requires observed ARM64 daemon architecture; host inference or emulation is insufficient',
                       'feature-requires-arm64', remedy('feature-requires-arm64'))
    if args.platform is None:
        args.platform = 'linux/' + (daemon_arch or host_machine)
    require_supported_platform(args.platform)
    args.native_platform = daemon_platform(info)
    egress.require_seccomp(sys.modules[__name__], args, info)
    note_kernel_filters(args, info)
    registry=ownership_registry.CURRENT.get()
    if registry is not None:registry.bind_daemon(info.get('ID'))
    try:
        limits = configure(args, info)
    except resources.DockerResourcesError as exc:
        raise LabError(str(exc), 'docker-resources-unusable') from exc
    return {'docker_context': context, 'docker_version': info.get('ServerVersion'),
            'host_machine': host_machine, 'daemon_architecture': daemon_arch,
            'native_platform': args.native_platform, 'selected_platform': args.platform, 'resources': limits}


def checked_path(path: Path, *, follow_final=True) -> Path:
    path = path.expanduser()
    result = path.resolve() if follow_final else path.parent.resolve() / path.name
    if any(c in str(result) for c in ',\n\r'):
        raise LabError('Docker bind source paths containing commas or newlines are not supported', 'path-unsupported')
    return result


DESCRIPTOR = re.compile(r'/dev/stdin|/dev/fd/[0-9]+|/proc/self/fd/[0-9]+')


def input_path(path: Path) -> Path:
    """The path of an input file that is read once. Standard input and an open descriptor (`<(...)` names
    /dev/fd/N, zsh on Linux /proc/self/fd/N) stay as given: on Linux their link names a pipe that no path
    reaches. Every other path is what checked_path makes of it."""
    if DESCRIPTOR.fullmatch(str(path)):
        return path
    return checked_path(path)


def state_dir(workspace: Path, label: str, uid: int | None = None) -> Path:
    p = workspace
    p.mkdir(parents=True, exist_ok=True)
    for part in ('.pi-lab', label):
        p = p / part
        if p.is_symlink():
            raise LabError(f'Refusing symlinked runtime directory: {p}', 'symlink-refused')
        p.mkdir(exist_ok=True)
    for name in ('agent', 'home', 'tmp', 'cache', 'config', 'run', 'sessions'):
        dest = p / name
        if dest.is_symlink():
            raise LabError(f'Refusing symlink: {dest}', 'symlink-refused')
        dest.mkdir(exist_ok=True)
        if name == 'run':
            dest.chmod(0o700)
    if uid is not None:
        for path in [p, *p.iterdir()]:
            path.chmod(0o700 if uid == os.getuid() else 0o777)
    return p


def control_channels(control: Path, uid: int | None = None) -> tuple[Path, Path]:
    """Initialize fresh trusted sources before launch; errors fail closed."""
    inbox, outbox = control / 'inbox', control / 'outbox'
    for path in (inbox, outbox):
        if path.is_symlink():
            raise LabError(f'Refusing symlinked control channel: {path}', 'symlink-refused')
        path.mkdir(parents=True, exist_ok=True)
    same_user = hasattr(os, 'getuid') and uid == os.getuid()
    outbox.chmod(0o700 if same_user else 0o777)
    return inbox, outbox


def docker_args(args, image: str, workspace: Path, control: Path, state: Path,
                name: str, network: str, access: str = 'rw', key: bool = False, helpers: Path | None = None) -> list[str]:
    runtime = '/pi-state'
    helpers = helpers or RUNTIME
    if workspace.resolve()==helpers.resolve() or workspace.resolve() in helpers.resolve().parents:
        raise LabError('Runtime helpers must have no writable project alias', 'path-inside-project')
    result = ['docker', 'run', '--name', name, '--init', '--platform', args.platform,
              '--label=org.pi-agent-test-env.managed=1',
              '--label=org.pi-agentic-development.managed=1',
              '--label=' + ownership_registry.run_label((getattr(args, '_attempt_identity', None) or {}).get('run_id')),
              '--read-only', '--user', f'{args.uid}:{args.gid}', '--cap-drop=ALL',
              '--security-opt=no-new-privileges=true', '--ipc=none', '--pids-limit', str(getattr(args, 'pids_limit', 256)),
              '--memory', args.memory, '--memory-swap', args.memory, '--cpus', str(args.cpus), '--network', network,
              '--workdir=/workspace', '--entrypoint=python3', '--tmpfs', TMP_MOUNT,
              '--mount', f'type=bind,src={workspace},dst=/workspace,bind-recursive=disabled' + (',readonly' if access == 'ro' else ''),
              '--mount', f'type=bind,src={helpers},dst=/opt/pi-lab,readonly,bind-recursive=disabled',
              '--mount', f'type=bind,src={control},dst=/opt/pi-control,readonly,bind-recursive=disabled']
    # Construction is pure: never initialize or chmod child-modifiable sources here.
    outbox = control / 'outbox'
    result += ['--mount', f'type=bind,src={outbox},dst=/opt/pi-control/outbox,bind-recursive=disabled',
               '--mount', f'type=bind,src={state},dst={runtime},bind-recursive=disabled']
    env = {'HOME': runtime + '/home', 'PI_CODING_AGENT_DIR': runtime + '/agent',
           'TMPDIR': runtime + '/tmp', 'TMP': runtime + '/tmp', 'TEMP': runtime + '/tmp',
           'XDG_CACHE_HOME': runtime + '/cache', 'XDG_CONFIG_HOME': runtime + '/config',
           'XDG_RUNTIME_DIR': runtime + '/run', 'npm_config_cache': runtime + '/cache/npm',
           'PIP_CACHE_DIR': runtime + '/cache/pip', 'PUPPETEER_CACHE_DIR': runtime + '/cache/puppeteer',
           'PUPPETEER_SKIP_DOWNLOAD': 'true', 'PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD': '1',
           'PUPPETEER_EXECUTABLE_PATH': getattr(args, 'chromium_path', '/usr/bin/chromium'),
           'CHROME_BIN': getattr(args, 'chromium_path', '/usr/bin/chromium'),
           'PI_LAB_READONLY_PROJECT': '1' if access == 'ro' else '0',
           'PI_LAB_STAGE_ACCESS':access,'PI_LAB_NETWORK_MODE':network,
           'PI_LAB_ROOT_READONLY':'1','PI_LAB_RUNTIME_PATH':runtime,
           'HOST_ARCH': getattr(args, 'native_platform', args.platform),
           'CONTAINER_ARCH': args.platform,
           'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1', 'PI_OFFLINE': '1',
           'CHROME_NO_SANDBOX': '1' if args.allow_browser_no_sandbox else '0',
           'CHROME_SOFTWARE_WEBGL': '1' if args.software_webgl else '0',
           'NO_PROXY': '*', 'no_proxy': '*', 'USER': 'pi-lab', 'LOGNAME': 'pi-lab'}
    env.update(thread_environment(getattr(args, 'jobs', 1)))
    for k, v in env.items():
        result += ['--env', f'{k}={v}']
    if getattr(args, 'host_gateway', False):
        result += ['--add-host', 'host.docker.internal:host-gateway']
    if key:
        result += ['--env', 'PI_LAB_API_KEY']
    else:
        # A reused image must not contain credentials (also checked by image_info).
        result += ['--env', 'PI_LAB_API_KEY=']
    result += browser_security.docker_options(args, workspace)
    return egress.contained_arguments(args, network, result + [image, '/opt/pi-lab/worker.py'])


# Bounded Docker calls made by stream_run. Inspecting or removing an exited
# container can take several seconds on a loaded daemon, so post-exit cleanup
# gets its own window instead of whatever process grace remains (10 seconds for
# an unstaged run such as a preflight). In-run signals keep a short bound so the
# supervision loop stays responsive. Unconfirmed cleanup still fails closed.
DOCKER_SIGNAL_SECONDS = 5
DOCKER_CLEANUP_COMMAND_SECONDS = 30
DOCKER_CLEANUP_WINDOW_SECONDS = 60


def note_control_lock_busy(result):
    """Name a busy control-plane lock once in the process record."""
    # A new list: a recovery receipt may share it with an earlier segment record.
    warnings=result.get('control_warnings') or []
    if 'control_lock_busy' not in warnings:result['control_warnings']=[*warnings,'control_lock_busy']


def docker_launch_arguments(argv, logdir):
    """Docker writes this host-only ID after creation and before starting the container."""
    return [*argv[:2], '--cidfile', str(logdir / 'container.cid'), *argv[2:]]


def observe_container_start(result, logdir, code):
    """Observe whether the container started before removing it."""
    state = result.get('container_state', {})
    never_started = state.get('StartedAt') == '0001-01-01T00:00:00Z' and not state.get('OOMKilled')
    if never_started:
        result['started'] = False
    if code is None or any(result.get(key) for key in
            ('cancelled', 'timed_out', 'log_limit_exceeded', 'interrupts_applied', *outcomes.SUPERVISOR_FAULTS)):
        return
    if never_started:
        result.update(launch_failure='docker-error', launch_evidence='container-never-started', docker_exit_code=code)
        return
    # Without the engine's start time, use the reserved CLI exits and ID receipt together.
    if state or code not in (125, 126, 127):
        return
    try:
        if (logdir / 'container.cid').stat().st_size:
            return
    except FileNotFoundError:
        pass
    except OSError:
        return
    detail = ''
    with contextlib.suppress(OSError):
        with (logdir / 'stderr.log').open(errors='replace') as stream:
            detail = stream.read(8192)
    reason = 'docker-too-old' if 'bind-recursive' in detail else classify_docker_error(detail)
    result.update(started=False, launch_failure=reason, launch_evidence='container-id-not-issued', docker_exit_code=code)


def stream_run(argv: list[str], logdir: Path, timeout: int, name: str,
               secret: str = '', max_bytes: int = 64 * 1024 * 1024, stage=None, keep_budget=False, resume_budget=False,
               application_secrets=None, redaction_secrets=(), native_control=None) -> dict:
    """Drain both pipes continuously. Bound wall time/log size; remove the container on all exits."""
    logdir.mkdir(parents=True, exist_ok=True)
    docker_run = argv[:2] == ['docker', 'run']
    registry=ownership_registry.CURRENT.get();launch=None
    if docker_run:
        argv = docker_launch_arguments(argv, logdir)
    if registry is not None and docker_run:
        launch,argv=registry.intent(argv,name,binding={'stage_id':stage[1]['stage_id'],'segment_id':controls.read(stage[0]/'stages'/stage[1]['stage_id']/'state.json').get('segment_id')} if stage else None)
    save(logdir / 'command.json', {'argv': argv, 'api_key_inherited': bool(secret), 'started_at': now()})
    application_secrets = application_secrets or {}
    held_secrets = [secret, *application_secrets.values(), *redaction_secrets]
    redactor = application_credentials.Redactor(held_secrets)
    env = {k: v for k, v in os.environ.items() if not k.startswith('PI_APP_')}
    env.update(application_secrets)
    if secret:
        env['PI_LAB_API_KEY'] = secret
    else:
        env.pop('PI_LAB_API_KEY', None)
    over = threading.Event()
    capture_errors: list[str] = []
    start = time.monotonic()
    ACTIVE.add(name)
    budget = None
    cleanup_deadline = None
    grace = max(0.1, min(30,timeout-stage[1]['original_limits']['timeout_seconds'])) if stage else 10
    p = code = None
    result = {'exit_code': 2, 'started':False, 'timed_out': False, 'log_limit_exceeded': False}
    if key_rules.skips_redaction(held_secrets):
        result['redaction'] = key_rules.SKIPPED
    def drain(pipe, path):
        total = 0
        pending = b''
        try:
            with path.open('wb') as out:
                while True:
                    data = pipe.read(65536)
                    if not data:
                        if pending:
                            out.write(redactor.bytes(pending))
                        break
                    total += len(data)
                    if total > max_bytes:
                        over.set()
                        continue
                    pending += data
                    while b'\n' in pending:
                        line, pending = pending.split(b'\n', 1)
                        out.write(redactor.bytes(line) + b'\n')
                        out.flush()
                    if len(pending) > 16 * 1024 * 1024:
                        over.set()
                        pending = b''
        except Exception as exc:
            capture_errors.append(redactor.value(str(exc)))
            over.set()
        finally:
            pipe.close()
    def cleanup_time():
        return max(.1,(cleanup_deadline or (time.monotonic()+grace))-time.monotonic())
    def docker_command(argv,limit=DOCKER_CLEANUP_COMMAND_SECONDS):
        try:
            return command(argv,timeout=min(limit,cleanup_time()),required=False)
        except (LabError,OSError) as exc:
            return argparse.Namespace(returncode=1,stdout='',stderr=str(exc))
    # Every way out of the body below makes the guard protect the cleanup
    # before control reaches it, so no interrupt can skip it (CleanupGuard).
    guard=resources.CleanupGuard()
    cancelled=False
    try:
        guard.open()
        if stage:
            with controls.bounded_locks():
                budget=controls.read(controls.budget_path(stage[0],stage[1])) if resume_budget else controls.start_budget(stage[0],stage[1],start,grace,native_control=native_control)
            if resume_budget:controls.publish_budget(stage[0],stage[1],budget)
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
        except OSError as exc:
            if not docker_run:
                raise
            reason = ('docker-cli-missing' if isinstance(exc, FileNotFoundError) else
                      'docker-permission-denied' if isinstance(exc, PermissionError) else 'docker-error')
            result.update(launch_failure=reason, launch_evidence='docker-cli-not-executed')
            (logdir / 'stderr.log').write_text(redactor.value(str(exc)), errors='backslashreplace')
            guard.protect()
            return result
        if native_control is not None:native_control.mark_running()
        result['started']=True
        threads = [threading.Thread(target=drain, args=(p.stdout, logdir / 'stdout.jsonl'), daemon=True),
                   threading.Thread(target=drain, args=(p.stderr, logdir / 'stderr.log'), daemon=True)]
        for t in threads:
            resources.start_without_interrupts(t)
        while p.poll() is None:
            if registry is not None:registry.check_cancel()
            # Limits first: no control-plane work may delay their enforcement.
            expired = time.monotonic() >= budget['deadline_host_monotonic'] if budget else time.monotonic()-start > timeout
            if expired or over.is_set():
                result['timed_out'] = not over.is_set()
                result['log_limit_exceeded'] = over.is_set()
                cleanup_deadline=time.monotonic()+grace
                with resources.deferred_interrupts():
                    if docker_run:
                        docker_command(['docker','rm','-f',name])
                    else:
                        os.killpg(p.pid,signal.SIGTERM)
                    try:
                        p.wait(timeout=cleanup_time())
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid,signal.SIGKILL)
                break
            if stage:
                try:
                    with controls.bounded_locks():
                        controls.capture_observations(stage[0],stage[1])
                        budget=controls.process_budget_requests(stage[0],stage[1],native_control=native_control)
                        state=controls.resolve(stage[0],stage[1]['stage_id'])[1]
                        for directive in segments.pending(stage[0],stage[1],state.get('segment_id'),set(result.get('interrupts_applied',[]))):
                            if directive.get('interrupt'):
                                sent=docker_command(['docker','kill','--signal=SIGUSR1',name],DOCKER_SIGNAL_SECONDS) if docker_run else None
                                if sent is None:
                                    try:p.send_signal(signal.SIGUSR1)
                                    except ProcessLookupError:sent=argparse.Namespace(returncode=1)
                                if sent is None or sent.returncode==0:
                                    result.setdefault('interrupts_applied',[]).append(directive['id'])
                                    controls.audit(stage[0],directive,'applied',action='interrupt_signal',host_applied=True)
                except controls.LockBusy:
                    # A helper holds the lock (it may be stopped): skip this
                    # iteration's control processing and evaluate limits again.
                    note_control_lock_busy(result)
            time.sleep(0.1)
        code = p.wait()
        if cleanup_deadline is None:cleanup_deadline=time.monotonic()+grace
        result['exit_code'] = 124 if result['timed_out'] else (2 if over.is_set() else code)
        for t in threads:
            t.join(timeout=cleanup_time())
        if over.is_set() and not capture_errors:
            result['log_limit_exceeded']=True;result['exit_code']=2
        if any(t.is_alive() for t in threads) or capture_errors:
            result['exit_code'] = 2
            result['capture_errors'] = capture_errors or ['Log reader did not finish']
        guard.protect()
    except BaseException as exc:
        cancelled=isinstance(exc,KeyboardInterrupt)
        guard.protect()
        raise
    finally:
        # Every step below has a time bound: Docker calls carry timeouts and the
        # control locks are bounded. Interrupts that arrive meanwhile, such as a
        # second Ctrl-C, are held and delivered once process.json is written.
        with guard, resources.deferred_interrupts():
            if cancelled or guard.interrupted:
                result['exit_code'] = 130
                result['cancelled']=True
            if cleanup_deadline is None:cleanup_deadline=time.monotonic()+grace
            if stage and budget is not None:
                try:
                    try:
                        with controls.bounded_locks():
                            final_budget=controls.process_budget_requests(stage[0],stage[1],closing=not keep_budget,native_control=native_control)
                    except controls.LockBusy:
                        note_control_lock_busy(result)
                        final_budget=controls.settle_budget_without_lock(stage[0],stage[1],closing=not keep_budget,native_control=native_control)
                    result['original_limits']=final_budget['original_limits']
                    result['effective_limits']=final_budget['effective_limits']
                    result['budget_revision']=final_budget['revision']
                    result['cleanup_grace_seconds']=final_budget['cleanup_grace_seconds']
                    if 'native_tool_budget' in final_budget:result['native_tool_budget']=final_budget['native_tool_budget']
                except (OSError,ValueError,controls.ControlError) as exc:
                    result['budget_error']=str(exc);result['exit_code']=2
            if docker_run:
                cleanup_deadline=max(cleanup_deadline,time.monotonic()+DOCKER_CLEANUP_WINDOW_SECONDS)
                inspect = docker_command(['docker', 'inspect', name])
                if inspect.returncode == 0:
                    try:
                        data = json.loads(inspect.stdout)[0]
                        result['container_state'] = {k: data.get('State', {}).get(k) for k in ('ExitCode', 'OOMKilled', 'Error', 'StartedAt')}
                        result['applied_limits'] = {k: data.get('HostConfig', {}).get(k) for k in ('NanoCpus', 'CpuPeriod', 'CpuQuota', 'Memory', 'MemorySwap', 'PidsLimit')}
                        if result['container_state'].get('OOMKilled'):
                            result['exit_code'] = result.get('exit_code') or 137
                    except (ValueError, KeyError, IndexError) as exc:
                        result['inspection_warning'] = str(exc)
                else:
                    result['inspection_warning'] = inspect.stderr.strip()
                observe_container_start(result, logdir, code)
            cleanup = docker_command(['docker', 'rm', '-f', name]) if docker_run else argparse.Namespace(returncode=0,stderr='')
            # `docker run` that is still at work can create the container after a removal that found nothing.
            # Until it has ended, or its container was removed, no answer of Docker proves that nothing is left.
            while (launch is not None and cleanup.returncode and p is not None and p.poll() is None
                   and time.monotonic() < cleanup_deadline):
                time.sleep(.1)
                cleanup = docker_command(['docker', 'rm', '-f', name])
            launching = launch is not None and bool(cleanup.returncode) and p is not None and p.poll() is None
            # Timeout cleanup may already have removed it. A Docker connection failure is not "not found".
            if cleanup.returncode and 'No such container' not in cleanup.stderr:
                result['cleanup_warning'] = cleanup.stderr.strip()
            result['cleanup_confirmed'] = cleanup.returncode == 0 or 'No such container' in cleanup.stderr
            if launch is not None:
                # An unconfirmed launch stays pending in the registry, and the next admission asks again.
                result['cleanup_confirmed']=not launching and registry.confirm_absent(launch)
                result['ownership_launch_id']=launch['launch_id']
            if p is not None:
                if not docker_run:
                    try:os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                elif p.poll() is None:p.kill()
                p.wait()
            ACTIVE.discard(name)
            trigger='timeout' if result['timed_out'] else ('log_limit' if result['log_limit_exceeded'] else ('completed' if result['exit_code']==0 else 'process_error'))
            if result.get('container_state',{}).get('OOMKilled'):trigger='oom'
            if result.get('interrupts_applied') and trigger=='process_error':trigger='interrupted'
            if result.get('launch_failure'):trigger='not_started'
            if result.get('cancelled'):trigger='cancelled'
            result['termination_reason']=trigger
            if not result.get('cleanup_confirmed'):
                result['termination_trigger']=trigger;result['termination_reason']='cleanup_error';result['exit_code']=2
            result['elapsed_seconds'] = round(time.monotonic() - start, 3)
            sanitized = redactor.value(result)
            result.clear(); result.update(sanitized)
            save(logdir / 'process.json', result)
    return result


def inspect_image(image: str):
    """`docker image inspect` of one image. An image that is not present is image-missing; any other
    Docker failure is classified like every other Docker fault."""
    result = command(['docker', 'image', 'inspect', image], required=False)
    if getattr(result, 'returncode', 0):
        text = (getattr(result, 'stderr', '') or '') + '\n' + (getattr(result, 'stdout', '') or '')
        if 'no such image' in text.lower():
            raise LabError(f'Image not present locally: {image}', 'image-missing',
                           remedy('image-missing', image=image) + cli_defaults.image_hint(sys.modules[__name__], image))
        raise docker_failure('Image inspection failed', getattr(result, 'stderr', '') or text, classify_docker_error(text))
    return result


def image_info(image: str, selected_platform: str) -> dict:
    data = json.loads(inspect_image(image).stdout)[0]
    actual = data.get('Os', '') + '/' + norm_arch(data.get('Architecture', ''))
    if actual != selected_platform:
        raise LabError(f'{image}: {actual}, required {selected_platform}. Do not mix Linux ARM64 with linux64/x86 Chrome.', 'image-platform-mismatch')
    if data.get('Config', {}).get('Volumes'):
        raise LabError('Image declares VOLUME entries; implicit writable mounts violate this runtime contract', 'image-unsafe')
    for value in data.get('Config', {}).get('Env') or []:
        name, _, content = value.partition('=')
        if name.startswith('PI_APP_'):
            raise LabError('Image declares the reserved application-credential namespace; use a clean image', 'image-unsafe')
        if content and input_rules.CREDENTIAL_NAME.search(name):
            raise LabError(f'Image contains potential baked credential variable {name}; use a clean image', 'image-unsafe')
    return {'id': data['Id'], 'reference': image, 'platform': actual,
            'repo_digests': data.get('RepoDigests', []), 'created': data.get('Created'),
            'default_user': data.get('Config', {}).get('User') or ''}


def require_started_container(result: dict, phase: str, stage: str) -> None:
    if result.get('launch_failure'):
        raise ContainerStartError(result, phase, stage)


def probe_timeout(environment: dict) -> int:
    """Seconds that the image probe may run: its own 90 and the time limit of every probe of the project environment."""
    return 90 + sum(p['timeout_seconds'] for p in environment['probes'])


def probe_image(args, image: str, observe_only=False) -> dict:
    """Probe the image. `observe_only` asks the helper for the image-contract observation alone, as args.uid."""
    info = image_info(image, args.platform)
    scratch = checked_path(args._attempt_root/'image-probe-work') if getattr(args,'_parallel_session',None) else checked_path(Path.home() / '.cache' / 'pi-agent-test-env')
    scratch.mkdir(parents=True, exist_ok=True)
    # The probe is over when the folder is removed, and the system may refuse for a moment to remove it.
    with tempfile.TemporaryDirectory(prefix='probe-', dir=scratch, ignore_cleanup_errors=True) as td:
        top = Path(td)
        workspace = top / 'workspace'
        control = top / 'control'
        workspace.mkdir()
        control.mkdir()
        environment = environment_for_run(args)
        save(control / 'environment.json', environment)
        (control / 'environment.json').chmod(0o644)
        control_channels(control, args.uid)
        if args.uid != os.getuid():
            control.chmod(0o755)  # the probe reads environment.json as that uid; nothing else is widened
        state = state_dir(top, 'probe', args.uid)
        name = 'pi-lab-probe-' + uuid.uuid4().hex[:10]
        argv = docker_args(args, info['id'], workspace, control, state, name, 'none',
                           helpers=trusted_runtime(Path(args._attempt_root)) if getattr(args,'_parallel_session',None) else None)
        receipt_path=None
        if getattr(args,'_attempt_root',None):
            receipts=Path(args._attempt_root)/'image-probes';receipts.mkdir(exist_ok=True)
            receipt_path=receipts/(name+'.json')
            probe_receipt={'schema':1,'kind':'image_probe',**args._attempt_identity,'container':name,
                           'image':info['id'],'control':str(control),'process':None}
            controls.atomic(receipt_path,probe_receipt)
        try:
            result = stream_run(argv + ['probe', '--profile', args.profile] + (['--observe-only'] if observe_only else []),
                                top / 'logs', probe_timeout(environment), name)
        finally:
            if receipt_path and (top/'logs/process.json').exists():
                probe_receipt['process']=controls.read(top/'logs/process.json')
                controls.atomic(receipt_path,probe_receipt)
        require_started_container(result, 'image', 'image-probe')
        if result['exit_code']:
            detail = (top / 'logs/stderr.log').read_text(errors='replace')[-6000:]
            raise LabError(f'Image capability probe failed: {detail}', 'image-probe-failed')
        try:
            info['capabilities'] = untrusted.loads((top / 'logs/stdout.jsonl').read_bytes())
        except ValueError as exc:
            raise LabError('Image probe did not produce valid JSON', 'image-probe-failed') from exc
        if observe_only:
            return info
        try:
            release_contracts.require_validator_report(info['capabilities'].get('validators')
                                                       if isinstance(info['capabilities'], dict) else None)
        except ValueError as exc:
            raise LabError(str(exc), 'image-incompatible', remedy('image-incompatible')) from exc
        args.chromium_path = info['capabilities'].get('chromium_path', '/usr/bin/chromium')
    return info


def admit_image(image, expected=None):
    try:
        selected = release_contracts.image_identity(image, expected)
        reported = image.get('capabilities', {}).get('release_contract')
        if reported is not None:
            release_contracts.validate_binding(reported, selected['release'])
    except ValueError as exc:
        raise LabError(str(exc), 'unsupported-pi-release',
                       f'Select and qualify an exact reviewed Pi {release_contracts.describe()} image; no fallback.') from exc
    try:
        release_contracts.validate_validators(image.get('capabilities', {}).get('validators'), selected['release'])
    except ValueError as exc:
        raise LabError(str(exc), 'image-incompatible', remedy('image-incompatible')) from exc
    return selected


def require_image_contract(image: dict, other=None) -> dict:
    """Judge a probed image against references/IMAGE-CONTRACT.md, record the clauses in it and refuse a violation."""
    document = image['image_contract'] = image_contract.evaluate(image, other)
    if document['violations']:
        raise LabError(image_contract.violation_message(document), 'image-contract-violated', remedy('image-contract-violated'))
    return document


# A name a build can tag: [host[:port]/]path[:tag], no digest.
TAGGABLE_NAME = re.compile(r'(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*(?::[0-9]+)?/)?[a-z0-9]+(?:(?:\.|_{1,2}|-+)[a-z0-9]+)*'
                           r'(?:/[a-z0-9]+(?:(?:\.|_{1,2}|-+)[a-z0-9]+)*)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?')
LAYER_REMEDY = ('Change the Dockerfile so that the image keeps the Pi release, the Node.js version and the tools of its base, '
                'then run the command again; references/PROJECTS.md has an example.')
LAYER_ENGINE_REMEDY = (f'Upgrade to Docker Engine {host_support.LAYERED_ENGINE_TEXT} or later for `ensure-image '
                       f'--from-image`; the other commands of this runner work on {host_support.MINIMUM_ENGINE_TEXT}.')


def tagged_name(name: str) -> str:
    """The tag as Docker stores it, written in full, so that two spellings of one tag compare equal.

    Docker reads a first part without a dot, a colon or a capital letter, other than localhost, as part of a path
    on docker.io. It takes index.docker.io for docker.io, puts a path of one part under library/ there, and adds
    :latest to a name without a tag."""
    host, slash, path = name.partition('/')
    if not slash or not (host == 'localhost' or '.' in host or ':' in host or host != host.lower()):
        host, path = 'docker.io', name
    if host == 'index.docker.io':
        host = 'docker.io'
    if host == 'docker.io' and '/' not in path:
        path = 'library/' + path
    return f'{host}/{path}' if ':' in path.rsplit('/', 1)[-1] else f'{host}/{path}:latest'


def layer_request(args):
    """What `--from-image` takes, judged before Docker is asked anything; returns (Dockerfile, context, SHA-256)."""
    chosen = [option for option, value in (('--base-image', args.base_image), ('--pi-version', args.pi_version),
                                           ('--apt-package', args.apt_package)) if value]
    if chosen:
        raise LabError(f'--from-image takes Pi and the packages from its base image: leave out {", ".join(chosen)}',
                       'invalid-layer-dockerfile', remedy('invalid-layer-dockerfile'))
    if args.policy == 'reuse' or args.reuse:
        raise LabError('--from-image always builds: leave out --reuse and --policy reuse', 'invalid-arguments')
    if not args.dockerfile:
        raise LabError(f'--from-image needs --dockerfile, a file that starts with FROM {LAYER_BASE}', 'invalid-arguments')
    # A saved default and PI_LAB_IMAGE name an image that is in use: taken for the new name, they would move its tag.
    if args._cli_defaults['keys']['image']['source'] != cli_defaults.COMMAND:
        raise LabError('--from-image needs --image on the command line: a saved default or PI_LAB_IMAGE does not name '
                       'the new image', 'invalid-build-input')
    if (not TAGGABLE_NAME.fullmatch(args.image)
            or tagged_name(args.image) in (tagged_name(DEFAULT_IMAGE), tagged_name(args.from_image))):
        raise LabError(f'--from-image needs --image with a tag name of its own, not {args.image!r}: the built-in name '
                       'and the name of the base image stay with the images that carry them', 'invalid-build-input')
    dockerfile = checked_path(Path(args.dockerfile))
    context = checked_path(Path(args.build_context)) if args.build_context else dockerfile.parent
    if not dockerfile.is_file() or not context.is_dir() or context in (Path('/'), Path.home()):
        raise LabError('Use an existing reviewed Dockerfile and a dedicated environment-only build context, not / or home', 'invalid-build-input')
    content = dockerfile.read_bytes()
    if first_from(content.decode('utf-8', 'replace')) != LAYER_BASE:
        raise LabError(f'{dockerfile}: the first FROM of a --from-image Dockerfile must be `FROM {LAYER_BASE}`',
                       'invalid-layer-dockerfile', remedy('invalid-layer-dockerfile'))
    return dockerfile, context, hashlib.sha256(content).hexdigest()


PI_VERSION_LABEL = 'org.pi-agentic-development.pi-version'


def name_holder(name: str, timeout: int = 30):
    """(image id, Pi release of its label) of what has this name now; None when no image has it.

    (None, None) when Docker cannot say what has it."""
    try:
        found = command(['docker', 'image', 'inspect', name], timeout, required=False)
        if found.returncode:
            return None if 'no such image' in (found.stderr + found.stdout).lower() else (None, None)
        data = json.loads(found.stdout)[0]
        identity, release = data['Id'], ((data.get('Config') or {}).get('Labels') or {}).get(PI_VERSION_LABEL)
    except (LabError, ValueError, LookupError, TypeError, AttributeError):
        return None, None
    return identity, release


def probed_release(args, name: str):
    """The Pi release that a probe of this image reports, or None when it cannot be probed."""
    plain = copy.copy(args)  # nothing of the project: only the release of the image that is there is asked for
    plain.environment = plain._checked_environment = None
    plain.profile = 'core'
    try:
        return probe_image(plain, name).get('capabilities', {}).get('pi')
    except (LabError, OSError, ValueError):
        return None


@contextlib.contextmanager
def giving_name(args, name: str, release: str, held: str | None = None, probed: bool = False):
    """Every way `ensure-image` gives a name to an image goes through here, so that no name moves without a word.

    The body builds or tags. A name that had an image of another Pi release, or of one that cannot be read, is then
    reported: a line on stderr, and `name_note` in the dictionary that this yields; under --format json a failure or an
    interrupt that follows has it in its message (with_move). `held` is the release that a probe of the name has read,
    when it was `probed` already. Else the label of its image says it, and only an image without that label (one that
    an earlier version built, or somebody else) is probed here: one container start."""
    before, said = name_holder(name), {}
    if before and before[0]:
        held = held or before[1] or (None if probed else probed_release(args, name))
    # A label or the probe of a foreign image can hold any text; only a version is repeated.
    old = held if re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?', str(held)) else None
    unsure = f'Docker did not say whether {name} names another image than before' + (f'; it held Pi {old} before.' if old else '.')

    def tell(sentence):
        said['name_note'] = OUTPUT['moved'] = sentence
        note(sentence)

    def look(checked, timeout=30):
        if before is None or said:  # no image had the name, or it is told already
            return
        after = name_holder(name, timeout)
        if after is None or (before[0] is not None and after[0] == before[0]) or (checked and old == release):
            return
        if not checked and None in (before[0], after[0]):
            return tell(unsure)
        # After a failure nothing is known about the new image, not even that this command built it.
        now = f'{name} now names an image of Pi {release}' if checked else f'{name} already names another image'
        then = (f'it held Pi {old} before' if old else 'the Pi release that it held before cannot be read' if before[0]
                else 'Docker did not say whether another image had that name before')
        tell(f'{now}; {then}.')

    try:
        yield said
        look(True)
    except BaseException as exc:  # the name may have moved before a check of the new image failed
        try:
            with contextlib.suppress(Exception):  # the failure that is under way is the one to report
                look(False, 5 if isinstance(exc, KeyboardInterrupt) else 30)
        except KeyboardInterrupt:  # one more interrupt: end now, without a look
            if not said:
                tell(unsure)
            raise
        raise


def discard_candidate(name: str, existed: set) -> None:
    """Remove the temporary name of a layered build. The image goes with it only when this command made it.

    A name that stays, or may stay, is always reported, under --format json too: nothing else names it."""
    failed = f'Could not remove the temporary image name {name}'
    try:
        found = command(['docker', 'image', 'inspect', name], required=False)
        if found.returncode:
            if 'no such image' in (found.stderr + found.stdout).lower():
                return  # the build loaded nothing
            left = f'{failed}: {found.stderr.strip()}'  # Docker did not answer, so the name may be there
        else:
            data = json.loads(found.stdout)[0]
            if data['Id'] in existed and len(data.get('RepoTags') or []) < 2:
                left = f'Kept the temporary name {name}: it is the only name of an image that existed before'
            else:
                removed = command(['docker', 'image', 'rm', name], timeout=120, required=False)
                if not removed.returncode:
                    return
                left = f'{failed}: {removed.stderr.strip()}'
    except LabError as exc:
        left = f'{failed}: {exc}'
    print(left, file=sys.stderr)


def layer_image(args) -> dict:
    """`ensure-image --from-image`: a project's Dockerfile built on top of an admitted image.

    The result is built under a temporary name and gets the requested one only after it passed its checks, so a
    failed or interrupted command leaves an image that already had the requested name as it was."""
    dockerfile, context, dockerfile_sha256 = layer_request(args)
    # Read now: a bad file is the caller's to fix before a long build, and says nothing about the image.
    args._checked_environment = environment_for_run(args)
    host = require_host(args)
    if host_support.engine_too_old_for_layers(host['docker_version']):
        raise LabError(f'Docker Engine {host["docker_version"]!r} is older than {host_support.LAYERED_ENGINE_TEXT}, '
                       'which `ensure-image --from-image` needs', 'docker-too-old', LAYER_ENGINE_REMEDY)
    command(['docker', 'buildx', 'version'])  # before the export, which takes long and much space
    try:
        buildkit_image = buildkit_reference(args)
    except (OSError, ValueError) as exc:
        raise LabError(str(exc), 'invalid-build-input') from exc
    # The base is judged by the baseline alone: the project's own tools are what the new image adds.
    plain = copy.copy(args)
    plain.environment = plain._checked_environment = None
    base = probe_image(plain, args.from_image)
    base_release = admit_image(base)['release']
    require_image_contract(base)
    described = json.loads(inspect_image(base['id']).stdout)[0]
    size = described['Size']
    # A base named by id or digest shows its tags only now.
    if tagged_name(args.image) in {tagged_name(tag) for tag in described.get('RepoTags') or []}:
        raise LabError(f'--image {args.image!r} is a name of the base image, which stays with it: choose another name',
                       'invalid-build-input')
    existed = set(command(['docker', 'image', 'ls', '--all', '--quiet', '--no-trunc']).stdout.split())
    scratch = checked_path(Path.home() / '.cache' / 'pi-agent-test-env')
    scratch.mkdir(parents=True, exist_ok=True)
    candidate = 'pi-agentic-layer-' + uuid.uuid4().hex[:12] + ':candidate'
    guard = resources.CleanupGuard()
    try:
        guard.open()
        build_receipt = layered_build(args, dockerfile, context, command, base['id'], size, scratch, candidate)
        try:
            receipt = probe_image(args, candidate)
            for field, label in (('pi', 'Pi release'), ('node', 'Node.js version')):
                before, after = base['capabilities'].get(field), receipt['capabilities'].get(field)
                if after != before:
                    raise LabError(f'its {label} is {after}, the base has {before}', 'image-incompatible')
            receipt['release_contract'] = admit_image(receipt, base_release)
            require_image_contract(receipt)
        except LabError as exc:
            if isinstance(exc, ContainerStartError) or exc.reason in ENGINE_REASONS or exc.reason == 'command-failed':
                raise  # Docker failed or did not answer: that says nothing about the image
            raise LabError(f'The layered image is refused and not named {args.image}: {exc}',
                           'image-incompatible', LAYER_REMEDY) from exc
        with giving_name(args, args.image, base_release) as said:
            command(['docker', 'image', 'tag', receipt['id'], args.image])
        receipt.update(said)
        guard.protect()
    except BaseException:
        guard.protect()
        raise
    finally:
        with guard, resources.deferred_interrupts():
            discard_candidate(candidate, existed)
    receipt['reference'] = args.image
    receipt['repo_digests'] = image_info(args.image, args.platform)['repo_digests']
    receipt.update(schema=1, document_type='image_receipt', action='layered', host=host,
                   from_image={'reference': args.from_image, 'id': base['id'], 'repo_digests': base['repo_digests']},
                   dockerfile_sha256=dockerfile_sha256, build_network='allowed',
                   qualification_note='Qualification statements apply to the admitted base image named in from_image. '
                                      'This image is checked by the probe and the image contract only.',
                   buildkit=build_receipt.get('buildkit') or {'image': buildkit_image, 'digest': digest_of(buildkit_image)},
                   package_list_sha256=receipt['capabilities'].get('package_list_sha256'),
                   build=build_receipt)
    if args.receipt:
        save(checked_path(Path(args.receipt)), receipt)
    return receipt


def qualified_release() -> str | None:
    """The reviewed Pi release that QUALIFICATION.md names as the qualified one; None when it names none.

    The page is read, not copied here: it is updated after a campaign, and a change in this folder would need another."""
    try:
        page = ' '.join((ROOT / 'QUALIFICATION.md').read_text(encoding='utf-8').replace('`', '').split())
    except (OSError, UnicodeError):
        return None
    named = re.search(r'Qualified support covers Pi (\d+\.\d+\.\d+) only', page)
    return named[1] if named and named[1] in release_contracts.RELEASES else None


def say_unqualified(receipt: dict) -> None:
    """One note, in the receipt and for the terminal, when the image carries a Pi release that is not qualified."""
    release, qualified = receipt['release_contract']['release'], qualified_release()
    if qualified and release != qualified:
        receipt['qualification_note'] = (f'Pi {release} is reviewed, not qualified with this version; the qualified release '
                                         f'is Pi {qualified} (--pi-version {qualified}).')
        note(receipt['qualification_note'])


def ensure_image(args) -> dict:
    if getattr(args, 'from_image', None) is not None:
        return layer_image(args)
    if args.pi_version:
        try: release_contracts.contract(args.pi_version)
        except ValueError as exc: raise LabError(str(exc), 'unsupported-pi-release') from exc
    host = require_host(args)
    attempted = []
    held = None  # the Pi release of the image that has the requested name now
    candidates = list(dict.fromkeys([args.image] + args.reuse))
    if args.policy != 'build':
        for candidate in candidates:
            try:
                receipt = probe_image(args, candidate)
                if candidate == args.image:
                    held = receipt.get('capabilities', {}).get('pi')
                receipt['release_contract'] = admit_image(receipt, args.pi_version or None)
                require_image_contract(receipt)
                # An image that already carries the requested name keeps it, whatever Pi release it holds: `run` takes it
                # under that name. Only an image reused from another name is named after the release it carries.
                alias = args.image if candidate == args.image else cli_defaults.reused_name(
                    sys.modules[__name__], args, receipt['release_contract'])
                if candidate != alias:
                    typed = alias == args.image  # the first candidate: its probe has read it, or has failed to
                    with giving_name(args, alias, receipt['release_contract']['release'], held if typed else None, typed) as said:
                        command(['docker', 'image', 'tag', receipt['id'], alias])
                    receipt.update(said)
                receipt.update(schema=1, document_type='image_receipt', action='reused', alias=alias, host=host,
                               package_list_sha256=receipt['capabilities'].get('package_list_sha256'))
                say_unqualified(receipt)
                if args.receipt:
                    save(checked_path(Path(args.receipt)), receipt)
                return receipt
            except LabError as exc:
                if isinstance(exc, ContainerStartError) or exc.reason in ENGINE_REASONS or exc.reason == 'command-failed':
                    raise  # Docker failed or did not answer, whatever the candidate: a build would fail in the same way
                if exc.reason == 'image-contract-violated':
                    raise  # an image that exists and breaks a clause is refused under every policy, never built over
                attempted.append({'candidate': candidate, 'reason': str(exc)})
    if args.policy == 'reuse':
        raise LabError('No acceptable existing image: ' + json.dumps(attempted), 'image-missing')
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?', args.pi_version):
        raise LabError('A build needs --pi-version with an explicitly verified version (no default/latest/range). Reuse does not require a build pin.', 'invalid-build-input')
    for package in args.apt_package:
        if not re.fullmatch(r'[a-z0-9][a-z0-9+.-]*(?:=[A-Za-z0-9.+:~_-]+)?', package):
            raise LabError(f'Invalid apt package spec: {package}', 'invalid-build-input')
    dockerfile = checked_path(Path(args.dockerfile)) if args.dockerfile else ROOT / 'docker/Dockerfile'
    context = checked_path(Path(args.build_context)) if args.build_context else (dockerfile.parent if args.dockerfile else ROOT / 'docker')
    if not dockerfile.is_file() or not context.is_dir() or context in (Path('/'), Path.home()):
        raise LabError('Use an existing reviewed Dockerfile and a dedicated environment-only build context, not / or home', 'invalid-build-input')
    try:
        base = resolve_base(args, dockerfile)
        buildkit_image = buildkit_reference(args)
    except (OSError, ValueError) as exc:
        raise LabError(str(exc), 'invalid-build-input') from exc
    with giving_name(args, args.image, args.pi_version, held, args.policy != 'build') as said:
        build_receipt = limited_build(args, dockerfile, context, command)
        receipt = probe_image(args, args.image)
        receipt['release_contract'] = admit_image(receipt, args.pi_version)
        require_image_contract(receipt)
    receipt.update(said)
    # The receipt names the base the build really used: the pinned or explicit
    # reference, or, for a project's own Dockerfile, its FROM lines as written.
    receipt.update(schema=1, document_type='image_receipt', action='built', host=host, prior_candidates=attempted,
                   requested_pi_version=args.pi_version,
                   base_image=base['image'], base_source=base['source'], base_references=base['references'],
                   base_digest=digest_of(base['image']),
                   base_argument=base['argument'], base_argument_in_from=base['argument_in_from'],
                   buildkit=build_receipt.get('buildkit') or {'image': buildkit_image, 'digest': digest_of(buildkit_image)},
                   package_list_sha256=receipt['capabilities'].get('package_list_sha256'),
                   build=build_receipt)
    say_unqualified(receipt)
    if args.receipt:
        save(checked_path(Path(args.receipt)), receipt)
    return receipt


# What to do when an input file is not there or cannot be opened: the option that names it, and the way out.
INPUT_FILES = {'invalid-plan': ('--plan', 'plan', '`init-plan` writes a plan for a project and `validate-plan` checks one.'),
               'invalid-endpoint': ('--endpoint', 'endpoint', 'Leave --endpoint out to use the saved environment (`env status` shows it).'),
               'invalid-environment-file': ('--environment', 'environment', 'Leave --environment out to use the default project environment.')}


def input_file_remedy(code: str, exc: OSError) -> str:
    """The remedy of an input file that is missing or cannot be opened, '' for a code that names no such file."""
    if code not in INPUT_FILES:
        return ''
    option, what, way = INPUT_FILES[code]
    if isinstance(exc, PermissionError):
        named = f' ({shell_quote(exc.filename)})' if exc.filename else ''
        return f'Give yourself read access to the {what} file{named} with chmod u+r, or pass another file with {option}. {way}'
    return f'Pass the path of an existing {what} file with {option}. {way}'


def read_input(loader, code, *arguments, **options):
    """Run a loader of an input file; an unreadable, undecodable or malformed file becomes a blocker with `code`.

    A file that is missing or cannot be opened gets the remedy of that cause, not the one for a field that is wrong."""
    try:
        return loader(*arguments, **options)
    except (OSError, ValueError) as exc:
        raise LabError(str(exc), code, input_file_remedy(code, exc) if isinstance(exc, OSError) else '') from exc


def load_endpoint_document(path: Path) -> dict:
    """The endpoint file as written: JSON, before its `${NAME}` templates are expanded."""
    return json.loads(path.expanduser().read_text())


def load_endpoint(path: Path, recorded=False, templates=None, *, for_host_probe=False) -> dict:
    """The validated endpoint of a file. The names of its `${NAME}` templates are added to the list `templates`."""
    document = load_endpoint_document(path)
    endpoint = normalize_endpoint(document, recorded)
    if for_host_probe and 'host_base_url' not in document:
        # A host probe needs to distinguish an omitted route from an explicit copy of base_url.
        del endpoint['host_base_url']
    if templates is not None:
        templates += input_rules.templates(document)
    return endpoint


def normalize_endpoint(value: dict, recorded=False) -> dict:
    """The validated endpoint. `recorded` admits the key name of a record that an earlier version wrote or that
    the runner named itself, for reading only: `endpoint_secret` applies the rule before a key is resolved."""
    c = copy.deepcopy(value)
    required = {'base_url', 'model', 'context_window', 'max_tokens', 'api_key_env'}
    allowed = required | {'input', 'compat', 'reasoning','host_base_url','sampling','server_provenance','transient_retries'}
    if not isinstance(c, dict) or not required.issubset(c) or set(c) - allowed:
        raise LabError('Endpoint needs base_url, model, context_window, max_tokens, api_key_env; optional input, compat, reasoning, host_base_url, sampling, server_provenance, transient_retries. No literal keys or unknown fields.', 'invalid-endpoint')
    for route in ('base_url','host_base_url'):
        value=c.get(route,c['base_url'])
        if not isinstance(value,str):raise LabError(f'{route} must be a URL string', 'invalid-endpoint')
        c[route]=input_rules.expand(value).rstrip('/')
        u=urlsplit(c[route])
        if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise LabError(f'Invalid {route}: use trusted http(s), without URL credentials/query/fragment', 'invalid-endpoint')
        try:u.port
        except ValueError:raise LabError(f'Invalid {route} port', 'invalid-endpoint') from None
        if not u.path.rstrip('/').endswith('/v1'):raise LabError(f'{route} requires a Chat Completions URL ending in /v1', 'invalid-endpoint')
    c['model'] = input_rules.expand(c['model'])
    if not isinstance(c['api_key_env'], str) or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', c['api_key_env']):
        raise LabError('api_key_env must name an environment variable, not contain a secret', 'invalid-endpoint')
    if not recorded:
        input_rules.require_key_name(c['api_key_env'])
    if not c['model'].strip() or c['model'].startswith('REPLACE_'):
        raise LabError('Exact model ID is required; replace the example placeholder', 'invalid-endpoint')
    if not all(type(c[k]) is int for k in ('context_window', 'max_tokens')) or not (0 < c['max_tokens'] < c['context_window']):
        raise LabError('Require 0 < max_tokens < context_window, both integers', 'invalid-endpoint')
    if c.get('input', ['text']) not in (['text'], ['text', 'image']):
        raise LabError('input must be [text] or [text, image]', 'invalid-endpoint')
    if 'reasoning' in c:
        r = c['reasoning']
        if isinstance(r, bool):
            pass
        elif isinstance(r, dict):
            allowed_r = {'enabled', 'level', 'budget_tokens'}
            if set(r) - allowed_r:
                raise LabError("reasoning dict only accepts 'enabled', 'level', 'budget_tokens'", 'invalid-endpoint')
            if 'enabled' in r and type(r['enabled']) is not bool:
                raise LabError('reasoning.enabled must be a boolean', 'invalid-endpoint')
            if 'level' in r and r['level'] not in ('off', 'minimal', 'low', 'medium', 'high'):
                raise LabError("reasoning.level must be one of 'off', 'minimal', 'low', 'medium', 'high'", 'invalid-endpoint')
            if 'budget_tokens' in r:
                if type(r['budget_tokens']) is not int or r['budget_tokens'] <= 0 or r['budget_tokens'] >= c['context_window']:
                    raise LabError('reasoning.budget_tokens must be an integer between 1 and context_window', 'invalid-endpoint')
        else:
            raise LabError("reasoning must be a boolean or a dict with 'enabled', 'level', 'budget_tokens'", 'invalid-endpoint')
    try:pi_contract.sampling_settings(c);pi_contract.transient_retry_settings(c)
    except ValueError as exc:raise LabError(str(exc), 'invalid-endpoint') from exc
    declared=c.get('server_provenance',{})
    if not isinstance(declared,dict) or set(declared)-{'engine','version','weights','quantization','configuration_digest'} or any(not isinstance(x,str) or not x.strip() or len(x)>512 for x in declared.values()):
        raise LabError('server_provenance accepts bounded user-declared engine/version/weights/quantization/configuration_digest strings only', 'invalid-endpoint')
    compat = c.get('compat', {})
    bool_fields = {'supportsStore', 'supportsDeveloperRole', 'supportsReasoningEffort', 'supportsUsageInStreaming'}
    if not isinstance(compat, dict) or set(compat) - (bool_fields | {'maxTokensField'}):
        raise LabError('Unknown endpoint compat field; extend the adapter with tests instead of passing arbitrary request fields', 'invalid-endpoint')
    if any(type(compat[k]) is not bool for k in bool_fields & compat.keys()):
        raise LabError('compat capability fields must be booleans', 'invalid-endpoint')
    if compat.get('maxTokensField', 'max_tokens') not in ('max_tokens', 'max_completion_tokens'):
        raise LabError('Unsupported maxTokensField', 'invalid-endpoint')
    return c


def validate_environment(value: dict) -> dict:
    """A trusted, offline, key-free image capability contract. Not project setup."""
    if not isinstance(value, dict) or set(value) - {'schema', 'required_commands', 'probes'} or value.get('schema', 1) != 1:
        raise LabError('Environment schema 1 accepts required_commands and probes only', 'invalid-environment-file')
    names = value.get('required_commands', [])
    if not isinstance(names, list) or len(names) > 40 or not all(isinstance(x, str) and re.fullmatch(r'[A-Za-z0-9_.+-]+', x) for x in names):
        raise LabError('required_commands must be a list of executable names, not paths/shell expressions', 'invalid-environment-file')
    probes = value.get('probes', [])
    if not isinstance(probes, list) or len(probes) > 12:
        raise LabError('At most 12 environment probes are allowed', 'invalid-environment-file')
    output = {'schema': 1, 'required_commands': list(dict.fromkeys(names)), 'probes': []}
    seen = set()
    for probe in probes:
        if not isinstance(probe, dict) or set(probe) - {'name', 'argv', 'stdout_regex', 'timeout_seconds'}:
            raise LabError('Unknown environment probe field', 'invalid-environment-file')
        t = dict(probe)
        name = t.get('name', '')
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,50}', name) or name in seen:
            raise LabError('Environment probes need unique lowercase names', 'invalid-environment-file')
        seen.add(name)
        argv = t.get('argv')
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x and '\x00' not in x for x in argv):
            raise LabError('Environment probe argv must be a nonempty string array', 'invalid-environment-file')
        t.setdefault('timeout_seconds', 30)
        if type(t['timeout_seconds']) is not int or not 0 < t['timeout_seconds'] <= 120:
            raise LabError('Environment probe timeout must be 1..120 seconds', 'invalid-environment-file')
        if 'stdout_regex' in t:
            if not isinstance(t['stdout_regex'], str) or len(t['stdout_regex']) > 1000:
                raise LabError('stdout_regex must be a short regular expression', 'invalid-environment-file')
            try:
                re.compile(t['stdout_regex'])
            except re.error as exc:
                raise LabError(f'Invalid stdout_regex: {exc}', 'invalid-environment-file') from exc
        output['probes'].append(t)
    return output


def load_environment(path: Path) -> dict:
    return validate_environment(json.loads(path.expanduser().read_text()))


def working_directory(value: str) -> str:
    if value == '.':
        return '.'
    return safe_relative(value)


def load_agent_profile(path):
    """The profile file the caller chose. A file that is missing, unreadable, not JSON or not a valid
    profile is the caller's input (`invalid-agent-profile`)."""
    try:
        return agent_profiles.load(path)
    except OSError as exc:
        raise LabError(f'Agent profile {path} cannot be read: {exc.strerror or type(exc).__name__}',
                       'invalid-agent-profile') from None
    except ValueError as exc:
        raise LabError(f'Agent profile {path} is not valid: {exc}', 'invalid-agent-profile') from None


def check_project_contract(workspace: Path, plan: dict, *, metadata_reader=None) -> None:
    # The operation SDK supplies a fixed scoped observer. Legacy CLI callers
    # retain their existing path checks; payload data cannot select an observer.
    if metadata_reader is not None:
        for name in list(dict.fromkeys(plan.get('required_paths', []) + plan['protected_paths'])):
            path = workspace / safe_relative(name)
            if not metadata_reader(path, 'exists'):
                raise LabError('Required/protected project metadata unavailable', 'project-missing')
        for stage in plan['agents'] + plan['setup'] + plan['checks']:
            relative = working_directory(stage.get('cwd', '.'))
            if not metadata_reader(workspace / relative, 'directory'):
                raise LabError('Stage directory metadata unavailable', 'project-missing')
        return
    for name in list(dict.fromkeys(plan.get('required_paths', []) + plan['protected_paths'])):
        path = workspace / name
        if not path.exists():
            raise LabError(f'Required/protected project path is missing: {name}; adapt the plan before execution', 'project-missing')
        if not path.resolve().is_relative_to(workspace.resolve()):
            raise LabError(f'Project path escapes the workspace: {name}', 'invalid-plan')
    # Stage cwd must exist before setup; creating an output directory is part of a command.
    for stage in plan['agents'] + plan['setup'] + plan['checks']:
        path = (workspace / stage.get('cwd', '.')).resolve()
        if not path.is_relative_to(workspace.resolve()) or not path.is_dir():
            raise LabError(f'Missing or escaping stage cwd: {stage.get("cwd", ".")}', 'project-missing')


def safe_relative(value: str) -> str:
    if not isinstance(value, str):
        raise LabError('Expected a project-relative string path', 'invalid-plan')
    p = Path(value)
    if not value or not p.parts or p.is_absolute() or '..' in p.parts or '\x00' in value or '\\' in value or p.parts[0] == '.pi-lab':
        raise LabError(f'Expected a project-relative path outside .pi-lab: {value!r}', 'invalid-plan')
    return p.as_posix()


def load_plan(filename, *, max_chars=1024 * 1024):
    """Read a regular UTF-8 plan without following a final symlink."""
    path = checked_path(Path(filename), follow_final=False)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LabError('Plan path is a symlink; pass the regular plan file', 'invalid-plan') from None
        raise
    with os.fdopen(fd, encoding='utf-8') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise LabError('Plan must be a regular file', 'invalid-plan')
        body = source.read() if max_chars is None else source.read(max_chars + 1)
    if max_chars is not None and len(body) > max_chars:
        raise LabError('Plan exceeds the size limit', 'invalid-plan')
    value = json.loads(body)
    if not isinstance(value, dict):
        raise LabError('Plan must be a JSON object', 'invalid-plan')
    if value.get('document_type') in ('application_plan_source', 'application_execution_plan'):
        import application_contracts
        value = application_contracts.loads(body)
    return path, value


def validate_plan(value: dict, base: Path, agent_profile=None,external_bindings=False, *, dependency_reader=None) -> dict:
    agent_profile=agent_profile or agent_profiles.builtin()
    if not isinstance(value, dict):
        raise LabError('Plan must be a JSON object', 'invalid-plan')
    if type(value.get('schema')) is int and value['schema']==2:
        import indexed_contract
        if 'inference_bindings' not in value:raise indexed_contract.IndexedError('selection-conflict')
        plain={k:copy.deepcopy(v) for k,v in value.items() if k!='inference_bindings'};plain['schema']=1
        normalized=validate_plan(plain,base,agent_profile,dependency_reader=dependency_reader)
        names=[t['name'] for t in normalized['agents']];mapping=value['inference_bindings']
        if mapping=='external':
            if not external_bindings:raise indexed_contract.IndexedError('selection-conflict')
        else:mapping=indexed_contract.stage_map(mapping,names)
        return {**normalized,'schema':2,'inference_bindings':mapping}
    if value.get('schema') != 1:
        raise LabError('Plan schema must be 1', 'invalid-plan')
    if set(value) - {'schema', 'name', 'agents', 'setup', 'checks', 'protected_paths', 'required_paths'}:
        raise LabError('Unknown plan field', 'invalid-plan')
    for field in ('agents', 'checks', 'setup', 'protected_paths', 'required_paths'):
        if not isinstance(value.get(field, []), list):
            raise LabError(f'Plan {field} must be an array', 'invalid-plan')
    if not value.get('agents') or not value.get('checks'):
        raise LabError('A plan needs real agent stages AND independent checks; prose alone cannot pass', 'invalid-plan')
    if len(value['agents']) > 8 or len(value['checks']) > 20 or len(value.get('setup', [])) > 20:
        raise LabError('Plan exceeds bounded agent/check count', 'invalid-plan')
    if 'name' in value and not isinstance(value['name'], str):
        raise LabError('Plan name must be a string', 'invalid-plan')
    result = {'schema': 1, 'name': value.get('name', 'agent-tests'), 'agents': [],
              'setup': [], 'checks': [], 'protected_paths': [], 'required_paths': []}
    for name in value.get('required_paths', []):
        result['required_paths'].append(safe_relative(name))
    for protected in value.get('protected_paths', []):
        result['protected_paths'].append(safe_relative(protected))
    names = set()
    for i, task in enumerate(value['agents']):
        if not isinstance(task, dict):
            raise LabError('Each agent stage must be an object', 'invalid-plan')
        if set(task) - {'name', 'prompt', 'prompt_file', 'tools', 'require_tools', 'access',
                        'timeout_seconds', 'max_turns', 'max_total_tokens', 'cwd', 'application_secrets',
                        'max_tool_calls', 'reporting_reserve_calls', 'reporting_reserve_seconds'}:
            raise LabError(f'Unknown field in agent {i}', 'invalid-plan')
        t = dict(task)
        if 'application_secrets' in t:
            try:
                t['application_secrets'] = application_credentials.validate(t['application_secrets'])
            except application_credentials.CredentialError as exc:
                raise LabError(str(exc), exc.reason) from None
        if ('prompt' in t) == ('prompt_file' in t):
            raise LabError('Each agent needs exactly one of prompt or prompt_file', 'invalid-plan')
        if 'prompt_file' in t:
            selected = t.pop('prompt_file')
            if dependency_reader is None:
                t['prompt'] = input_rules.read_prompt(base, selected, t.get('name', '?'))
            else:
                source = base / safe_relative(selected)
                body = dependency_reader(source, 128 * 1024)
                if type(body) is not bytes or len(body) > 128 * 1024:
                    raise LabError('Prompt dependency exceeds its bound', 'invalid-plan')
                try: t['prompt'] = body.decode('utf-8')
                except UnicodeError: raise LabError('Prompt dependency is not UTF-8', 'invalid-plan') from None
        if not isinstance(t['prompt'], str) or not t['prompt'].strip() or len(t['prompt'].encode()) > 128 * 1024:
            raise LabError('Agent prompt must be nonempty and at most 128 KiB', 'invalid-plan')
        t.setdefault('name', f'agent-{i+1}')
        if not isinstance(t['name'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,50}', t['name']) or t['name'] in names:
            raise LabError('Agent names must be unique lowercase slugs', 'invalid-plan')
        names.add(t['name'])
        t['cwd'] = working_directory(t.get('cwd', '.'))
        t.setdefault('tools', ['read', 'bash', 'edit', 'write', 'grep', 'find', 'ls'])
        t.setdefault('require_tools', ['read'])
        native_fields = {'max_tool_calls', 'reporting_reserve_calls', 'reporting_reserve_seconds'}
        budgeted = bool(native_fields & set(t))
        if budgeted:
            import native_budget_controls
            try:
                native_budget_controls.native_limits({key: t[key] for key in native_fields if key in t},
                                                      timeout_seconds=t.get('timeout_seconds', 900))
            except ValueError as exc:
                raise LabError('Invalid native tool budget: ' + str(exc), 'invalid-plan') from None
            if isinstance(t['tools'], list):
                t['tools'] = [*t['tools']]
                if 'budget_status' not in t['tools']: t['tools'].append('budget_status')
        if not isinstance(t['tools'], list) or not isinstance(t['require_tools'], list) or not all(isinstance(tool, str) for tool in t['tools'] + t['require_tools']):
            raise LabError('Tool allowlists must be string arrays', 'invalid-plan')
        allowed_tools = TOOLS | set(agent_profile['tools']) | ({'budget_status'} if budgeted else set())
        if not t['tools'] or set(t['tools']) - allowed_tools or set(t['require_tools']) - set(t['tools']):
            raise LabError('Invalid tools/require_tools', 'invalid-plan')
        if budgeted and len(set(t['tools'])) != len(t['tools']):
            raise LabError('Budgeted tool names must be unique', 'invalid-plan')
        t.setdefault('access', 'rw')
        if t['access'] not in ('ro', 'rw'):
            raise LabError('access must be ro or rw', 'invalid-plan')
        for name, default, maximum in [('timeout_seconds', 900, 3600), ('max_turns', 24, 100),
                                      ('max_total_tokens', 500000, 10000000)]:
            t.setdefault(name, default)
            if type(t[name]) is not int or not 0 < t[name] <= maximum:
                raise LabError(f'Invalid {name}', 'invalid-plan')
        result['agents'].append(t)
    for section in ('setup', 'checks'):
        for i, task in enumerate(value.get(section, [])):
            if not isinstance(task, dict):
                raise LabError('Each setup/check stage must be an object', 'invalid-plan')
            if set(task) - {'name', 'argv', 'timeout_seconds', 'network', 'cwd', 'scorer'}:
                raise LabError(f'Unknown {section} field', 'invalid-plan')
            t = dict(task)
            argv = t.get('argv')
            if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x and '\x00' not in x for x in argv):
                raise LabError('Check argv must be a nonempty string array; not a shell string', 'invalid-plan')
            t.setdefault('name', f'{section}-{i+1}')
            if not isinstance(t['name'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,50}', t['name']):
                raise LabError('Check names must be lowercase slugs', 'invalid-plan')
            t['cwd'] = working_directory(t.get('cwd', '.'))
            t.setdefault('timeout_seconds', 300)
            t.setdefault('network', 'none')
            if t['network'] not in ('none', 'inherit') or type(t['timeout_seconds']) is not int or not 0 < t['timeout_seconds'] <= 3600:
                raise LabError('Invalid check timeout/network', 'invalid-plan')
            if 'scorer' in t:
                if section!='checks':raise LabError('Scorers are independent checks only', 'invalid-plan')
                t['scorer']=scoring.validate(t['scorer'],base)
            result[section].append(t)
    return result


def budget_overrides(args, plan=None) -> dict:
    """Run-wide agent budgets from the command line, inside the plan's own bounds.

    Without a plan this only checks the request, so a bad value or a compiled plan is
    refused before any container starts. With the validated plan it also replaces the
    value of every agent stage. The result is what the run record lists.
    """
    options = {'max_turns': 'max_turns', 'max_total_tokens': 'max_total_tokens', 'agent_timeout_seconds': 'timeout_seconds'}
    values = {key: getattr(args, option) for option, key in options.items() if getattr(args, option, None) is not None}
    if values and getattr(args, 'compiled_plan', None):
        raise LabError('--max-turns, --max-total-tokens and --agent-timeout-seconds cannot be combined with '
                       '--compiled-plan: a compiled plan fixes its limits', 'budget-override-invalid')
    for key, value in values.items():
        if type(value) is not int or not 0 < value <= controls.LIMIT_MAX[key]:
            raise LabError(f'Invalid {key} override: use an integer from 1 to {controls.LIMIT_MAX[key]}',
                           'budget-override-invalid')
    for task in (plan['agents'] if plan and values else []):
        task.update(values)
        native = {key: task[key] for key in controls.NATIVE_LIMIT_MAX if key in task}
        if native:
            import native_budget_controls
            try:
                native_budget_controls.native_limits(native, timeout_seconds=task['timeout_seconds'])
            except ValueError as exc:
                raise LabError('Budget override conflicts with the native tool budget: ' + str(exc),
                               'budget-override-invalid') from None
    return values


def skip_class(name: str, additional: list[str]) -> str | None:
    """The reason a snapshot leaves out a path with this name, or None.

    Built-in names and secret patterns are compared without regard to case. A user
    pattern keeps its own case, as `--exclude` always did."""
    folded = name.casefold()
    if folded in _BUILT_IN_EXCLUDES:
        return 'version-control directory' if folded in VERSION_CONTROL else 'excluded name'
    if any(fnmatch.fnmatch(name, pattern) for pattern in additional):
        return '--exclude pattern'
    if any(fnmatch.fnmatchcase(folded, pattern) for pattern in _SECRET_FOLDED):
        return 'secret pattern'
    return None


def is_excluded(name: str, additional: list[str]) -> bool:
    return skip_class(name, additional) is not None


def never_included(name: str) -> bool:
    folded = name.casefold()
    return any(fnmatch.fnmatchcase(folded, pattern) for pattern in NEVER_INCLUDED)


def include_matches(pattern: str, name: str, relative: str) -> bool:
    """Whether an `--include` pattern names this path: by file name, or by project-relative path
    when it holds a slash. Case does not matter."""
    return fnmatch.fnmatchcase((relative if '/' in pattern else name).casefold(), pattern.casefold())


def snapshot_line(report: dict) -> str:
    """The one stderr line after a project copy: counts only, never a project path."""
    classes = report['classes']
    parts = [f'{classes[single]} {single if classes[single] == 1 else plural}'
             for single, plural in SKIP_CLASSES if classes.get(single)]
    skipped = sum(classes.values())
    line = f'Snapshot: skipped {skipped} path{"" if skipped == 1 else "s"}'
    if parts:
        line += ' (' + ', '.join(parts) + ')'
    if report['links_copied']:
        line += f'; copied {report["links_copied"]} relative link{"" if report["links_copied"] == 1 else "s"}'
    if report['included']:
        line += f'; --include restored {len(report["included"])}'
    if report['refused']:
        line += f'; --include never restores {len(report["refused"])} ({", ".join(NEVER_INCLUDED)})'
    return line + '; see copy.skipped in summary.json'


def copy_record(report: dict, patterns: list[str]) -> dict:
    """What a project copy adds to its record: the links, the includes and the skip classes."""
    unmatched = [patterns[i] for i in range(len(patterns)) if i not in report['matched']]
    return {'links_copied': report['links_copied'],
            'skipped_by_class': {single: report['classes'][single] for single, _ in SKIP_CLASSES if report['classes'].get(single)},
            'includes': list(patterns), 'included': report['included'][:1000], 'included_total': len(report['included']),
            'include_refused': report['refused'][:1000], 'include_refused_total': len(report['refused']),
            'include_unmatched': unmatched}


def report_copy(copied: dict, report: dict, includes: list[str], summary: dict | None = None) -> dict:
    """Tell the user what a project copy left out, and record it when a run record is given.

    One stderr line with the counts, unless there is nothing to count, then one line for each
    `--include` pattern that matched no skipped path. Every caller that copies a project
    for a user goes through here, so none loses the report."""
    if summary is not None:
        summary['copy'] = copied
        copied.update(copy_record(report, includes))
    if any(report['classes'].values()) or report['links_copied'] or report['included'] or report['refused']:
        note(snapshot_line(report))
    for index, pattern in enumerate(includes):
        if index not in report['matched']:
            note(f"--include '{printable(pattern)}': no skipped path matches it; "
                 'only paths a secret pattern skipped can come back')
    return copied


def check_in_place_tree(project: Path) -> None:
    """Inspect every mounted entry, independently of snapshot/hash exclusions.

    Directory descriptors and no-follow metadata/open calls avoid traversing
    links. This admission check still assumes cooperating host writers honor
    the existing lease; it cannot prevent later hostile host mutations.
    """
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def inspection_error(path, exc):
        return LabError(f'--in-place cannot inspect {path}: {exc.strerror or str(exc)}',
                        'in-place-inspection-error',
                        'Restore inspection access or use an isolated snapshot; no writable project stage started.')

    def inspect(parent_fd, name, relative):
        path = project / relative
        try:
            info = os.lstat(name, dir_fd=parent_fd)
        except OSError as exc:
            raise inspection_error(path, exc) from exc
        if stat.S_ISLNK(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
            raise LabError(f'--in-place refuses symlinks/hardlinks; use a snapshot: {path}',
                           'in-place-linked-entry')
        if relative == Path('.') and not stat.S_ISDIR(info.st_mode):
            raise LabError(f'--in-place needs a project directory: {path}', 'invalid-project')
        if not stat.S_ISDIR(info.st_mode):
            return
        # Normal directory link counts are not shared regular-file hazards.
        try:
            fd = os.open(name, directory_flags, dir_fd=parent_fd)
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        inspect(fd, entry.name, relative / entry.name)
            finally:
                os.close(fd)
        except OSError as exc:
            raise inspection_error(path, exc) from exc

    inspect(None, project, Path('.'))


def _link_destination(tree: Path, parents: list[str], target: str, listings: dict) -> bool:
    """Whether a link written at `parents` with this text would resolve to a regular file of the copy.

    The test runs on the copy, never on the source, so it cannot be raced by a change to the
    project. Every step must be a real name of the copy with exactly this spelling: a link on the
    way (through another link, or through a directory link), a directory as the final step, a name
    that is missing or differs in case, a step above the project, an absolute path and an empty
    step all refuse. Links to links, loops and dangling links fail the same way."""
    if not target or '\0' in target or os.path.isabs(target):
        return False
    here = list(parents)
    steps = target.split('/')
    if steps[-1] in ('', '.', '..'):
        return False  # Ends at a directory, or asks for one.
    for index, step in enumerate(steps):
        if step == '.':
            continue
        if step == '':
            return False
        if step == '..':
            if not here:
                return False
            here.pop()
            continue
        folder = tree.joinpath(*here)
        try:
            if folder not in listings:
                listings[folder] = frozenset(os.listdir(folder))
            if step not in listings[folder]:
                return False
            info = os.lstat(folder / step)
        except OSError:
            return False
        last = index == len(steps) - 1
        if not (stat.S_ISREG(info.st_mode) if last else stat.S_ISDIR(info.st_mode)):
            return False
        here.append(step)
    return bool(here)


COPY_CHUNK = 1024 * 1024


def snapshot(src: Path, dst: Path, additional: list[str], limit_mb: int, score_copy=False,
             include: list[str] | None = None, links: bool = True, report: dict | None = None) -> dict:
    """Copy the project into `dst` without secrets, version control or links that leave the tree.

    A relative link is copied as a link when, in the copy, it resolves to a regular file of the copy
    (see `_link_destination`); any other link is skipped and counted. `include` patterns take back
    paths that a secret pattern matched, except `NEVER_INCLUDED`; a pattern never reaches a
    version-control directory, a built-in name, a `--exclude` match or anything outside `src`.
    `links=False` copies no link. `report`, when given, receives the counts by class, the links
    copied and the includes used."""
    total = 0
    skipped = []
    report = report if report is not None else {}
    report.update(classes=collections.Counter(), links_copied=0, included=[], refused=[], matched=set())
    classes = report['classes']
    patterns = [os.path.normpath(value) if value else '' for value in (include or [])]
    pending = []  # (link text, path relative to the project): links wait until their targets are copied
    listings: dict = {}
    limit = limit_mb * 1024 * 1024

    def skip(rel, kind, mark=''):
        skipped.append(rel + mark)
        classes[kind] += 1

    def add(size, rel):
        nonlocal total
        total += size
        if total > limit:
            raise LabError(f'Project copy exceeds {limit_mb} MiB; add --exclude or stage a smaller checkout', 'project-too-large')

    def unchanged(before, after):
        return all(getattr(before, key) == getattr(after, key)
                   for key in ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns'))

    def unreadable(rel):
        return LabError(f'Project path cannot be read: {printable(rel)}; fix its permissions',
                        'project-unreadable')

    def changed(rel):
        skip(rel, 'changed during copy', ' [changed during copy]')

    def failed(rel, exc):
        """An entry that could not be read: one that vanished or changed kind meanwhile is a change;
        any other error is the project's, and only a score copy goes on without the entry."""
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)) or exc.errno == errno.ELOOP:
            changed(rel)
        elif score_copy:
            # A directory the agent made unreadable cannot stop its checks from running.
            skip(rel, 'unreadable path', ' [unreadable]')
        else:
            raise unreadable(rel) from exc

    def same(info, after):
        return (after.st_dev, after.st_ino, stat.S_IFMT(after.st_mode)) == (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode))

    def copy_file(parent, name, info, destination):
        """Copy the file that `info` describes, opened without following a link below `parent`. It must
        be that inode, and must be unchanged and still at its name once it is copied."""
        source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        try:
            if not same(info, os.fstat(source)):
                return False
            output = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                remaining = info.st_size  # Never more than was counted against the size limit.
                while remaining:
                    chunk = os.read(source, min(remaining, COPY_CHUNK))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(output, view):]
                os.fchmod(output, stat.S_IMODE(info.st_mode))
            finally:
                os.close(output)
            os.utime(destination, ns=(info.st_atime_ns, info.st_mtime_ns))  # A new inode, not a hard link.
            return unchanged(info, os.fstat(source)) and unchanged(info, os.lstat(name, dir_fd=parent))
        finally:
            os.close(source)

    # Each directory is opened without following a link, through the descriptor of the directory that
    # listed it, and its entries are inspected and opened through its own descriptor. Nothing is opened
    # by a path, so a directory swapped for a link meanwhile cannot lead the copy outside the project.
    def walk(fd: int, where: str, children: list[str], target: Path, restored=False):
        for name in children:
            rel = name if where == '.' else f'{where}/{name}'
            try:
                info = os.lstat(name, dir_fd=fd)
            except OSError as exc:
                # Only an entry that vanished is a change; a permission error is the project's.
                failed(rel, exc)
                continue
            kind = skip_class(name, additional)
            if score_copy and name in {'node_modules', '.venv', 'venv', '__pycache__'}:
                kind = None
            took_back = False
            if restored and not kind and never_included(name):
                # Below a directory that --include restored, the names that are never restored stay out.
                report['refused'].append(rel)
                skip(rel, 'secret pattern')
                continue
            if kind == 'secret pattern' and patterns:
                hits = [i for i, pattern in enumerate(patterns) if pattern not in ('', '.') and include_matches(pattern, name, rel)]
                report['matched'].update(hits)
                if hits and never_included(name):
                    report['refused'].append(rel)
                elif hits:
                    kind = None
                    took_back = True
            if kind:
                skip(rel, kind)
                continue
            if stat.S_ISLNK(info.st_mode):
                if score_copy:
                    try:
                        (target / name).symlink_to(os.readlink(name, dir_fd=fd))
                    except OSError:
                        changed(rel)
                    continue
                # Absolute host links, traversal and platform caches are not portable: only a relative
                # link that lands on a regular file of the copy is made, after all files are copied.
                if not links:
                    skip(rel, 'symbolic link', ' [symlink]')
                    continue
                try:
                    pending.append((os.readlink(name, dir_fd=fd), rel, took_back))
                except OSError:
                    changed(rel)
            elif stat.S_ISDIR(info.st_mode):
                try:
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                except OSError as exc:
                    failed(rel, exc)
                    continue
                try:
                    try:
                        names = sorted(os.listdir(child))
                        # The listing must be of the directory that was inspected, still at its name.
                        settled = same(info, os.fstat(child)) and same(info, os.lstat(name, dir_fd=fd))
                    except OSError as exc:
                        failed(rel, exc)
                        continue
                    if not settled:
                        changed(rel)
                        continue
                    if took_back:
                        report['included'].append(rel)
                    (target / name).mkdir()
                    walk(child, rel, names, target / name, restored or took_back)
                    try:
                        settled = same(info, os.lstat(name, dir_fd=fd))
                    except OSError:
                        settled = False
                    if not settled:
                        # Moved away while its entries were copied: what came across was in the project,
                        # but no longer is. Take it back.
                        shutil.rmtree(target / name)
                        pending[:] = [row for row in pending if not row[1].startswith(rel + '/')]
                        changed(rel)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                if took_back:
                    report['included'].append(rel)
                add(info.st_size, rel)
                try:
                    settled = copy_file(fd, name, info, target / name)
                except OSError as exc:
                    (target / name).unlink(missing_ok=True)
                    failed(rel, exc)
                    continue
                if not settled:
                    # The file was replaced or rewritten while it was copied; what came across may be
                    # another file. Take it back.
                    (target / name).unlink(missing_ok=True)
                    changed(rel)
            else:
                skip(rel, 'special file', ' [special file]')

    dst.mkdir()
    try:
        root = os.open(src, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        failed('.', exc)
    else:
        try:
            try:
                names = sorted(os.listdir(root))
            except OSError as exc:
                failed('.', exc)
            else:
                walk(root, '.', names, dst)
        finally:
            os.close(root)
    for text, rel, took_back in pending:
        parents = rel.split('/')[:-1]
        if not _link_destination(dst, parents, text, listings):
            skip(rel, 'symbolic link', ' [symlink]')
            continue
        add(len(os.fsencode(text)), rel)
        try:
            os.symlink(text, dst.joinpath(*rel.split('/')))
        except OSError:
            skip(rel, 'symbolic link', ' [symlink]')
            continue
        report['links_copied'] += 1
        if took_back:
            report['included'].append(rel)
    return {'copied_bytes': total, 'skipped': skipped}


OMITTED_LIMIT = 500
_KINDS = ((stat.S_ISLNK, 'symlink'), (stat.S_ISREG, 'file'), (stat.S_ISDIR, 'directory'), (stat.S_ISFIFO, 'fifo'),
          (stat.S_ISSOCK, 'socket'), (stat.S_ISBLK, 'block-device'), (stat.S_ISCHR, 'char-device'))


def mode_kind(mode: int) -> str:
    return next((name for test, name in _KINDS if test(mode)), 'unknown')


def entry_kind(path: Path) -> str:
    try:
        return mode_kind(path.lstat().st_mode)
    except OSError:
        return 'unknown'


def tree_hashes(root: Path, include_ignored: bool = False, omitted: list | None = None, *,
                include_entry_kinds: bool = False) -> dict[str, str]:
    """Hash regular files and record links, by path relative to `root`.

    The returned values never depend on `omitted`. When a list is given, the paths that the
    hashes leave out are appended to it as {'path', 'rule', 'kind'} and an unreadable path no
    longer raises: the topmost excluded name (its contents are not walked), a path that is
    neither a regular file, a directory nor a link, and a path that could not be read.
    The protected-input inventory also records directories and special entries by metadata."""
    result = {}
    if not root.exists():
        return result
    def note(rel, rule, kind):
        if omitted is not None:
            omitted.append({'path': rel, 'rule': rule, 'kind': kind})
    def entry(p, rel, listed=False):
        info = None
        if omitted is not None or include_entry_kinds:
            try:
                info = p.lstat()
            except PermissionError as exc:  # the directory can be listed but not entered
                if not listed:  # the walk reports a directory by itself
                    note(rel, 'unreadable:' + type(exc).__name__, 'unknown')
                return
            except OSError:
                pass
        if p.is_symlink():
            result[rel] = 'symlink:' + os.readlink(p)
        elif p.is_file():
            try:
                with p.open('rb') as f:
                    h = hashlib.file_digest(f, 'sha256') if hasattr(hashlib, 'file_digest') else None
                    if h is None:
                        h = hashlib.sha256()
                        for b in iter(lambda: f.read(1024 * 1024), b''):
                            h.update(b)
                result[rel] = f'{stat.S_IMODE(p.stat().st_mode):04o}:' + h.hexdigest()
            except OSError as exc:
                if omitted is None:
                    raise
                note(rel, 'unreadable:' + type(exc).__name__, 'file')
        elif include_entry_kinds and info is not None:
            kind = mode_kind(info.st_mode)
            # Special entries are described by lstat alone. Inode and change time
            # distinguish a replacement by another entry of the same kind.
            result[rel] = ('directory' if kind == 'directory' else
                           f'special:{kind}:{info.st_dev}:{info.st_ino}:{info.st_rdev}:{info.st_ctime_ns}')
        elif omitted is not None and not p.is_dir():
            kind = entry_kind(p)
            if kind != 'unknown':
                note(rel, 'special-file', kind)
    def unlistable(exc):
        try:
            note(Path(exc.filename).relative_to(root).as_posix(), 'unreadable:' + type(exc).__name__, 'directory')
        except (TypeError, ValueError):
            pass
    if include_entry_kinds:
        entry(root, '.')
        if result.get('.') != 'directory':
            return result
    elif root.is_file() or root.is_symlink():
        entry(root, '.')
        return result
    for base, dirs, files in os.walk(root, followlinks=False, onerror=unlistable if omitted is not None else None):
        if not include_ignored:
            for name in sorted(n for n in (*dirs, *files) if n in EXCLUDES):
                p = Path(base) / name
                note(p.relative_to(root).as_posix(), 'excluded-name:' + name, entry_kind(p))
        dirs[:] = sorted(d for d in dirs if include_ignored or d not in EXCLUDES)
        for name in list(dirs) + sorted(files):
            p = Path(base) / name
            if include_ignored or name not in EXCLUDES:
                entry(p, p.relative_to(root).as_posix(), name in dirs)
    return result


# --exclude and the built-in secret patterns only shape the copy; the source hashes and the credential scan read all files.
WHOLE_PROJECT_REMEDY = ('Give your user read permission on the path that the message names, or move it out of the project, then '
                        're-run. --exclude does not help here: the runner reads the whole project, not only what it copies.')


def project_hashes(project: Path) -> dict[str, str]:
    """tree_hashes() of the caller's project: a file of it that cannot be read is the project's fault."""
    try:
        return tree_hashes(project)
    except OSError as exc:
        try:
            name = Path(exc.filename).relative_to(project).as_posix()
        except (TypeError, ValueError):
            name = '.'
        raise LabError(f'Project file cannot be hashed: {printable(name)} ({exc.strerror or type(exc).__name__})',
                       'project-unreadable', WHOLE_PROJECT_REMEDY) from exc


def _shape(value):
    return 'link' if value.startswith('symlink:') else 'file'


def change_record(before: dict, after: dict, omitted_before: list, omitted_after: list, workspace: Path,
                  in_place: bool, started_ns: int) -> dict:
    """Counts of the entries of changes.json and the paths that record cannot name.

    A path that replaced a directory or that a directory replaced is one `type_changed` entry,
    like a file that became a link; the paths below the directory count as added or deleted.
    `links` counts the entries whose before or after value is a link and overlaps the others."""
    counts = dict.fromkeys(('added', 'modified', 'deleted', 'mode_only', 'type_changed', 'links'), 0)
    def directories(rows):
        return {'/'.join(parts[:i]) for parts in (name.split('/')[:-1] for name in rows) for i in range(1, len(parts) + 1)}
    before_dirs, after_dirs = directories(before), directories(after)
    for path in before.keys() | after.keys():
        was, now = before.get(path), after.get(path)
        if was == now:
            continue
        counts['links'] += any(v is not None and _shape(v) == 'link' for v in (was, now))
        if was is None:
            counts['type_changed' if path in before_dirs else 'added'] += 1
        elif now is None:
            counts['type_changed' if path in after_dirs else 'deleted'] += 1
        elif _shape(was) != _shape(now):
            counts['type_changed'] += 1
        elif _shape(was) == 'file' and was.split(':', 1)[1] == now.split(':', 1)[1]:
            counts['mode_only'] += 1
        else:
            counts['modified'] += 1
    known = {row['path'] for row in omitted_before}
    def listed(row):
        if row['path'] not in known:
            return True
        if not in_place:
            return False
        try:
            return (workspace / row['path']).lstat().st_mtime_ns >= started_ns
        except OSError:
            return False
    rows = sorted((row for row in omitted_after if listed(row)), key=lambda row: row['path'])
    record = {'schema': 1, **counts, 'omitted': rows[:OMITTED_LIMIT]}
    if len(rows) > OMITTED_LIMIT:
        record['omitted_total'] = len(rows)
    return record


def change_line(record: dict) -> str:
    counts = ' '.join(f'{name}={record[name]}' for name in
                      ('added', 'modified', 'deleted', 'mode_only', 'type_changed', 'links'))
    line = 'Changes: ' + counts
    if record['omitted']:
        first = ', '.join(printable(f'{row["path"]} ({row["rule"]})') for row in record['omitted'][:3])
        line += f'; omitted {record.get("omitted_total", len(record["omitted"]))}: {first}'
    return line


def record_size(value) -> int:
    """The bytes that save() writes for `value`."""
    return len((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8', 'backslashreplace'))


# The link targets, and what the links pass through on the way to them, are listed in protected-links.json
# and again, one level deeper, in summary.json and result.json beside the rest of the run. Every record is
# read back only up to controls.RECORD_LIMIT (1 MiB), so the lists, measured as summary.json holds them,
# may fill that limit less this reserve.
LINK_RECORD_RESERVE = 128 * 1024

# The links that Linux, which the container runs, follows in one path before it gives up.
LINK_HOPS = 40

# Where protected_hashes() lists what is no longer as recorded on the way of a link. No project path
# starts with a slash.
CHANGED_PASSAGES = '/passages'
PROTECTED_SCHEMA = '/schema'
PROTECTED_ENTRY_SCHEMA = 2
PROTECTED_OVERFLOW = '/overflow'


def entry_state(path: Path) -> str:
    """What stands at `path`, whose directories are known not to be links.

    'directory' (it can be listed and entered) or 'closed' (it cannot), 'link:' and the digest of the
    text of a link, 'file', 'special', 'absent' or 'unreadable'."""
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return 'link:' + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    except (FileNotFoundError, NotADirectoryError):
        return 'absent'
    except OSError:
        return 'unreadable'
    if stat.S_ISDIR(info.st_mode):
        return 'directory' if os.access(path, os.R_OK | os.X_OK) else 'closed'
    return 'file' if stat.S_ISREG(info.st_mode) else 'special'


def passage_state(root: Path, name: str) -> str:
    """entry_state() of `name` below `root` without following a link: 'behind-link' when a directory
    above it is a link now."""
    parts = name.split('/')
    if any(os.path.islink(os.path.join(root, *parts[:end])) for end in range(1, len(parts))):
        return 'behind-link'
    return entry_state(os.path.join(root, *parts))


def protected_link_targets(workspace: Path, declared: list[str], passages: list | None = None) -> list[dict]:
    """The paths that a link under the declared protected paths leads to, inside the copy.

    A link is protected by its text only: the hash of a link at a protected path, or below a protected
    directory, says where it points but not what is there. Run once, when the copy is complete and no
    agent has started; the answer is kept in `protected-links.json` and used wherever the declared set
    was used. Every link is read at this moment only: a link is never followed after an agent has run.

    Each link is resolved as the kernel resolves it: one name after the other, a link on the way is
    followed where it stands, and `..` leaves the directory that the walk really is in. What the link
    leads to in the end is returned, to be protected as a path of its own; so is a link that another
    link names in the end. A directory found there is searched for further links.

    A file that only slashes and `.` follow, as in `file/`, is where the way ends too. Linux, which runs
    the checks, refuses such a path; some systems open the file, so its content is compared as well.

    Everything else that the resolution depends on goes into `passages`, when a list is given, as
    {'path', 'state'} (see entry_state()): each directory that is entered by name, each link with
    more of the path behind it, and whatever stops the resolution, such as a missing name. These are
    not protected paths: only their state is compared, never what a directory holds.

    A link that leaves the workspace (absolute, or above it) is followed no further. After LINK_HOPS
    links the resolution ends, as a loop does.

    Lists that do not fit in the run's records stop the run here, before any stage: a partial set would
    leave the rest unguarded. They may take 896 KiB (see LINK_RECORD_RESERVE); a target takes 56 bytes
    there plus its path and its link, so about 8,600 fit when both are 25 bytes long. The hashes of the
    targets must fit too: see protected_before()."""
    root = Path(os.path.abspath(workspace))
    declared = list(dict.fromkeys(os.path.normpath(name) for name in declared))
    seen = set(declared)
    passed = set()
    rows = {'link_targets': [], 'link_passages': []}
    further = 0  # what every row after the first of its list adds to the size
    limit = controls.RECORD_LIMIT - LINK_RECORD_RESERVE

    def add(key: str, row: dict):
        nonlocal further
        if rows[key]:
            further += (record_size({'protected_inputs': {key: [row, row]}})
                        - record_size({'protected_inputs': {key: [row]}}))
        rows[key].append(row)
        first = {name: listed[:1] for name, listed in rows.items() if listed or name == 'link_targets'}
        if record_size({'protected_inputs': first}) + further > limit:
            rows[key].pop()
            targets, entries = (len(listed) for listed in rows.values())
            raise LabError(f'The protected paths hold links to more other paths than the run records can list: '
                           f'{targets} targets and {entries} entries on the '
                           f'way to them fill the {limit} bytes that a record keeps for them (1 MiB less '
                           f'{LINK_RECORD_RESERVE} for the rest of the run); protect fewer paths or remove the links',
                           'too-many-links')

    def target(name: str, link: str):
        if name not in seen:
            add('link_targets', {'path': name, 'link': link})
            seen.add(name)

    def passage(name: str, state: str):
        if name not in passed:
            add('link_passages', {'path': name, 'state': state})
            passed.add(name)

    def follow(here: list, steps: list, link: str | None) -> str | None:
        """Walk `steps` from the directory `here`; return the directory that the walk ends at, if it does.

        `link` is the last link followed. It is None while a declared path is still read by its own names:
        protected_hashes() guards those, up to and including the first link among them."""
        followed = 0 if link is None else 1
        while steps:
            step = steps.pop(0)
            if step in ('', '.'):
                continue
            if step == '..':
                if not here:
                    return None
                here.pop()
                continue
            here.append(step)
            name = '/'.join(here)
            state = entry_state(root / name)  # every name before this one was walked, so none is a link
            if state.startswith('link:'):
                text = os.readlink(root / name)
                if link is not None:
                    if steps:
                        passage(name, state)
                    else:
                        target(name, link)
                followed += 1
                if followed > LINK_HOPS or os.path.isabs(text):
                    return None
                link = name
                here.pop()
                steps[:0] = text.split('/')
            elif state in ('directory', 'closed'):
                if link is not None:
                    passage(name, state)
            else:
                # A file, or nothing: the walk ends here, whether or not the path does.
                if link is None:
                    return None
                if state in ('file', 'special') and not set(steps) - {'', '.'}:
                    steps.clear()  # `file/` or `file/.`: refused by Linux, opened by some systems
                if state != 'file' or steps:
                    passage(name, state)
                # What a reader would get once the missing directories are there.
                if not steps or (state not in ('file', 'special') and not {'', '.', '..'} & set(steps)):
                    target('/'.join([name, *steps]), link)
                return None
        if link is not None and here:
            target('/'.join(here), link)
        return '/'.join(here) or None

    search = [follow([], name.split('/'), None) for name in declared]
    searched = set()
    while search:
        folder = search.pop(0)
        if folder is None or folder in searched:
            continue
        searched.add(folder)
        for base, dirs, files in os.walk(root / folder, followlinks=False):
            for entry in sorted(dirs + files):
                path = Path(base) / entry
                if path.is_symlink():
                    link = path.relative_to(root)
                    text = os.readlink(path)
                    if not os.path.isabs(text):
                        search.append(follow(list(link.parts[:-1]), text.split('/'), link.as_posix()))
    if passages is not None:
        passages.extend(rows['link_passages'])
    return rows['link_targets']


def record_protected_links(runroot: Path, workspace: Path, declared: list[str], summary: dict) -> list[dict]:
    """Resolve the links under the protected paths, once, and keep the answer in the run's records.

    `protected-links.json` has schema 2 with `added` (targets) and `passages`. A record of schema 1 has
    targets only: that run did not watch what its links pass through."""
    passages = []
    added = protected_link_targets(workspace, declared, passages)
    if added or passages:
        save(runroot / 'protected-links.json', {'schema': 2, 'added': added, 'passages': passages})
    summary['protected_inputs']['link_targets'] = added
    if passages:
        summary['protected_inputs']['link_passages'] = passages
    return added


def effective_protected(runroot: Path, declared: list[str]) -> list[str]:
    """The declared protected paths plus the link targets that `protected-links.json` recorded."""
    path = Path(runroot) / 'protected-links.json'
    if not path.exists():
        return list(declared)
    return list(declared) + [row['path'] for row in controls.read(path)['added']]


def protected_passages(runroot: Path) -> list[dict]:
    """What `protected-links.json` recorded on the way of the links: none in a record of schema 1."""
    path = Path(runroot) / 'protected-links.json'
    if not path.exists():
        return []
    return controls.read(path).get('passages', [])


def protected_hashes(workspace: Path, paths: list[str], record_unreadable: bool = False,
                     passages: list | tuple = ()) -> dict:
    """The hashes and entry kinds at and below each protected path.

    What cannot be read stops the run while no agent has started: it could not be compared later. With
    `record_unreadable`, for a workspace that agents or checks have used, 'unreadable:ERROR' stands in
    place of the hash instead, so the path differs from its first record and the checks still run.

    Of `passages` only those are listed, under CHANGED_PASSAGES, whose state differs from the recorded
    one: the result is then not the first record either."""
    result = {PROTECTED_SCHEMA: PROTECTED_ENTRY_SCHEMA}
    def unreadable(path,rule):
        if not record_unreadable:
            raise LabError('Protected path cannot be read: '+printable(path),'project-unreadable',WHOLE_PROJECT_REMEDY)
        return rule
    for name in paths:
        current=workspace
        for part in Path(name).parts:
            parent,current=current,current/part
            relative=current.relative_to(workspace).as_posix()
            try:
                # A parent that can be entered but not listed still gives the file to a reader who knows its
                # name, while the copy for the checks leaves the whole directory out.
                os.scandir(parent).close()
                current.lstat()
            except PermissionError as exc:
                result[name]={'.':unreadable(parent.relative_to(workspace).as_posix(),'unreadable:'+type(exc).__name__)}
                break
            except OSError:
                pass  # missing: tree_hashes() answers with no entries
            if current.is_symlink():
                # Under the stopped-writer lease, do not hash through an ancestor
                # link into host files. Record the mutation itself instead.
                result[name]={'linked_component':relative,
                              'link_target_digest':hashlib.sha256(os.readlink(current).encode()).hexdigest()}
                break
        else:
            omitted=[]
            result[name]=tree_hashes(workspace/name,include_ignored=True,omitted=omitted,include_entry_kinds=True)
            for row in omitted:
                if row['rule'].startswith('unreadable:'):
                    result[name][row['path']]=unreadable((Path(name)/row['path']).as_posix(),row['rule'])
    changed={}
    for row in passages:
        state=passage_state(workspace,row['path'])
        if state!=row['state']:
            changed[row['path']]=state
    if changed:
        result[CHANGED_PASSAGES]=changed
    return result


_PROTECTED_FILE_HASH = re.compile(r'[0-7]{4}:[0-9a-f]{64}')
_PROTECTED_SPECIAL = re.compile(r'special:(?:fifo|socket|block-device|char-device|unknown):-?\d+:\d+:-?\d+:-?\d+')


def read_protected_record(path: Path) -> dict:
    """Read historical and entry-kind records without normalizing away the schema."""
    def invalid(detail):
        return LabError(f'{path.name}: {detail}', 'protected-record-invalid')

    try:
        record = controls.read(path, limit_bytes=True)
    except controls.ControlError as exc:
        raise invalid(str(exc)) from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise invalid(f'cannot read protected input record ({type(exc).__name__})') from exc
    if not isinstance(record, dict):
        raise invalid('expected a protected input object')
    version = record.get(PROTECTED_SCHEMA, 1)
    if PROTECTED_SCHEMA in record and (type(version) is not int or version != PROTECTED_ENTRY_SCHEMA):
        raise invalid('unsupported protected input schema')
    if PROTECTED_OVERFLOW in record:
        size = record[PROTECTED_OVERFLOW]
        if set(record) == {PROTECTED_SCHEMA, PROTECTED_OVERFLOW} and type(size) is int and size > controls.RECORD_LIMIT:
            return record
        raise invalid('invalid protected input size diagnostic')

    def entry_value(value):
        return (value.startswith(('symlink:', 'unreadable:')) or _PROTECTED_FILE_HASH.fullmatch(value)
                or (version == PROTECTED_ENTRY_SCHEMA and
                    (value == 'directory' or _PROTECTED_SPECIAL.fullmatch(value))))

    for name, entries in record.items():
        if name == PROTECTED_SCHEMA:
            continue
        if not isinstance(entries, dict) or not all(isinstance(value, str) for value in entries.values()):
            raise invalid('invalid protected input entries')
        if name == CHANGED_PASSAGES:
            continue
        if name.startswith('/') or not name:
            raise invalid('invalid protected input path')
        if (set(entries) == {'linked_component', 'link_target_digest'} and entries['linked_component']
                and re.fullmatch(r'[0-9a-f]{64}', entries['link_target_digest'])):
            continue
        if not all(entry_value(value) for value in entries.values()):
            raise invalid('invalid protected input entry value')
    return record


def protected_before(workspace: Path, declared: list[str], added: list[dict]) -> dict:
    """The hashes of the declared protected paths and their link targets, as protected-before.json keeps them.

    That record is read back after the agents, and only up to controls.RECORD_LIMIT (1 MiB). Link targets
    that take it past the limit stop the run here, before any stage, with too-many-links."""
    hashes = protected_hashes(workspace, list(declared) + [row['path'] for row in added])
    size = record_size(hashes)
    limit = controls.RECORD_LIMIT
    if size > limit:
        declared_hashes = {PROTECTED_SCHEMA: PROTECTED_ENTRY_SCHEMA, **{name: hashes[name] for name in declared}}
        if added and record_size(declared_hashes) <= limit:
            raise LabError(f'The protected paths hold links to {len(added)} other paths, whose hashes take protected-before.json '
                           f'to {size} bytes, above the {limit} bytes (1 MiB) that a record may hold; '
                           'protect fewer paths or remove the links', 'too-many-links')
        raise LabError(f'Protected input entries take protected-before.json to {size} bytes, above the {limit} bytes '
                       '(1 MiB) that a record may hold; protect fewer paths', 'protected-record-too-large')
    return hashes


def trusted_runtime(runroot):
    """Freeze helpers before any child starts, including self-evaluation in place."""
    target=runroot/'trusted-runtime'
    with controls.lock(runroot):
        if target.exists():
            if tree_hashes(target,include_ignored=True)!=controls.read(runroot/'runtime-snapshot.json'):
                raise LabError('Runtime snapshot changed', 'runtime-modified')
            return target
        for path in RUNTIME.rglob('*'):
            if path.is_symlink() or (path.is_file() and path.stat().st_nlink!=1):
                raise LabError('Runtime helper sources must be non-linked reviewed files', 'runtime-modified')
        temp=runroot/('.trusted-runtime-'+uuid.uuid4().hex)
        try:
            shutil.copytree(RUNTIME,temp,ignore=shutil.ignore_patterns('__pycache__'))
            save(runroot/'runtime-snapshot.json',tree_hashes(temp,include_ignored=True))
            temp.rename(target)
        finally:
            if temp.exists():shutil.rmtree(temp)
    return target


class StageLifecycle:
    """The closing lifecycle transitions of one stage, each under a bounded stage lock.

    A steer, extend-budget or patch command that is stopped while it holds the
    stage lock must not keep the caller past its deadline. The first transition
    that cannot take the lock within the bound ends the sequence: no later
    status is written, since each needs its predecessor and state.json is never
    written without the lock. The stage keeps its last committed status, the
    state a lost controller leaves, which every consumer already treats as not
    finalized and not clean; state.json stays the authority on how far it got.
    record() reports it with the existing receipt fields only: the
    `control_lock_busy` control warning and, unless another supervisor fault is
    already recorded, the existing `recovery_error` fault. The process and
    cleanup evidence is kept as written.
    """
    def __init__(self, runroot, desc):
        self.runroot, self.desc, self.blocked = runroot, desc, None

    def advance(self, status, **fields):
        if self.blocked is not None:
            return
        try:
            with controls.bounded_locks():
                controls.transition(self.runroot, self.desc, status, **fields)
        except controls.LockBusy:
            self.blocked = status

    def record(self, result):
        note_control_lock_busy(result)
        # Same format as the existing recovery receipt: the exception type name.
        # Never replace a fault already recorded, so its classification stands.
        if not any(result.get(name) for name in outcomes.SUPERVISOR_FAULTS):
            result['recovery_error'] = controls.LockBusy.__name__
        result['exit_code'] = result.get('exit_code') or 2


def scorer_mount_arguments(root) -> list[str]:
    """The read-only mount of a frozen scorer, placed before the image of a check stage."""
    return ['--mount',f'type=bind,src={root},dst=/opt/pi-scorer,readonly,bind-recursive=disabled']


def stage_identity_arguments(run_id, attempt_id) -> list[str]:
    """The run and attempt identity every non-agent stage container receives."""
    return ['--env',f'PI_LAB_RUN_ID={run_id}','--env',f'PI_LAB_ATTEMPT_ID={attempt_id}']


def run_stage(args, image: str, runroot: Path, workspace: Path, label: str,
              operation: list[str], task=None, endpoint=None, secret='', access='rw', network=None, timeout=120, scorer_assets=None,
              application_secrets=None, redaction_secrets=()):
    application_secrets = application_secrets or {}
    if (task or {}).get('application_secrets') and not application_secrets:
        raise LabError('Assigned application credentials were not resolved', 'application-credentials')
    if application_secrets and (operation[0] != 'agent' or workspace != runroot / 'workspace'
                                or set(application_secrets) != set((task or {}).get('application_secrets', {}))):
        raise LabError('Application credentials require an assigned agent and owned snapshot', 'application-credentials')
    if workspace.resolve()==runroot.resolve() or workspace.resolve() in runroot.resolve().parents:
        raise LabError('Parent run/control sources must remain outside the workspace', 'path-inside-project')
    helpers=trusted_runtime(runroot)
    network=egress.stage_network(sys.modules[__name__],args,operation[0],network)
    # UUID sources are created exactly once, outside every writable child mount.
    stage_id = str(uuid.uuid4())
    control = runroot / 'controls' / stage_id
    control.mkdir(parents=True)
    inbox, outbox = control_channels(control, args.uid)
    channels = {'label': label, 'stage_id': stage_id, 'control': str(control),
                'inbox': str(inbox), 'outbox': str(outbox)}
    if endpoint is not None:
        save(control / 'endpoint.json', endpoint)
        (control / 'endpoint.json').chmod(0o644)
    if task is not None:
        save(control / 'task.json', task)
        (control / 'task.json').chmod(0o644)
    if (runroot / 'challenge.json').exists():
        save(control / 'challenge.json', json.loads((runroot / 'challenge.json').read_text()))
        (control / 'challenge.json').chmod(0o644)
    state = state_dir(runroot / 'children', stage_id, args.uid)
    name = 'pi-lab-' + uuid.uuid4().hex[:12]
    argv = docker_args(args, image, workspace, control, state, name, network or args.network, access, bool(secret), helpers=helpers)
    if scorer_assets:
        argv[-2:-2]=scorer_mount_arguments(scorer_assets['root'])
    desc = controls.create(runroot, workspace, label, operation[0], task, control, state, stage_id, name, getattr(args,'lock_file',default_lock_file()))
    if operation[0]=='agent' and getattr(args,'_indexed_binding',None):
        desc['inference_binding']=copy.deepcopy(args._indexed_binding)
        controls.atomic(runroot/'stages'/stage_id/'descriptor.json',desc)
    credential_receipt = runroot / 'stages' / stage_id / 'application-credentials.json'
    indexed_sensitive=operation[0]=='agent' and bool(getattr(args,'_indexed_session',None))
    native_sensitive=operation[0]=='agent' and bool({'max_tool_calls','reporting_reserve_calls','reporting_reserve_seconds'} & set(task or {}))
    native_sink={} if native_sensitive else None
    if application_secrets or indexed_sensitive or native_sensitive:
        controls.atomic(credential_receipt, {'schema': 1, 'references': task.get('application_secrets',{}), 'status': 'pending'})
    argv[-2:-2]=stage_identity_arguments(desc['run_id'],desc['attempt_id'])
    with controls.lock(runroot):
        running = controls.transition(runroot, desc, 'running', started_at=now())
    result = {}
    try:
        controls.atomic(control / 'stage.json', {**desc, 'stage_revision':running['revision']}, 0o644)
        if operation[0]=='agent':
            result=segments.execute(sys.modules[__name__],args,image,runroot,workspace,label,task,endpoint,secret,desc,access,network or args.network,timeout,helpers,
                                    application_secrets=application_secrets, redaction_secrets=redaction_secrets,
                                    **({'native_context_sink':native_sink} if native_sink is not None else {}))
        else:result = stream_run(argv + operation, runroot / label, timeout, name, secret, redaction_secrets=redaction_secrets)
        return result
    finally:
        if not result and (runroot/label/'process.json').exists():
            try:result=controls.read(runroot/label/'process.json')
            except (OSError,ValueError,controls.ControlError):pass
        egress.stamp(sys.modules[__name__],args,runroot/label,result,network)
        if (operation[0]=='agent' and (task or {}).get('application_execution')
                and native_sink and native_sink.get('coordinator') is not None):
            from application_execution import settlement_diagnostic,settlement_failure_recorded
            coordinator=native_sink['coordinator']
            if settlement_failure_recorded(coordinator):
                result['application_settlement_failure']=settlement_diagnostic(coordinator=coordinator)
        try:
            with controls.bounded_locks():controls.capture_observations(runroot,desc,closing=True)
        except (OSError,ValueError,controls.ControlError) as exc:
            if isinstance(exc,controls.LockBusy):note_control_lock_busy(result)
            result['observation_error']=True;result['exit_code']=2
        lifecycle=StageLifecycle(runroot,desc)
        lifecycle.advance('stopping')
        if application_secrets or indexed_sensitive or native_sensitive:
            if indexed_sensitive:redaction_secrets=[*redaction_secrets,*args._indexed_session.redaction]
            if native_sink and native_sink.get('coordinator') is not None:
                redaction_secrets=[*redaction_secrets,*native_sink['coordinator'].redaction_values()]
            receipt = application_credentials.finish(runroot, desc, application_secrets, secret, result, redaction_secrets)
            controls.atomic(credential_receipt, {**receipt, 'references': task.get('application_secrets',{})})
            result['application_credentials'] = receipt
            if receipt['status'] != 'removed' or receipt['workspace'] != 'clean':
                result.update(exit_code=2, termination_reason='application_credential_cleanup')
                result['cleanup_confirmed'] = False
                if result.get('evidence'):
                    result['evidence'].update(agent_invocation_verified=False, completion_verified=False, invocation_status='invalid')
            save(runroot / label / 'process.json', result)
        if operation[0]=='agent' and (task or {}).get('application_execution'):
            import application_completion
            specification=getattr(args,'_application_execution',{})
            stage=next((item for item in specification.get('plan',{}).get('stages',[])
                        if item['id']==task['application_execution']['stage_id']),None)
            if stage is None:raise LabError('Compiled application stage binding unavailable', 'internal-error')
            completion=application_completion.stage_result(stage,result.get('application_completion_context'),
                result,result.get('application_credentials'))
            result['application_completion']=completion['projection']
            result['application_completion_result']=completion['result']
            save(runroot / label / 'process.json',result)
        lifecycle.advance('stopped', exit_code=result.get('exit_code'),
                          cleanup_confirmed=result.get('cleanup_confirmed', False))
        lifecycle.advance('finalized')
        if lifecycle.blocked is not None:
            lifecycle.record(result)
            save(runroot / label / 'process.json', result)


def endpoint_secret(endpoint: dict, args) -> str:
    """Resolve the endpoint key from the environment or the host secret store.

    Missing keys raise a 'missing-secret' blocker (exit 3) naming the exact command
    that lets the user type the key with hidden input. Prompting happens only when
    explicitly requested with --prompt-secret, so an unattended agent never hangs.
    """
    if getattr(args,'_indexed_session',None):return args._indexed_session.token
    if getattr(args,'_parallel_session',None):return args._parallel_inference_key
    name = endpoint['api_key_env']
    input_rules.require_key_name(name)
    store = getattr(args, 'secrets_dir', None)
    try:
        value, source = secret_store.resolve_secret(name, store)
    except secret_store.SecretError as exc:
        if exc.reason == 'invalid-secret':
            raise LabError(str(exc), 'invalid-secret', exc.remedy or remedy('invalid-secret')) from None
        raise LabError(str(exc), 'secret-store-insecure', exc.remedy or remedy('secret-store-insecure')) from None
    if not value and getattr(args, 'prompt_secret', False):
        try:
            value = secret_store.prompt_secret(name)
        except secret_store.SecretError as exc:
            raise LabError(str(exc), 'missing-secret', remedy('missing-secret', name=name)) from None
        try:
            path = secret_store.write_secret(name, value, store)
        except secret_store.SecretError as exc:  # the key was typed and is not stored: the run stops, and says why
            raise LabError(str(exc), 'secret-store-insecure', exc.remedy or remedy('secret-store-insecure')) from None
        note(f'Stored {name} in {path} (0600, {secret_store.fingerprint(value)}).')
        source = 'prompt'
    if not value:
        raise LabError(f'The endpoint key {name} is not set in the environment or the secret store '
                       f'({secret_store.secret_path(name, store)}).', 'missing-secret', remedy('missing-secret', name=name))
    args.secret_source = source
    input_rules.refuse_expanded_secrets(getattr(args, '_endpoint_templates', None), [value])
    if key_rules.skips_redaction([value]):
        note_short_key()
    return value


def refuse_stored_key_in_templates(endpoint: dict, templates, store, references=()) -> None:
    """For a command that shows or stores an endpoint before it needs the key: no template may have brought the key
    into it, and it holds no stored application credential that `references` names. An unusable store is reported
    where the secret is needed."""
    credentials = stored_values(references, store)
    if templates:
        # Only the key may come from the environment; an application credential comes from the store.
        try:
            key = secret_store.resolve_secret(endpoint['api_key_env'], store)[0]
        except secret_store.SecretError:
            key = ''
        input_rules.refuse_expanded_secrets(templates, [key, *credentials])
    # The saved environment and the text of the file name no template and may hold one all the same.
    if application_credentials.Redactor(credentials).contains(json.dumps(endpoint, ensure_ascii=False).encode()):
        raise LabError('The endpoint holds an application credential, and a secret never becomes part of a URL or a model id. '
                       'Write the address or the model id that the field needs into the endpoint file, or save the environment again',
                       'invalid-endpoint')


def stored_values(references, store) -> list[str]:
    """The stored values of these references that can be read, for a command that only compares them."""
    values = []
    for reference in references:
        with contextlib.suppress(secret_store.SecretError):
            values.append(secret_store.read_value(reference, store))
    return values


def note_short_key() -> None:
    """One line for a command whose inference key is too short to be removed from its output."""
    if not OUTPUT['short_key']:
        OUTPUT['short_key'] = True
        note(f'Warning: the key of the model endpoint has fewer than {key_rules.MINIMUM_KEY_LENGTH} characters. It is not removed '
             'from output, so it stays readable in the local evidence of this run; use a longer key to have it removed.')


def secret_store_outside(project: Path | None, args) -> None:
    if project is None:
        return
    store = checked_path(secret_store.default_store() if not getattr(args, 'secrets_dir', None) else Path(args.secrets_dir))
    if store == project or project in store.parents:
        raise LabError(f'The secret store {store} is inside the project and would be visible to agents. Move it '
                       '(PI_LAB_SECRETS_DIR or --secrets-dir) outside the project.', 'secret-store-insecure',
                       remedy('secret-store-insecure'))


def resolve_endpoint_path(args) -> Path:
    """Explicit --endpoint wins; otherwise the saved environment, which must be confirmed and healthy."""
    if getattr(args, 'endpoint', None):
        return input_path(Path(args.endpoint))
    try:
        saved = lab_env.require_ready(getattr(args, 'session', None), getattr(args, 'secrets_dir', None))
        lab_env.use_saved_host_gateway(args)
        return saved
    except lab_env.EnvError as exc:
        steps = {'needs-session': 'Run `env new-session`, keep the id for this conversation, pass --session ID.',
                 'no-environment': 'Run the environment setup flow: `env discover`, user picks a model, `env save`.',
                 'needs-confirmation': 'Ask the user to confirm the saved environment, then run `env confirm --session ID`.',
                 'broken': 'Ask the user to fix the failing variable or set up a new environment (`env status` explains).'}
        if exc.advice:  # a failure that names its own remedy and code is reported as it is
            raise
        raise LabError(str(exc), ENVIRONMENT_STATE_CODES.get(exc.state, 'environment-broken'), steps.get(exc.state, '')) from None


def profile_for_run(args) -> dict:
    """The agent profile of the command line: the one its offline check read, else the file it names."""
    handed = getattr(args, '_checked_profile', None)
    if handed is not None:
        return copy.deepcopy(handed)
    return load_agent_profile(args.agent_profile) if getattr(args, 'agent_profile', None) else agent_profiles.builtin()


def plan_for_run(args, raw: dict, base: Path, profile: dict, external_bindings=False) -> dict:
    """The validated plan: the one the offline check validated, else the validation of `raw`.

    The check hands over what it read once (prompt files included), so the run uses what was checked;
    the caller may change the copy it gets. The scorer files it read once as well come from scorer_contents."""
    handed = getattr(args, '_checked_plan', None)
    if handed is not None and not external_bindings:
        return copy.deepcopy(handed)
    return validate_plan(raw, base, profile, external_bindings=external_bindings)


def scorer_contents(args, index: int, contract: dict):
    """The content of the scorer files of check `index` that the offline check read, else None: read them now."""
    handed = (getattr(args, '_checked_scorers', None) or {}).get(index)
    return handed[1] if handed is not None and handed[0] == contract else None


def endpoint_for_run(args) -> dict:
    """The endpoint of the command line: the file its offline check read, else the file or saved environment."""
    handed = getattr(args, '_checked_endpoint', None)
    if handed is not None:
        return copy.deepcopy(handed)
    args._endpoint_templates = []
    return read_input(load_endpoint, 'invalid-endpoint', resolve_endpoint_path(args), templates=args._endpoint_templates)


def environment_for_run(args) -> dict:
    """The project environment of the image probe: the file the offline check read, else the file or the default."""
    handed = getattr(args, '_checked_environment', None)
    if handed is not None:
        return copy.deepcopy(handed)
    if getattr(args, 'environment', None):
        return read_input(load_environment, 'invalid-environment-file', Path(args.environment))
    return validate_environment({})


def require_project_directory(project: Path) -> None:
    """Refuse a project that is not a directory, or that is / or the complete home."""
    if not project.is_dir() or project == Path('/') or project == Path.home():
        raise LabError('Choose a project directory, not / or your complete home','invalid-project')


def require_lease_outside_project(args) -> None:
    """The host admission lease must not live in the project, which agents can see."""
    if getattr(args,'project',None):
        project=checked_path(Path(args.project));lease=Path(args.lock_file).expanduser().absolute()
        if lease==project or project in lease.parents or project in lease.resolve().parents:
            raise LabError('The host admission lock must remain outside the project', 'path-inside-project')


def require_stage_networking(plan: dict, args) -> None:
    """A setup or check stage that asks for networking runs only when its phase is explicitly allowed."""
    for phase in ('setup', 'checks'):
        for t in plan[phase]:
            allowed = args.allow_setup_network if phase == 'setup' else args.allow_check_network
            if t['network'] == 'inherit' and not allowed:
                raise LabError(f'{phase}/{t["name"]} requests networking: review it and explicitly allow that phase', 'network-not-allowed')


def _suite_admission(args, existing_identity):
    if existing_identity is None:
        return admission_lock(args.lock_file,args.lock_wait_seconds)
    from resources import existing_admission_lock
    return existing_admission_lock(args.lock_file,existing_identity,args.lock_wait_seconds)


def require_event_contract(event_contract: str, release: str) -> None:
    """A reviewed Pi release completes on agent_settled; process-exit is historical inspection only."""
    if event_contract != release_contracts.contract(release)['completion']:
        raise LabError('Reviewed Pi releases require agent_settled; process-exit is historical inspection only',
                       'unsupported-event-contract')


def model_receipt(endpoint: dict, release: str) -> dict:
    """The reasoning receipt of an endpoint for a Pi release, or the refusal of its settings."""
    try:_,_,_,reasoning_receipt=pi_contract.model_configuration(endpoint,release)
    except ValueError as exc:
        raise LabError(str(exc),'unsupported-pi-settings','Review PI-COMPATIBILITY.md; omit numeric reasoning budgets for this profile or qualify the explicitly selected release.') from exc
    return reasoning_receipt


def require_profile_admitted(profile: dict, release: str) -> None:
    """The agent profile must match the contract of the Pi release."""
    try: agent_profiles.admit(profile, release)
    except ValueError as exc: raise LabError(str(exc), 'unsupported-agent-profile') from exc


def run_failure_without_result(record, exc, phase):
    """Report a command failure when this invocation cannot return a sealed result."""
    failure = classify_failure(exc, phase)
    code = _print_failure(exc, failure)
    emit_document(outcomes.fallback(record, phase, failure['reason'], status=failure['status'], exit_code=code),
                  indent=None)
    return code


@secret_store.diagnostic_scope()
def run_suite(args, smoke=False, initial_record=None, *, existing_lease_identity=None):
    """Run under ordinary admission or an explicitly bound existing native lease.

    The keyword is a trusted parent library binding, not a CLI selector or an
    operation approval. The existing registry must pass unchanged admission and
    terminal gates. No lease/registry creation or ordinary fallback is permitted
    for this explicit route. Parallel cohort admission remains separate.
    """
    # The identity is data, never a callback-bearing object. Preserve a plain
    # dictionary snapshot; the native admission primitive validates its fields.
    if type(existing_lease_identity) is dict:
        existing_lease_identity=dict(existing_lease_identity)
    initial=copy.deepcopy(initial_record) if initial_record is not None else outcomes.initial()
    try:attempt=outcomes.Attempt(args,initial)
    except (OSError,ValueError,controls.ControlError) as exc:
        return run_failure_without_result(initial, LabError(str(exc), 'evidence_destination_unavailable'),
                                          'evidence_destination')
    failure = None
    held_by = ''
    args._attempt_root=attempt.root
    args._attempt_identity={k:attempt.record[k] for k in ('run_id','attempt_id')}
    import resources;resources.describe_holder(run_id=attempt.record['run_id'])
    ended=None   # what ended the run early
    kept=None    # why a sealed pass without its proof could not be taken back
    def record_error(error):
        """Write into the record how the run ended early; the first error stays."""
        nonlocal ended, failure, held_by
        if ended is not None or attempt.sealed is not None:return
        ended=error
        _observe_last_process(attempt)
        private=getattr(args,'_parallel_session',None)
        if not isinstance(error,KeyboardInterrupt):
            secret_store.remember_secrets(getattr(args, '_application_values', ()))
            failure = classify_failure(error, attempt.record['infrastructure']['phase'])
            # These command-level errors have dedicated exits. Other refusals use the sealed run outcome.
            command_failure = failure['reason'] if failure['exit_code'] in (EXIT_NEEDS_SECRET, 70) else None
            attempt.fail(error, command_failure=command_failure)
            held_by = _busy_holder(attempt.record['infrastructure'], error)
        elif private is not None and private.owner_lost and not private.cancelled:
            attempt.record['controller_interruption']={'kind':'controller_lost','scope':'private admission owner channel closed'}
            attempt.record['infrastructure'].update(status='failed',reason='controller_lost')
            attempt.record['invocation']['status']='invalid'
            if attempt.record['termination']['reason'] in ('not_started','completed','cancelled'):
                attempt.record['termination'].update(reason='process_error',trigger='controller_lost')
            if attempt.record['scoring']['status']!='completed':
                attempt.record['scoring'].update(status='skipped',reason='controller_lost')
                attempt.record['task_result'].update(status='unknown',score=None,test_counts=None)
        else:attempt.cancel()
    def seal(error):
        """Called by the registry when the lease of a run with an application helper closes, before its proof."""
        if error is not None:
            record_error(error)
            if getattr(args,'score_after_cancel',False) and isinstance(error,KeyboardInterrupt) and attempt.record['scoring']['status']=='skipped':
                attempt.record['scoring']['reason']='post_cancellation_scoring_unavailable'  # nothing may be written after the proof
        # Interrupts are held meanwhile, so a stage command that was stopped with the lock is not waited for.
        with controls.bounded_locks():attempt.finalize()
    def unseal(failure):
        """Called by the registry when the proof could not be published: the run does not end as what it was sealed as."""
        nonlocal kept
        if ended is not None or not os.path.lexists(attempt.root/'result.json'):return  # it is no pass
        if isinstance(failure,(OSError,ValueError)):failure=resources.registry_failure(failure)
        try:
            with controls.bounded_locks():attempt.withdraw()
        except (OSError,ValueError,controls.ControlError):
            kept=failure
            return
        record_error(failure)
        try:
            with controls.bounded_locks():attempt.finalize()
        except (OSError,ValueError,controls.ControlError):pass  # tried again below, where an interrupt can end it
    attempt.record['probe_receipt_contract']=1
    if getattr(args,'_cli_defaults',None):attempt.record['cli_defaults']=args._cli_defaults  # the same dict: a saved host mapping that is applied later updates it
    attempt.persist()
    try:
        attempt.record['infrastructure']['phase']='admission'
        budget_overrides(args)
        if getattr(args,'compiled_plan',None):
            import application_dispatch
            application_dispatch.prepare(args,attempt,sys.modules[__name__])
        requested_policy(args)
        require_lease_outside_project(args)
        private=getattr(args,'_parallel_session',None)
        if existing_lease_identity is not None and private is not None:
            raise AdmissionError('resource-policy-invalid')
        lease=private.admission(args,attempt) if private is not None else _suite_admission(args,existing_lease_identity)
        with lease as registry:
            attempt.publish_latest(args)
            if registry is not None:
                registry.runroot=attempt.root
                registry.binding={k:attempt.record[k] for k in ('run_id','attempt_id','trial_id') if k in attempt.record}
                if getattr(args,'inference_env',None) or getattr(args,'_indexed_plan_selection',False) or getattr(args,'_indexed_session',None):registry.binding['indexed_host_generation']=2
                if private is None:
                    registry.command=lambda argv:command(argv,timeout=15,required=False)
                    registry.seal,registry.unseal=seal,unseal
            if (getattr(args,'inference_env',None) or getattr(args,'_indexed_plan_selection',False)) and not getattr(args,'_indexed_session',None):
                import indexed_execution
                with indexed_execution.admission(sys.modules[__name__],args,attempt,registry,smoke):
                    _execute_suite(args,attempt,smoke)
            else:_execute_suite(args,attempt,smoke)
    except KeyboardInterrupt as exc:
        if attempt.sealed is not None and ended is None and kept is None:
            # The run was complete, with its proof, before the lease delivered the interrupt.
            emit_document(attempt.finalize(),ensure_ascii=False)
            raise
        record_error(exc)
        if (attempt.sealed is None and isinstance(ended,KeyboardInterrupt) and not attempt.record.get('controller_interruption')
                and getattr(args,'score_after_cancel',False) and attempt.record['scoring']['status']=='skipped'):
            try:
                with _suite_admission(args,existing_lease_identity):
                    plan=controls.read(attempt.root/'plan.json')
                    receipts={i:controls.read(attempt.root/'scorers'/(str(i)+'.json')) for i,t in enumerate(plan['checks']) if t.get('scorer')}
                    score_artifacts(args,attempt,plan,attempt.record['image'],Path(attempt.record['workspace']),receipts,post_cancel=True)
            except Exception:
                attempt.record['scoring'].update(status='skipped',reason='post_cancellation_scoring_unavailable')
    except Exception as exc:
        if attempt.sealed is not None and ended is None and kept is None:
            # Complete, with its proof, so its files stay as they are; the lease failed after it.
            return run_failure_without_result(attempt.record, exc, 'admission')
        record_error(exc)
    if kept is not None:
        return run_failure_without_result(attempt.record, LabError(
            'The run is no pass, whatever its result.json says: its owner proof could not be published, and the result '
            f'could not be taken back. Later runs under its lease are refused. Run: {printable(str(attempt.root))}',
            'evidence_finalization_failed'), 'finalization')
    try:report=attempt.finalize()
    except (OSError,ValueError,controls.ControlError) as exc:
        return run_failure_without_result(attempt.record, LabError(str(exc), 'evidence_finalization_failed'),
                                          'finalization')
    if failure is not None:
        failure['exit_code'] = report['exit_code']
        if failure['kind'] == 'blocked':
            failure['status'] = report['status']
        _print_failure(ended, failure, held_by=held_by)
    if not json_output() and not getattr(args,'_wrapped_run',False):
        for line in reply_diagnostics.text_lines(report,reply_diagnostics.findings(report)):
            note(line)
    emit_document(report,ensure_ascii=False)
    return report['exit_code']


def _observe_last_process(attempt):
    try:
        desc,_=controls.resolve(attempt.root)
        path=attempt.root/desc['label']/'process.json'
        if not path.exists():return
        result=controls.read(path);attempt.process(result)
        attempt.record['last_process']=result
        if desc['kind']=='agent' and result.get('started'):
            attempt.record['invocation']['status']='invalid'
    except (OSError,ValueError,controls.ControlError):pass


def require_started_agent(result, invocation, label):
    if not result.get('launch_failure'):
        return
    # A refused continuation still belongs to a stage whose earlier segment ran.
    if not any(segment['process'].get('started') for segment in result.get('segments', [])):
        invocation['attempted_stages'] -= 1
    invocation['status'] = 'invalid' if invocation['attempted_stages'] else 'not_started'
    require_started_container(result, 'agent', label)


@contextlib.contextmanager
def _without_expanded_secrets(record, unknown=()):
    """The record names the endpoint before its key is resolved. When a template turns out to hold a secret, the
    endpoint leaves the record again before anything is written; so it does when a failure leaves that open for
    the templates `unknown`."""
    try:
        yield
    except Exception as exc:
        if unknown or isinstance(exc, LabError) and exc.reason == 'invalid-endpoint':
            record.pop('endpoint', None)
        raise


def _execute_suite(args,attempt,smoke=False):
    if getattr(args,'compiled_plan',None):
        import application_dispatch
        if smoke:raise LabError('Compiled application plans require the run command', 'invalid-arguments')
        return application_dispatch.execute(args,attempt,sys.modules[__name__])
    runroot=attempt.root;summary=attempt.record
    summary['event_contract']=args.event_contract
    profile=profile_for_run(args)
    args.frozen_agent_profile=agent_profiles.freeze(profile,runroot/'agent-profile')
    summary['agent_profile']={'id':profile['id'],'kind':profile['kind'],'sha256':agent_profiles.identity(profile),'requested':profile,'loading':'unverified'}
    summary['infrastructure']['phase']='endpoint'
    indexed=getattr(args,'_indexed_session',None)
    endpoint = copy.deepcopy(indexed.original) if indexed else endpoint_for_run(args)
    summary['reply_cap_source']=('inference-binding' if indexed else
                                 'endpoint-file' if getattr(args,'endpoint',None) else 'saved-environment')
    upstream_endpoint=copy.deepcopy(endpoint)
    preflight_arguments=['preflight'];preflight_timeout=150
    if indexed:
        import indexed_contract
        endpoint=indexed.endpoint();preflight=indexed_contract.preflight(indexed.binding['configuration']['request_limits'])
        preflight_arguments+=['--request-timeout',str(preflight['request_timeout_seconds'])];preflight_timeout=preflight['container_timeout_seconds']
        summary['inference_admission']={'contract':indexed_contract.EXECUTION,'max_inflight':1,'preflight':preflight,'upstream_keys_excluded':True,'contract_sha256':provenance.digest(indexed.contract),'bindings_sha256':provenance.digest(indexed.bindings)}
    if getattr(args,'_parallel_session',None) and not indexed:
        endpoint=args._parallel_session.endpoint(endpoint)
        import experiments
        contract=experiments.read_json(Path(args._experiment_root)/'experiment.json')['concurrency']
        import parallel_contract
        preflight=parallel_contract.preflight_limits(contract)
        preflight_arguments+=['--request-timeout',str(preflight['request_timeout_seconds'])]
        preflight_timeout=preflight['container_timeout_seconds']
        summary['inference_admission']={'contract_sha256':provenance.digest(contract),'max_inflight':1,
            'upstream_configuration_sha256':provenance.digest({k:v for k,v in upstream_endpoint.items() if k!='api_key_env'}),
            'routes':{k:endpoint[k] for k in ('base_url','host_base_url')},'preflight':preflight,
            'scope':'Cooperating gateway requests only; unrelated server clients excluded'}
    summary['endpoint']={k:v for k,v in endpoint.items() if k not in ('base_url','host_base_url')}
    summary['endpoint']['routes']={name:{'url':endpoint.get(name,endpoint['base_url']),'digest':hashlib.sha256(endpoint.get(name,endpoint['base_url']).encode()).hexdigest()} for name in ('base_url','host_base_url')}
    summary['infrastructure']['phase']='secret'
    with _without_expanded_secrets(summary):
        secret = endpoint_secret(endpoint, args)
    secret_store.remember_secrets([secret])
    # Admit every reference before image probes, setup or any worker dispatch.
    project = checked_path(Path(args.project)) if args.project else None
    admitted_plan = None
    stage_credentials = {}
    if not smoke and project is not None and args.plan:
        planpath, raw = getattr(args, '_loaded_plan', None) or read_input(load_plan, 'invalid-plan', args.plan)
        admitted_plan = plan_for_run(args, raw, planpath.parent, profile, external_bindings=bool(indexed and getattr(args,'_indexed_bindings',None)))
        overrides = budget_overrides(args, admitted_plan)
        if overrides: summary['budget_overrides'] = overrides
        secret_store_outside(project, args)
        if indexed:stage_credentials=indexed.credentials
        elif getattr(args,'_parallel_session',None):
            from parallel_dispatch import private_credentials
            stage_credentials=private_credentials(admitted_plan,args._parallel_session.bootstrap.get('credentials',{}))
        else:
            with _without_expanded_secrets(summary, getattr(args, '_endpoint_templates', None)):
                stage_credentials = application_credentials.resolve(admitted_plan, endpoint, secret,
                    getattr(args, 'secrets_dir', None) or secret_store.default_store(), project, runroot, args.in_place,
                    forbidden_roots=[ROOT, getattr(args, '_experiment_root', None)])
    redaction_secrets = [value for assigned in stage_credentials.values() for value in assigned.values()]
    with _without_expanded_secrets(summary):
        input_rules.refuse_expanded_secrets(getattr(args, '_endpoint_templates', None), redaction_secrets)
    if indexed:redaction_secrets+=indexed.redaction
    secret_store.remember_secrets(redaction_secrets)
    summary['infrastructure']['phase']='host'
    summary['host'] = require_host(args)
    require_platform_features(args, required_features(args, admitted_plan))
    summary['network']=egress.admit(sys.modules[__name__],args,endpoint,admitted_plan)
    args.frozen_browser_security = browser_security.freeze(args, runroot / 'browser-security')
    summary['browser_security'] = args.frozen_browser_security

    def observe_runtime():
        summary['infrastructure']['phase']='image'
        image = probe_image(args, args.image);summary['image']=image
        args.release_contract = admit_image(image)
        args.observed_pi_version = args.release_contract['release']
        summary['release_contract'] = args.release_contract
        require_event_contract(args.event_contract, args.observed_pi_version)
        summary['reasoning']=model_receipt(endpoint,args.observed_pi_version)
        require_profile_admitted(profile, args.observed_pi_version)
        if indexed:
            for binding in indexed.bindings.values():pi_contract.model_configuration(binding['configuration']['endpoint'],args.observed_pi_version)
        summary['provenance']=provenance.execution(upstream_endpoint,image,ROOT)
        attempt.persist()
        return image

    proof_workspace = not args.in_place and any('max_tool_calls' in task for task in (admitted_plan or {}).get('agents', []))
    if not proof_workspace:
        image = observe_runtime()
    if project is not None:require_project_directory(project)
    secret_store_outside(project, args)
    summary['infrastructure']['phase']='plan'
    attempt.persist()
    note(f'Run evidence: {runroot}')
    try:
        if smoke:
            workspace = runroot / 'workspace'
            workspace.mkdir()
            challenge = {'nonce': uuid.uuid4().hex, 'a': int(uuid.uuid4().hex[:6], 16),
                         'b': int(uuid.uuid4().hex[:6], 16)}
            save(runroot / 'challenge.json', challenge)
            plan = validate_plan({'schema': 1, 'name': 'real-agent-smoke', 'agents': [{
                'name': 'smoke-agent', 'tools': ['read', 'write', 'bash'],
                'require_tools': ['read', 'write', 'bash'], 'max_turns': 10, 'timeout_seconds': 600,
                'prompt': 'This is a real tool-use acceptance test. First use the read tool to read '
                          '/opt/pi-control/challenge.json. Then use the write tool to create '
                          '/workspace/agent-proof.json with exactly two JSON keys: nonce copied from '
                          'the challenge, and sum equal to a+b. Next use the bash tool to run Python '
                          'and verify that file against /opt/pi-control/challenge.json, using assertions. '
                          'Print AGENT_PROOF_OK on success. Do not merely describe these actions. '
                          'Finish with a short factual result.'}],
                'checks': [{'name': 'independent-proof',
                            'argv': ['python3', '/opt/pi-lab/verify-smoke.py']}], 'protected_paths': []}, ROOT)
            summary['workspace_mode'] = 'new-smoke-workspace'
        else:
            if project is None or not args.plan:
                raise LabError('run needs --project and --plan', 'invalid-arguments')
            plan = admitted_plan
            if args.in_place:
                # Admission covers the complete writable mount; tree_hashes()
                # remains a filtered change inventory, not a safety scanner.
                check_in_place_tree(project)
                workspace = project
                summary['workspace_mode'] = 'IN_PLACE_ORIGINAL_FILES'
            else:
                workspace = runroot / 'workspace'
                includes = list(getattr(args, 'include', None) or [])
                report = {}
                # A credential-bearing or indexed snapshot is inspected for secret values, and that scan
                # accepts no link: those runs keep skipping links.
                copied = snapshot(project, workspace, args.exclude, args.max_project_mb, include=includes,
                                  links=not (stage_credentials or indexed), report=report)
                report_copy(copied, report, includes, summary)
                summary['workspace_mode'] = 'isolated-copy'
        plan=agent_profiles.apply(plan,profile)
        if stage_credentials or indexed:
            values = [value for assigned in stage_credentials.values() for value in assigned.values()]
            redactor = application_credentials.Redactor([secret, *values,*redaction_secrets])
            if redactor.contains(json.dumps(plan, ensure_ascii=False).encode()) or not application_credentials.workspace_inspected_clean(workspace, redactor):
                shutil.rmtree(workspace)
                raise LabError('Credential-bearing or uninspectable plan/snapshot; no worker dispatched', 'application-credentials')
        if proof_workspace:
            from application_owner_cleanup import check_initial_workspace
            check_initial_workspace(workspace)
            image = observe_runtime()
            summary['infrastructure']['phase']='plan'
        summary['provenance']['agent_profile']={'id':profile['id'],'sha256':agent_profiles.identity(profile),'assets':{a['target']:a['sha256'] for a in profile['assets']}}
        check_project_contract(workspace, plan)
        save(runroot / 'plan.json', plan)
        native_required=[task['name'] for task in plan['agents'] if 'max_tool_calls' in task]
        if native_required:
            import native_budget_reporting
            summary['native_tool_budgets']=native_budget_reporting.record_projection(summary,
                stage_names=[task['name'] for task in plan['agents']],required_stages=native_required)
        scorer_receipts={}
        for index,check in enumerate(plan['checks']):
            if check.get('scorer'):
                parent=runroot/'scorers';parent.mkdir(exist_ok=True)
                scorer_receipts[index]=scoring.freeze(check['scorer'],parent/str(index),scorer_contents(args,index,check['scorer']))
                save(parent/(str(index)+'.json'),scorer_receipts[index])
        summary['workspace'] = str(workspace)
        started_ns = time.time_ns()
        omitted_before = []
        before = tree_hashes(workspace, omitted=omitted_before)
        save(runroot / 'files-before.json', before)
        summary['provenance'].update(snapshot_sha256=provenance.digest(before),
            source_sha256=provenance.digest(project_hashes(project)) if project else None,
            plan_sha256=provenance.digest(plan),scorers={str(k):v for k,v in scorer_receipts.items()})
        summary['provenance']['source_scope']='included project tree (runner exclusions apply); symlinks recorded without following'
        attempt.persist()
        added = [] if args.in_place else record_protected_links(runroot, workspace, plan['protected_paths'], summary)
        summary['protected_inputs']['link_targets'] = added
        expected_protected = protected_before(workspace, plan['protected_paths'], added)
        save(runroot / 'protected-before.json', expected_protected)
        require_stage_networking(plan, args)
        summary['infrastructure']['phase']='preflight'
        endpoint=egress.begin(sys.modules[__name__],args,image,runroot,endpoint,summary['network'])
        boundary_result = run_stage(args, image['id'], runroot, workspace, 'boundary', ['boundary'], network='none', redaction_secrets=redaction_secrets)
        attempt.process(boundary_result)
        require_started_container(boundary_result, 'preflight', 'boundary')
        if boundary_result['exit_code'] or boundary_result.get('cleanup_confirmed') is not True:
            raise LabError('Filesystem isolation probe failed; inspect boundary/stderr.log', 'isolation-probe-failed')
        api = run_stage(args, image['id'], runroot, workspace, 'preflight', preflight_arguments,
                        endpoint=endpoint, secret=secret, timeout=preflight_timeout, redaction_secrets=redaction_secrets)
        attempt.process(api)
        require_started_container(api, 'preflight', 'preflight')
        if api['exit_code'] or api.get('cleanup_confirmed') is not True:
            raise preflight_error(args, runroot, 'preflight', endpoint,
                                  'Model endpoint preflight failed; inspect preflight/stderr.log. No fallback used.')
        if args.profile == 'browser':
            browser_result = run_stage(args, image['id'], runroot, workspace, 'browser',
                                      ['browser'] + (['--webgl'] if args.software_webgl else []), network='none', redaction_secrets=redaction_secrets)
            attempt.process(browser_result)
            require_started_container(browser_result, 'preflight', 'browser')
            if browser_result['exit_code'] or browser_result.get('cleanup_confirmed') is not True:
                raise LabError('Real Chromium smoke failed. Inspect browser/stderr.log; do not auto-disable its sandbox.', 'browser-probe-failed')
        summary['infrastructure']['phase']='setup'
        for i, t in enumerate(plan['setup']):
            label = f'setup-{i+1}-{t["name"]}'
            r = run_stage(args, image['id'], runroot, workspace, label, ['check'], task=t,
                          network=args.network if t['network'] == 'inherit' else 'none', timeout=t['timeout_seconds'], redaction_secrets=redaction_secrets)
            attempt.process(r)
            require_started_container(r, 'setup', label)
            if r['exit_code'] or r.get('cleanup_confirmed') is not True:
                raise LabError(f'Setup command failed: {label}', 'setup-failed')
        summary['infrastructure'].update(status='ready',phase='agents')
        any_recovered = False
        for i, task in enumerate(plan['agents']):
            if indexed:endpoint,secret=indexed.stage(task['name'],args)
            if indexed:pi_contract.model_configuration(endpoint,args.observed_pi_version)
            if indexed and i>0:
                import indexed_contract
                limits=indexed_contract.preflight(indexed.binding['configuration']['request_limits'])
                preflight=run_stage(args,image['id'],runroot,workspace,'preflight-'+str(i+1),
                    ['preflight','--request-timeout',str(limits['request_timeout_seconds'])],endpoint=endpoint,secret=secret,
                    timeout=limits['container_timeout_seconds'],redaction_secrets=redaction_secrets)
                attempt.process(preflight)
                require_started_container(preflight, 'preflight', 'preflight-'+str(i+1))
                if preflight['exit_code'] or preflight.get('cleanup_confirmed') is not True:
                    raise preflight_error(args,runroot,'preflight-'+str(i+1),endpoint,'Indexed stage preflight failed')
            if indexed:
                pi_contract.model_configuration(endpoint,args.observed_pi_version)
            label = f'agent-{i+1}-{task["name"]}'
            summary['invocation']['attempted_stages']+=1
            summary['invocation']['status']='invalid'
            attempt.persist()
            r = run_stage(args, image['id'], runroot, workspace, label, ['agent'], task=task,
                          endpoint=endpoint, secret=secret, access=task['access'], timeout=task['timeout_seconds'] + 30,
                          application_secrets=stage_credentials.get(task['name']), redaction_secrets=redaction_secrets)
            require_started_agent(r, summary['invocation'], label)
            attempt.cause(r.get('termination_reason','completed' if r['exit_code']==0 else 'process_error'),r['exit_code'])
            if not r.get('cleanup_confirmed',False):attempt.cause('cleanup_error')
            version=re.search(r'\b(\d+\.\d+\.\d+)\b',image.get('capabilities',{}).get('pi',''))
            evidence = r.get('evidence') or analyze(runroot / label / 'stdout.jsonl', endpoint['model'], task['require_tools'], r['exit_code'], args.event_contract,
                               release=version.group(1) if version else None, provider_retries=endpoint.get('transient_retries',0),
                               requested_reply_cap=endpoint.get('max_tokens'))
            if not r.get('evidence') and (evidence.get('empty_final_reply') or 'length' in evidence.get('unsuccessful_messages',[])):
                r['evidence']={key:evidence[key] for key in ('unsuccessful_messages','length_stop_output_tokens',
                                                             'requested_reply_cap','empty_final_reply') if key in evidence}
            save(runroot / label / 'evidence.json', evidence)
            (runroot / label / 'final.txt').write_text(evidence['final_text'], encoding='utf-8', errors='backslashreplace')
            observations=[{'segment_id':s['segment_id'],**s['evidence'].get('agent_profile',{})} for s in r.get('segments',[])]
            summary['agent_profile'].setdefault('observed_stages',[]).append({'name':task['name'],'segments':observations})
            if observations and all(s.get('loading')=='observed' for row in summary['agent_profile']['observed_stages'] for s in row['segments']):summary['agent_profile']['loading']='observed'
            retried = evidence.get('provider_retries', 0)
            retried = retried.get('attempts', 0) if isinstance(retried, dict) else retried
            summary['agents'].append({'name': task['name'], 'logs': label, 'process': r,
                                      'invocation_verified': evidence['agent_invocation_verified'], 'errors': evidence['errors'],
                                      **({'inference_binding':copy.deepcopy(args._indexed_binding)} if indexed else {}),
                                      **({'provider_retries': retried} if endpoint.get('transient_retries') else {})})
            if native_required:
                summary['native_tool_budgets']=native_budget_reporting.record_projection(summary,
                    stage_names=[stage['name'] for stage in plan['agents']],required_stages=native_required)
            save(runroot / 'summary.json', summary)
            stage_status = evidence.get('invocation_status', 'verified' if evidence['agent_invocation_verified'] else 'invalid')
            any_recovered = any_recovered or stage_status == 'recovered'
            complete = evidence.get('completion_verified', evidence['agent_invocation_verified'])
            if i + 1 == len(plan['agents']):
                summary['invocation']['status'] = 'recovered' if complete and any_recovered else stage_status
            if not complete or r.get('cleanup_confirmed') is not True:
                summary['scoring'].update(status='skipped',reason='invocation_failed')
                break
        summary['measurement']={'usage':combine_usage([row['process'].get('usage',summarize_usage([])) for row in summary['agents']]),
            'agent_process_seconds':sum(row['process'].get('timing',{}).get('stage_end_to_end_seconds',row['process'].get('elapsed_seconds',0)) for row in summary['agents']),
            'inference_seconds':None,'inference_timing_status':'not_exposed'}
        score_artifacts(args,attempt,plan,image,workspace,scorer_receipts,redaction_secrets=redaction_secrets)
        safe=all(row['process'].get('cleanup_confirmed') is True for row in summary['agents'])
        if safe:
            omitted_after = []
            after = tree_hashes(workspace, omitted=omitted_after)
            save(runroot / 'files-after.json', after)
            changed = {p: {'before': before.get(p), 'after': after.get(p)}
                       for p in sorted(before.keys() | after.keys()) if before.get(p) != after.get(p)}
            save(runroot / 'changes.json', changed)
            summary['changes'] = change_record(before, after, omitted_before, omitted_after, workspace,
                                               bool(getattr(args, 'in_place', False)), started_ns)
            note(change_line(summary['changes']))
        summary['assistance']=controls.assistance(runroot)
        # Terminal status is derived only by the sealed outcome finalizer.
        summary['scope'] = 'Only the supplied plan and checks; not proof of general model or product correctness.'
    except KeyboardInterrupt:
        raise
    except Exception:
        raise
    finally:
        try:egress.finish(sys.modules[__name__],args,summary.get('network'))
        finally:attempt.persist()


def score_artifacts(args,attempt,plan,image,workspace,receipts,post_cancel=False,redaction_secrets=()):
    """Score the stopped workspace, then drop the frozen copy it made (--keep-score-copies keeps it).

    The copy of one check goes as soon as that check's container is confirmed gone; a failure to remove
    anything is noted and never changes how the run ends."""
    try:
        return _score_artifacts(args,attempt,plan,image,workspace,receipts,post_cancel,redaction_secrets)
    finally:
        run_store.drop_score_copy(args,attempt,'score-workspace',note)


def _score_artifacts(args,attempt,plan,image,workspace,receipts,post_cancel,redaction_secrets):
    summary=attempt.record;runroot=attempt.root
    def skipped(reason,start=0):
        rows=[{'schema':1,'scorer_id':t.get('scorer',{}).get('id','command-only'),
               'status':'skipped','reason':reason,'task_status':'unknown','score':None,'test_counts':None,'assertions':None}
              for t in plan['checks'][start:]]
        return rows
    if summary['invocation']['attempted_stages']==0:
        summary['scoring'].update(status='skipped',reason='agent_not_started',results=skipped('agent_not_started'));return
    processes=[r['process'] for r in summary['agents']]
    if not processes and summary.get('last_process'):processes=[summary['last_process']]
    reason=None
    if not processes or any(r.get('cleanup_confirmed') is not True for r in processes):reason='cleanup_unconfirmed'
    elif not workspace.is_dir() or workspace.is_symlink():reason='workspace_missing'
    elif summary['termination']['reason']=='cancelled' and not post_cancel:reason='user_cancelled'
    if reason:
        summary['scoring'].update(status='skipped',reason=reason,results=skipped(reason));return
    expected=read_protected_record(runroot/'protected-before.json')
    protected=effective_protected(runroot,plan['protected_paths'])
    passages=protected_passages(runroot)
    current=protected_hashes(workspace,protected,record_unreadable=True,passages=passages)
    size=record_size(current)
    unchanged=current==expected and size<=controls.RECORD_LIMIT
    summary['protected_paths_unchanged']=unchanged
    summary['protected_inputs']['status']='unchanged' if unchanged else 'changed'
    if size>controls.RECORD_LIMIT:
        current={PROTECTED_SCHEMA: PROTECTED_ENTRY_SCHEMA, PROTECTED_OVERFLOW: size}
    save(runroot/'protected-after.json',current)
    frozen=runroot/'score-workspace'
    try:snapshot(workspace,frozen,[],args.max_project_mb,score_copy=True,include=getattr(args,'include',None))
    except (OSError,LabError):
        summary['scoring'].update(status='skipped',reason='workspace_snapshot_failed',results=skipped('workspace_snapshot_failed'));return
    summary['scoring']={'status':'running','reason':None,'results':[]}
    results=[]
    for index,check in enumerate(plan['checks']):
        label=f'check-{index+1}-{check["name"]}'
        # Every verifier sees the same stopped artifact snapshot in its own copy.
        copy_root=runroot/('score-subject-'+str(index))
        try:
            snapshot(frozen,copy_root,[],args.max_project_mb,score_copy=True,include=getattr(args,'include',None))
            protected_before=protected_hashes(copy_root,protected,record_unreadable=True,passages=passages)
            subject=copy_root/check.get('cwd','.')
            runnable=subject.resolve().is_relative_to(copy_root.resolve()) and subject.resolve().is_dir()
        except BaseException:
            # Interrupted or failed while the copy was made: no container was started for it.
            run_store.drop_score_copy(args,attempt,copy_root.name,note)
            raise
        if not runnable:
            # The agent removed or replaced the directory the check runs in: record the check as failed
            # and run the others. Nothing was started, so there is nothing to clean up.
            (runroot/label).mkdir(exist_ok=True)
            result=scoring.blank(check.get('scorer'),receipts.get(index))
            result.update(reason='check-target-missing',command_sha256=hashlib.sha256(json.dumps(check['argv']).encode()).hexdigest(),
                          post_cancellation=post_cancel)
            process={'exit_code':2,'cleanup_confirmed':True,'not_started':'check-target-missing'}
            save(runroot/label/'score.json',result);results.append(result)
            summary['checks'].append({'name':check['name'],'logs':label,'process':process,'scorer':result})
            summary['scoring']['results']=list(results);attempt.persist()
            run_store.drop_score_copy(args,attempt,copy_root.name,note)
            continue
        try:
            process=run_stage(args,image['id'],runroot,copy_root,label,['check'],task=check,
                              network=args.network if check['network']=='inherit' else 'none',
                              timeout=check['timeout_seconds'],access='ro' if check.get('scorer') else 'rw',
                              scorer_assets=receipts.get(index),redaction_secrets=redaction_secrets)
        except KeyboardInterrupt:
            result={'schema':1,'scorer_id':check.get('scorer',{}).get('id','command-only'),'status':'cancelled',
                    'reason':'user_cancelled','task_status':'unknown','score':None,'test_counts':None,'assertions':None}
            results.append(result);results.extend(skipped('user_cancelled',index+1))
            summary['scoring'].update(status='cancelled',reason='user_cancelled',results=results)
            save(runroot/label/'score.json',result)
            # The stage records its own cleanup when it is interrupted: a confirmed one frees the copy.
            try:observed=controls.read(runroot/label/'process.json')
            except (OSError,ValueError,controls.ControlError):observed={}
            if isinstance(observed,dict) and observed.get('cleanup_confirmed') is True:run_store.drop_score_copy(args,attempt,copy_root.name,note)
            else:run_store.keep_score_copy(attempt,copy_root.name,'cancelled-cleanup-unconfirmed')
            raise
        except (OSError,LabError,controls.ControlError):
            # A launch/cleanup exception cannot authorize another runtime stage.
            process={'exit_code':2,'cleanup_confirmed':False}
        if process.get('launch_failure'):
            result = scoring.blank(check.get('scorer'), receipts.get(index))
            result['reason'] = process['launch_failure']
        else:
            output=(runroot/label/'stdout.jsonl').read_text(errors='replace') if (runroot/label/'stdout.jsonl').exists() else ''
            result=scoring.evaluate(check.get('scorer'),receipts.get(index),process,output,summary['run_id'],summary['attempt_id'])
            if process.get('cleanup_confirmed') is True and protected_hashes(copy_root,protected,record_unreadable=True,passages=passages)!=protected_before:
                result.update(status='error',reason='acceptance_inputs_changed',task_status='unknown',score=None,test_counts=None)
        result['command_sha256']=hashlib.sha256(json.dumps(check['argv']).encode()).hexdigest()
        result['post_cancellation']=post_cancel
        save(runroot/label/'score.json',result);results.append(result)
        summary['checks'].append({'name':check['name'],'logs':label,'process':process,'scorer':result})
        summary['scoring']['results']=list(results);attempt.persist()
        # Only a confirmed cleanup frees the copy: until then a container may still hold it.
        if process.get('cleanup_confirmed') is True:run_store.drop_score_copy(args,attempt,copy_root.name,note)
        else:run_store.keep_score_copy(attempt,copy_root.name,'cleanup-unconfirmed')
        if process.get('launch_failure'):
            summary['scoring']['results'].extend(skipped(process['launch_failure'], index+1))
            require_started_container(process, 'check', label)
        if process.get('cleanup_confirmed') is not True:
            results.extend(skipped('cleanup_unconfirmed',index+1));break
    summary['scoring'],summary['task_result']=scoring.aggregate(results)


def worker_error_line(runroot: Path, label: str) -> str:
    """The first failure line that the worker of a stage reported, or ''."""
    path = runroot / label / 'stderr.log'
    lines = path.read_text(errors='replace').splitlines() if path.exists() else []
    return next((line for line in lines if line.startswith('PI_LAB_ERROR: ')), '').removeprefix('PI_LAB_ERROR: ')


def redirect_line(runroot: Path, label: str) -> str:
    """What a preflight stage reported about a redirect of the model endpoint, or ''."""
    first = worker_error_line(runroot, label)
    return printable(first.removeprefix(no_redirects.MARK))[:400] if first.startswith(no_redirects.MARK) else ''


# What the worker of a preflight stage reports, by the start of its line. An HTTP status and a redirect are read apart.
PREFLIGHT_LINES = (('Cannot reach API from the Pi container', 'endpoint-unreachable'),
                   ('Exact model ID not present in /models', 'model-not-found'),
                   ('Chat endpoint returned no choices', 'chat-failed'),
                   ('Configured context ', 'context-too-small'))
PREFLIGHT_REASONS = ('endpoint-redirected', 'endpoint-auth-failed', 'endpoint-error', 'preflight-failed',
                     *(code for _, code in PREFLIGHT_LINES))


def preflight_error(args, runroot: Path, label: str, endpoint: dict, message: str) -> LabError:
    """The failure of a preflight stage, the same for `run`, `smoke` and `preflight`.

    Its code is read from the line that the worker reported. Code and remedy hold nothing that the server sent."""
    redirected = redirect_line(runroot, label)
    if redirected:
        return LabError(f'The model endpoint was not used: {redirected}', 'endpoint-redirected',
                        remedy('endpoint-redirected'))
    line = worker_error_line(runroot, label)
    status = re.match(r'HTTP (\d{3}) from /', line)
    if status:
        reason = 'endpoint-auth-failed' if status.group(1) in ('401', '403') else 'endpoint-error'
    else:
        reason = next((code for start, code in PREFLIGHT_LINES if line.startswith(start)), 'preflight-failed')
    # The relay's own count, not the container's words: a server that answered keeps its own reason.
    if getattr(args, '_egress_upstream_failed', False) and reason in ('preflight-failed', 'endpoint-unreachable'):
        return LabError('Model endpoint preflight failed: the relay of endpoint-only mode could not reach the model server, or '
                        'the connection to it broke; inspect egress/relay.log. No fallback used.', 'endpoint-unreachable',
                        egress.UPSTREAM_REMEDY + cli_defaults.mapping_hint(args, endpoint))
    text = remedy(reason, name=endpoint.get('api_key_env')) if reason == 'endpoint-auth-failed' else remedy(reason)
    if reason == 'endpoint-unreachable':
        text += cli_defaults.mapping_hint(args, endpoint)
    return LabError(message, reason, text)


def preflight_only(args):
    indexed=getattr(args,'_indexed_session',None)
    c = indexed.endpoint() if indexed else endpoint_for_run(args)
    key = endpoint_secret(c, args)
    host = require_host(args)
    network = egress.admit(sys.modules[__name__], args, c)
    image = probe_image(args, args.image)
    args.release_contract = admit_image(image)
    args.observed_pi_version = args.release_contract['release']
    try: pi_contract.model_configuration(c, args.observed_pi_version)
    except ValueError as exc: raise LabError(str(exc), 'unsupported-pi-settings') from exc
    parent = checked_path(Path(args.results_dir))
    parent.mkdir(parents=True, exist_ok=True)
    runroot = parent / ('preflight-' + uuid.uuid4().hex[:12])
    runroot.mkdir(mode=0o700)
    workspace = runroot / 'workspace'
    workspace.mkdir()
    # The stage container's run label must equal the identity its stage records.
    args._attempt_identity = {'run_id': str(uuid.uuid4()), 'attempt_id': str(uuid.uuid4())}
    save(runroot / 'identity.json', {'schema': 2, **args._attempt_identity})
    operation=['preflight','--chat'];timeout=160
    if indexed:
        import indexed_contract
        limits=indexed_contract.preflight(indexed.binding['configuration']['request_limits'])
        operation+=['--request-timeout',str(limits['request_timeout_seconds'])];timeout=limits['container_timeout_seconds']
    try:
        result = run_stage(args, image['id'], runroot, workspace, 'preflight', operation,
                           endpoint=egress.begin(sys.modules[__name__], args, image, runroot, c, network),
                           secret=key, timeout=timeout,redaction_secrets=indexed.redaction if indexed else ())
    finally:
        egress.finish(sys.modules[__name__], args, network)
    report = {'schema': 1, 'document_type': 'preflight_report', 'run_dir': str(runroot), 'host': host, 'image': image,
              'endpoint': c, 'network': network,
              'key_source': getattr(args, 'secret_source', ''), 'process': result,
              **({'cli_defaults': args._cli_defaults} if getattr(args, '_cli_defaults', None) else {})}
    if 'redaction' in result:
        report['redaction'] = result['redaction']
    failure = None
    if result['exit_code'] or result.get('launch_failure'):
        tail = (runroot / 'preflight' / 'stderr.log').read_text(errors='replace')[-2000:] if (runroot / 'preflight' / 'stderr.log').exists() else ''
        report['stderr_tail'] = tail
        failure = (ContainerStartError(result, 'preflight', 'preflight') if result.get('launch_failure') else
                   preflight_error(args, runroot, 'preflight', c,
                                   'Model endpoint preflight failed; inspect preflight/stderr.log. No fallback used.'))
        report.update(reason=failure.reason, remedy=failure.remedy)
        if isinstance(failure, ContainerStartError):
            report.update(phase=failure.phase, stage=failure.stage)
    save(runroot / 'summary.json', report)
    emit_document(report)
    # Not for the preflight that an indexed health check runs inside another command.
    if failure and json_output() and OUTPUT['op'] == 'preflight':
        emit_failure(failure, phase='preflight')
    return 2 if failure else 0


def find_run_dir(args, *, for_control=False) -> Path:
    run = getattr(args, 'run', None)
    if for_control and run == '':
        raise LabError('Pass a nonempty run directory with --run', 'run-not-found')
    if run:
        if for_control:
            # Check the supplied path before normalization can discard any components.
            os.stat(os.path.expanduser(run))
        return checked_path(Path(run))
    results_dir = args.results_dir
    if for_control:
        if results_dir == '':
            raise LabError('Pass a nonempty directory with --results-dir', 'run-not-found')
        # Open the supplied directory before resolving it or following latest.
        os.close(os.open(os.path.join(os.path.expanduser(results_dir), '.'), os.O_RDONLY | os.O_DIRECTORY))
    results = checked_path(Path(results_dir))
    try:
        try:
            return (results / 'latest').resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError, RuntimeError):  # no link, a link to nothing, or (before 3.13) a loop
            pass
        except OSError as exc:
            if exc.errno != errno.ELOOP:  # a link loop is not a run either; anything else is the folder that cannot be read
                raise
        # A hidden name is never a run: `runs prune` gives one to a run that it is removing.
        with os.scandir(results) as entries:
            runs = sorted([Path(entry.path) for entry in entries
                           if entry.name != 'latest' and not entry.name.startswith('.') and entry.is_dir()],
                          key=lambda p: p.stat().st_mtime)
    except (FileNotFoundError, NotADirectoryError) as exc:
        if for_control and isinstance(exc, NotADirectoryError):
            raise
        runs = []
    except OSError as exc:  # not "no runs": the folder is there and cannot be looked at
        if for_control:
            raise
        raise LabError(f'The results directory cannot be read: {results}: {exc.strerror or type(exc).__name__}', 'run-not-found',
                       'Give yourself access to the results directory: chmod u+rwx ' + shell_quote(results)
                       + ', or pass --results-dir with the directory that holds runs.') from None
    if runs:
        return runs[-1]
    raise LabError(f'No runs found in {results}', 'run-not-found')


def stage_channels(runroot: Path, stage_label: str) -> tuple[Path, Path]:
    try:
        desc, _ = controls.resolve(runroot, stage_label)
        return Path(desc['inbox']), Path(desc['outbox'])
    except (OSError, ValueError, controls.ControlError):
        # Inspection only; never use this legacy path for mutation.
        return runroot / 'controls' / stage_label / 'inbox', runroot / 'controls' / stage_label / 'outbox'


def control_run_dir(args):
    """Select a run directory before creating an intervention record."""
    try:
        runroot = find_run_dir(args, for_control=True)
        mode = runroot.stat().st_mode
    except FileNotFoundError as exc:
        raise LabError('No run directory at that path: pass the run directory that `run` printed', 'run-not-found') from exc
    except LabError:
        raise
    except (OSError, RuntimeError) as exc:
        raise LabError(f'Cannot access the run target: {exc}', 'invalid-stage-control') from exc
    if not stat.S_ISDIR(mode):
        raise LabError(f'Run target is not a directory: {runroot}', 'invalid-stage-control')
    return runroot


def budget_warnings(heartbeat: dict, threshold: float = 0.8) -> list[str]:
    """Advise the parent before a stage dies of exit 124 with almost-finished work."""
    pairs = [('turn', 'max_turns', 'turns', '--turns +10'),
             ('elapsed_seconds', 'timeout_seconds', 'wall time', '--timeout +600'),
             ('tokens', 'max_total_tokens', 'tokens', '--tokens +500000')]
    out = []
    if heartbeat.get('status') not in (None, 'running'):
        return out
    for used_key, max_key, label, flag in pairs:
        used, limit = heartbeat.get(used_key), heartbeat.get(max_key)
        if isinstance(used, (int, float)) and isinstance(limit, (int, float)) and limit > 0 and used / limit >= threshold:
            out.append(f'WARNING: {used / limit:.0%} of the {label} budget used. If progress is real, run: '
                       f'python3 "$SKILL_DIR/scripts/pi_lab.py" extend-budget {flag}')
    return out


# Five lines of a log are shown, each cut at 300 characters; the rest of a line that is longer is not read.
STDERR_TAIL_BYTES = 64 * 1024


def status_view(args) -> tuple[dict, list[str]]:
    """Read the run once. The text lines and the JSON view are both built from these values."""
    runroot = find_run_dir(args)
    summary_file = runroot / 'summary.json'
    summary = json.loads(summary_file.read_text()) if summary_file.exists() else {}
    unproven = summary.get('status') == 'PASS' and run_store.proof_missing(runroot)
    if unproven:  # the run is closing, or its runner ended before the proof: it is not complete, so no pass is shown
        summary = {**{key: value for key, value in summary.items() if key != 'verdict'}, 'status': 'RUNNING', 'sealed': False,
                   'exit_code': None}
    active_file = runroot / 'active_stage.json'
    active = json.loads(active_file.read_text()) if active_file.exists() else {}

    try:
        desc, state = controls.resolve(runroot, getattr(args, 'stage', None))
        active = {**desc, **state}
    except (OSError, ValueError, controls.ControlError):
        if getattr(args, 'stage', None):
            raise LabError('Unknown/ambiguous stage', 'invalid-stage-control')
        desc = None
    stage_label = active.get('label') or 'unknown'
    heartbeat = {}
    credential_stage = desc and (runroot / 'stages' / desc['stage_id'] / 'application-credentials.json').exists()
    if desc and not credential_stage:
        heartbeat = controls.observations(desc).get('heartbeat', {})

    run_cleanup = __import__('run_cleanup')
    labelled = run_cleanup.labelled_resources(runroot)
    gone = run_cleanup.supervisor_gone(runroot, summary)
    done = run_cleanup.nothing_left(runroot, summary, labelled) if gone else None
    cleanup = run_cleanup.cleanup_command(runroot.resolve(), default_lock_file()) if gone and not done else None
    verdict = summary.get('verdict') if isinstance(summary.get('verdict'), dict) and isinstance(summary['verdict'].get('outcome'), str) else None
    host_info = summary.get('host', {})
    view = {'schema': 1, 'run_id': summary.get('run_id'), 'run_dir': str(runroot),
            'status': summary.get('status', 'UNKNOWN'), 'started_at': summary.get('started_at', 'unknown'),
            'sealed': summary.get('sealed') is True, 'exit_code': summary.get('exit_code'),
            'verdict': verdict,
            'blocked': {'reason': summary['reason'], 'remedy': summary.get('remedy', '')} if summary.get('reason') else None,
            'host': {'native_platform': host_info.get('native_platform', 'unknown'),
                     'selected_platform': host_info.get('selected_platform', 'unknown')},
            'image': summary.get('image', {}).get('reference', 'unknown'),
            'active_stage': {'label': stage_label, 'status': active.get('status', 'running'),
                             'exit_code': active.get('exit_code', '-')},
            'labelled_resources': labelled, 'supervisor_gone': gone, 'cleanup_command': cleanup,
            'parent_budget': None, 'native_tool_budget': None, 'native_tool_budget_error': None, 'budget_commands': [],
            'telemetry': None, 'stderr_tail': []}
    out = []
    out.append("=== PI RUN STATUS ===")
    out.append(f"Run Directory: {printable(str(runroot))}")
    out.append(f"Overall Status: {summary.get('status', 'UNKNOWN')} (Started: {summary.get('started_at', 'unknown')})")
    out.extend(outcomes.verdict_lines(summary))
    replies = reply_diagnostics.findings(summary) if view['sealed'] else []
    if replies:
        view['reply_diagnostics'] = replies
        view['task_result'] = summary.get('task_result')
        out.extend(reply_diagnostics.text_lines(summary, replies))
    if unproven:
        out.append('Owner proof: not published, so the run is not complete. If nothing works on it any more, later runs under its '
                   f'lease are refused: see REGISTRY-RECOVERY.md, "{run_store.BLOCKED_LEASE}".')
    if gone:
        out.append('Supervisor: gone. This run will not continue.')
        if cleanup:
            out.append(f'Clean up: {printable_command(cleanup)}')
        elif done:
            out.append(f'Clean up: nothing is left for `cleanup` to do. {done}')
    if summary.get('reason'):
        out.append(f"Blocked Reason: {summary['reason']}")
        out.append(f"Remedy: {summary.get('remedy', '')}")
    out.append(f"Host Architecture: {host_info.get('native_platform', 'unknown')} (Selected: {host_info.get('selected_platform', 'unknown')})")
    out.append(f"Image: {printable(str(summary.get('image', {}).get('reference', 'unknown')))}")
    out.append(f"Active Stage: {printable(str(stage_label))} (Status: {active.get('status', 'running')}, Exit: {active.get('exit_code', '-')})")
    out.append(__import__('run_cleanup').labelled_line(labelled))
    if desc and (controls.budget_path(runroot,desc)).exists():
        budget=controls.read(controls.budget_path(runroot,desc))
        out.append(f"Parent Budget: revision {budget['revision']} ({budget['phase']}), effective {budget['effective_limits']}")
        view['parent_budget'] = {'revision': budget['revision'], 'phase': budget['phase'],
                                 'effective_limits': budget['effective_limits']}
        if 'max_tool_calls' in budget['original_limits']:
            try:
                import native_budget_controls
                task=controls.read(Path(desc['control'])/'task.json')
                native=native_budget_controls.public_snapshot(budget['native_tool_budget'], allowed_tools=task['tools'])
                counts=native['counts']
                out.append(f"Native Tool Budget (last parent observation): {native['phase']}; charged {counts['charged']} / {native['limits']['max_tool_calls']}; remaining {native['remaining_admissible_calls']}; blocked {counts['blocked']}; accounting {native['accounting']}")
                out.append('Native per-tool charged totals: '+json.dumps({name:values['charged'] for name,values in native['per_tool'].items()},sort_keys=True))
                view['native_tool_budget'] = {'phase': native['phase'], 'charged': counts['charged'],
                                              'max_tool_calls': native['limits']['max_tool_calls'],
                                              'remaining': native['remaining_admissible_calls'],
                                              'blocked': counts['blocked'], 'accounting': native['accounting'],
                                              'per_tool_charged': {name: values['charged'] for name, values in native['per_tool'].items()}}
            except (KeyError,ValueError,OSError):
                out.append('Native Tool Budget: accounting unavailable')
                view['native_tool_budget_error'] = 'accounting unavailable'
        for path in sorted((controls.budget_path(runroot,desc).parent/'budget-updates').glob('*.json'))[-3:]:
            update=controls.read(path)
            out.append(f"Budget command {update['id']}: {update['status']} (host authoritative; worker observation untrusted)")
            view['budget_commands'].append({'id': update['id'], 'status': update['status']})
    if heartbeat:
        out.append("--- Live Telemetry (reported by the child; untrusted) ---")
        out.append(f"Heartbeat Status: {printable(str(heartbeat.get('status', 'unknown')))}")
        turn = heartbeat.get('turn', 0)
        max_turns = heartbeat.get('max_turns', '?')
        out.append(f"Turns: {turn} / {max_turns}")
        tokens = heartbeat.get('tokens', 0)
        max_tokens = heartbeat.get('max_total_tokens', '?')
        out.append(f"Tokens: {tokens} / {max_tokens}")
        usage=heartbeat.get('usage',{}).get('categories',{})
        if usage:out.append('Reported usage: '+', '.join(f'{printable(name)}={value.get("reported") if value.get("reported") is not None else "unknown"}' for name,value in usage.items()))
        elapsed = heartbeat.get('elapsed_seconds', 0)
        timeout = heartbeat.get('timeout_seconds', '?')
        out.append(f"Elapsed: {elapsed}s / {timeout}s")
        out.append(f"Last Tool: {printable(heartbeat.get('last_tool') or 'none')}")
        if heartbeat.get('recent_tools'):
            out.append(f"Recent Tools: {', '.join(printable(str(x)[:100]) for x in heartbeat['recent_tools'][:5])}")
        out.append(f"Container Architecture: {printable(str(heartbeat.get('container_arch', 'unknown')))}")
        warnings = budget_warnings(heartbeat)
        out.extend(warnings)
        # Observed, from the child's own clock: never negative, and null when the stamp is missing or ahead of ours.
        stamp = heartbeat.get('timestamp')
        age = time.time() - stamp if type(stamp) in (int, float) and math.isfinite(stamp) else None
        view['telemetry'] = {'status': heartbeat.get('status', 'unknown'), 'turns': turn, 'max_turns': max_turns,
                             'heartbeat_age_seconds': round(age, 3) if age is not None and age >= 0 else None,
                             'tokens': tokens, 'max_total_tokens': max_tokens,
                             'reported_usage': {name: value.get('reported') for name, value in usage.items()},
                             'elapsed_seconds': elapsed, 'timeout_seconds': timeout,
                             'last_tool': heartbeat.get('last_tool') or None,
                             'recent_tools': [str(x)[:100] for x in heartbeat.get('recent_tools', [])[:5]],
                             'container_arch': heartbeat.get('container_arch', 'unknown'),
                             'warnings': warnings}

    # Tail the stage's real stderr log (stdout.jsonl holds large JSON events).
    fpath = Path(active.get('logs',runroot/stage_label)) / 'stderr.log'
    if fpath.exists() and fpath.stat().st_size > 0:
        with fpath.open('rb') as log:
            log.seek(max(0, fpath.stat().st_size - STDERR_TAIL_BYTES))
            lines = log.read().decode('utf-8', 'replace').splitlines()
        if lines:
            out.append(f"--- Tail of {printable(str(stage_label))}/stderr.log (last 5 lines) ---")
            out.extend(line[:300] for line in lines[-5:])
            view['stderr_tail'] = [line[:300] for line in lines[-5:]]
    out.append("=====================")
    return view, [printable_line(line) for line in out]


def print_status(view: dict, lines: list[str], args) -> None:
    if getattr(args, 'format', 'text') == 'json':
        print(json_text(view, ensure_ascii=False, indent=None if getattr(args, 'watch', False) else 2))
    else:
        print('\n'.join(lines))


def require_run_directory(args):
    """`status` needs a run directory. A path that is not one (a mistyped path, or a directory removed mid-watch)
    fails with exit code 2, rather than printing UNKNOWN or waiting for a seal that cannot come. A directory
    without a summary yet is shown, and watched."""
    if not find_run_dir(args).is_dir():
        raise LabError('No run directory at that path: pass the run directory that `run` printed', 'run-not-found')


def cmd_status(args):
    """Print the run's status; with --watch, print it on every poll until the run is sealed.

    The exit code of a watch is the sealed run's exit code, or 2 if the seal does not record one."""
    watch = getattr(args, 'watch', False)
    require_run_directory(args)
    view, lines = status_view(args)
    print_status(view, lines, args)
    while watch and not view['sealed']:
        time.sleep(args.interval)
        require_run_directory(args)
        view, lines = status_view(args)
        print_status(view, lines, args)
    if not watch:
        return 0
    return view['exit_code'] if type(view['exit_code']) is int else 2


def require_open_control_run(runroot):
    import run_cleanup
    lease=default_lock_file()
    ended=run_cleanup.sealed(runroot) or run_cleanup.abandoned(runroot)
    if run_store.proof_published(runroot,lease) or ended and run_store.proof_binds(runroot,lease) is not False:
        # The record of the request goes into the run directory, which later runs check when an owner proof covers it.
        # A live run with a helper has no proof yet and takes the command.
        raise LabError('The run has ended, so none of its stages takes a command', 'invalid-stage-control')


def resolve_control_stage(runroot, target):
    try:
        if target is None:
            active = controls.read(runroot / 'active_stage.json')
            if (not isinstance(active, dict) or type(active.get('schema')) is not int
                    or active['schema'] != controls.SCHEMA or not controls.valid_id(active.get('stage_id'))):
                raise ValueError('Malformed active stage identity')
            target = active['stage_id']
        desc, state = controls.resolve(runroot, target)
        if type(desc['schema']) is not int:
            raise ValueError('Malformed stage descriptor schema')
        if not all(controls.valid_id(desc[key]) for key in ('run_id', 'attempt_id', 'stage_id')):
            raise ValueError('Malformed stage identifiers')
        if desc['kind'] not in ('agent', 'check', 'probe', 'boundary', 'preflight', 'browser', 'gateway'):
            raise ValueError('Malformed stage kind')
        segment = desc['segment_id']
        if any(value is not None and not controls.valid_id(value)
               for value in (segment, state.get('segment_id'))):
            raise ValueError('Malformed segment identifier')
        if (type(state.get('schema')) is not int or state['schema'] != controls.SCHEMA
                or type(state.get('revision')) is not int or state['revision'] < 0
                or state.get('status') not in ('pending', 'running', 'stopping', 'stopped', 'finalized')):
            raise ValueError('Malformed stage state')
    except (OSError, ValueError, controls.ControlError, AttributeError, KeyError, TypeError, RecursionError) as exc:
        raise LabError(f'Cannot use the selected stage: {exc}', 'invalid-stage-control') from exc
    return desc, state


def check_control_eligibility(args, kind, runroot, desc, state):
    try:
        controls.check_mutable(desc, state, getattr(args, 'revision', None))
    except controls.ControlError as exc:
        # Preserve the audit of a lifecycle refusal for a well-formed stage.
        with audit_intervention(args, kind, runroot, desc, state):
            raise LabError(str(exc), 'invalid-stage-control') from exc


@contextlib.contextmanager
def locked_control_stage(args, kind):
    runroot = control_run_dir(args)
    require_open_control_run(runroot)
    desc, state = resolve_control_stage(runroot, getattr(args, 'stage', None))
    check_control_eligibility(args, kind, runroot, desc, state)
    # Recheck the same stage under the lock used by lifecycle writers.
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(controls.lock(runroot, desc['stage_id'], create=False))
        except (OSError, controls.ControlError) as exc:
            raise LabError(f'Cannot lock the selected stage: {exc}', 'invalid-stage-control') from exc
        require_open_control_run(runroot)
        desc, state = resolve_control_stage(runroot, desc['stage_id'])
        check_control_eligibility(args, kind, runroot, desc, state)
        yield runroot, desc, state


def control_queue(parent, name, *, required=False):
    """Check a control destination without creating a queue."""
    path = parent / name
    try:
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise ValueError('Queue parent is not a directory')
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if required:
                raise
            writable = parent
        else:
            if not stat.S_ISDIR(mode):
                raise ValueError('Queue is not a directory')
            writable = path
        if not os.access(writable, os.W_OK | os.X_OK):
            raise ValueError('Queue cannot be written')
    except (OSError, ValueError) as exc:
        raise LabError(f'Cannot use the control queue {path}: {exc}', 'invalid-stage-control') from exc
    return path


def read_control_budget(path):
    """Read the supervisor fields used to authorize and queue an extension."""
    try:
        budget = controls.read(path)
        limits = budget['effective_limits']
        original_limits = budget['original_limits']
        ceilings = {**controls.LIMIT_MAX, **controls.NATIVE_LIMIT_MAX}
        start = budget['started_host_monotonic']
        deadline = budget['deadline_host_monotonic']
        if (type(budget['schema']) is not int or budget['schema'] != controls.SCHEMA
                or budget['phase'] not in ('active', 'stopped')
                or type(budget['revision']) is not int or budget['revision'] < 0
                or type(start) not in (int, float) or not -math.inf < start < math.inf
                or type(deadline) not in (int, float) or not -math.inf < deadline < math.inf
                or not isinstance(limits, dict) or 'timeout_seconds' not in limits
                or not isinstance(original_limits, dict) or limits.keys() != original_limits.keys()
                or any(key not in ceilings or type(value) is not int or not 0 < value <= ceilings[key]
                       for key, value in limits.items())):
            raise ValueError('Malformed supervisor budget')
    except (OSError, ValueError, controls.ControlError, KeyError, TypeError, RecursionError) as exc:
        raise LabError(f'Cannot use the supervisor budget: {exc}', 'invalid-stage-control') from exc
    return budget


@contextlib.contextmanager
def audit_intervention(args,kind,runroot,desc,state=None,*,will_queue=False,budget_revision=None):
    payload={k:getattr(args,k,None) for k in ('stage','revision','budget_revision','turns','timeout','tokens','message','interrupt','target')}
    if getattr(args,'tool_calls',None) is not None:payload['tool_calls']=args.tool_calls
    context={k:desc.get(k) for k in ('run_id','attempt_id','stage_id','segment_id')}
    if state is not None:
        context['segment_id'] = state.get('segment_id', context['segment_id'])
    context.update(id=str(uuid.uuid4()),intervention_id=str(uuid.uuid4()),kind=kind,
                   payload_digest=hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest())
    args._intervention=context
    failure={'reason_code':'control_operation_failed'}
    with contextlib.ExitStack() as stack:
        if kind in ('steer','extend_budget'):
            try:
                stack.enter_context(controls.history_lock(runroot))
                requested=(context,'requested',{})
                paths=[(requested,(context,'rejected',failure))]
                if will_queue:
                    # The normalized queue record has the same identities and
                    # a digest of the same encoded length as the request.
                    normalized={**context,'expected_stage_revision':state['revision'],
                                'expected_budget_revision':budget_revision}
                    prefix=(requested,(normalized,'accepted',{})) if kind=='steer' else (requested,)
                    paths.append((*prefix,(normalized,'queued',{})))
                    if kind=='steer':
                        paths.append((*prefix,(context,'application_error',failure)))
                controls.check_history_append(runroot,paths)
                controls.audit(runroot,context,'requested')
            except (OSError,controls.ControlError) as exc:
                raise LabError(f'Cannot use the intervention history: {exc}', 'invalid-stage-control') from exc
        else:
            controls.audit(runroot,context,'requested')
        try:
            yield
        except (LabError,controls.ControlError,OSError,ValueError):
            accepted=any(e.get('id')==context['id'] and e['status']=='accepted' for e in controls.history(runroot))
            controls.audit(runroot,context,'application_error' if accepted else 'rejected',**failure)
            raise


def cmd_extend_budget(args):
    with locked_control_stage(args, 'extend_budget') as (runroot, desc, state):
        budget_path = controls.budget_path(runroot, desc)
        budget = read_control_budget(budget_path)
        folder = control_queue(budget_path.parent, 'budget-requests')
        updates = control_queue(budget_path.parent, 'budget-updates')
        # The supervisor publishes the updated limits into the existing inbox.
        control_queue(Path(desc['control']), 'inbox', required=True)
        with audit_intervention(args, 'extend_budget', runroot, desc, state,
                                will_queue=True, budget_revision=budget['revision']):
            wait = float(getattr(args, 'wait_seconds', 0))
            if not math.isfinite(wait) or not 0 <= wait <= 10:
                raise LabError('wait-seconds must be finite and 0..10', 'invalid-arguments')
            result = _extend_budget(args, runroot, desc, state, budget, folder)
    response = updates / (result['command_id'] + '.json')
    deadline=time.monotonic()+wait
    while wait and time.monotonic()<deadline:
        if response.exists():
            observed=controls.read(response);result={**result,**observed};break
        time.sleep(.02)
    print(json.dumps(result))
    return 1 if result['status']=='rejected' else 0


def _extend_budget(args,runroot,desc,state,budget,folder):
    if budget.get('native_budget_error'):raise LabError('Native budget accounting is unavailable; a new authorized attempt is required', 'accounting-unavailable')
    if budget['phase']!='active' or time.monotonic()>=budget['deadline_host_monotonic']:
        raise LabError('Budget update is late or no active supervisor', 'budget-update-refused')
    expected=getattr(args,'budget_revision',None)
    if expected is not None and expected!=budget['revision']:raise LabError('Stale budget revision', 'budget-update-refused')
    values=dict(budget['effective_limits'])
    for flag,key in [('turns','max_turns'),('timeout','timeout_seconds'),('tokens','max_total_tokens'),('tool_calls','max_tool_calls')]:
        value=getattr(args,flag,None)
        if value is None:continue
        if key not in values:raise LabError('Native tool limits must be declared before execution', 'budget-update-refused')
        if not re.fullmatch(r'\+?[0-9]+',str(value)):raise LabError('Budget must be a positive integer or +increment', 'budget-update-refused')
        number=int(str(value).lstrip('+'))
        new=values[key]+number if str(value).startswith('+') else number
        maximum={**controls.LIMIT_MAX, **controls.NATIVE_LIMIT_MAX}[key]
        if not 0<new<=maximum or new<=values[key]:raise LabError('Budget update must increase within finite allowed bounds', 'budget-update-refused')
        values[key]=new
    if values==budget['effective_limits']:raise LabError('No effective budget increase requested', 'budget-update-refused')
    request=controls.command_record(desc,state,'extend_budget',{
        'expected_budget_revision':budget['revision'],'limits':values},args._intervention)
    folder.mkdir(exist_ok=True)
    controls.atomic(folder/(request['id']+'.json'),request)
    controls.audit(runroot,request,'queued')
    result={'status':'queued','command_id':request['id'],'stage_id':desc['stage_id']}
    return result


def cmd_steer(args):
    with locked_control_stage(args, 'steer') as (runroot, desc, state):
        path = control_queue(Path(desc['inbox']), 'directives')
        with audit_intervention(args, 'steer', runroot, desc, state, will_queue=True):
            data=controls.command_record(desc,state,'steer',{'message':args.message,'interrupt':bool(args.interrupt)},args._intervention)
            if not isinstance(args.message,str) or not args.message.strip() or len(args.message.encode())>128*1024:raise LabError('Steering message must be nonempty and bounded', 'steering-refused')
            path.mkdir(exist_ok=True)
            controls.audit(runroot,data,'accepted')
            controls.atomic(path/(data['id']+'.json'),data,0o644)
            controls.audit(runroot,data,'queued')
    print(json.dumps({'status':'queued','stage_id':desc['stage_id'],'command_id':data['id']}))
    return 0


def cmd_patch_session(args):
    runroot=find_run_dir(args)
    require_open_control_run(runroot)
    try:
        desc,state=controls.resolve(runroot,getattr(args,'stage',None))
        desc={**desc,'segment_id':state.get('segment_id',desc['segment_id'])}
    except (OSError,ValueError,controls.ControlError):
        identity=controls.read(runroot/'identity.json') if (runroot/'identity.json').exists() else {}
        desc={**identity,'stage_id':None,'segment_id':None}
    with audit_intervention(args,'patch',runroot,desc):
        return _cmd_patch_session(args)


def _cmd_patch_session(args):
    runroot=find_run_dir(args)
    try:
        if getattr(args,'message',None) or getattr(args,'interrupt',False):
            raise controls.ControlError('Prepared-stage patching has no live steering; omit --message/--interrupt', 'unsafe-workspace-patch')
        desc,state=controls.resolve(runroot,getattr(args,'stage',None))
        lease=desc.get('admission_lock_file')
        if not lease or Path(lease)==Path(desc['workspace']) or Path(desc['workspace']) in Path(lease).parents:
            raise controls.ControlError('No safe host writer lease recorded; patching unsupported', 'unsafe-workspace-patch')
        with admission_lock(lease,0), controls.lock(runroot):
            desc,state=controls.resolve(runroot,getattr(args,'stage',None))
            with controls.lock(runroot,desc['stage_id']):
                desc,state=controls.resolve(runroot,desc['stage_id'])
                # Until a qualified writer-quiescence mechanism exists, reject
                # active patches. Pending stages are serialized with launch.
                controls.check_mutable(desc,state,getattr(args,'revision',None),allow_pending=True)
                for path in (runroot/'stages').glob('*/descriptor.json'):
                    other=controls.read(path)
                    if other['stage_id']==desc['stage_id'] or other['workspace']!=desc['workspace']: continue
                    lifecycle=controls.read(path.parent/'state.json')
                    if lifecycle['status']!='finalized' or not lifecycle.get('cleanup_confirmed'):
                        raise controls.ControlError('Workspace writers are active or cleanup is unconfirmed', 'unsafe-workspace-patch')
                source=checked_path(Path(args.file))
                fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,'rb') as f:
                    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode): raise workspace_patch.PatchError('Patch source must be regular')
                    content=f.read(16*1024*1024+1)
                target=getattr(args,'target',None) or source.name
                if len(content)>16*1024*1024:raise workspace_patch.PatchError('Patch too large')
                workspace_patch.preflight(desc['workspace'],desc['workspace_identity'],target,desc['protected_paths'])
                record=controls.command_record(desc,state,'patch',{'target':target,'sha256':hashlib.sha256(content).hexdigest()},args._intervention)
                controls.audit(runroot,record,'accepted',patch_sha256=record['sha256'])
                workspace_patch.apply(desc['workspace'],desc['workspace_identity'],target,content,desc['protected_paths'])
                controls.audit(runroot,record,'applied',patch_sha256=record['sha256'],host_applied=True)
                folder=Path(desc['inbox'])/'directives';folder.mkdir(exist_ok=True)
                controls.atomic(folder/(record['id']+'.json'),record,0o644)
        print(json.dumps({'status':'applied','command_id':record['id'],'stage_id':desc['stage_id'],'target':target}))
        return 0
    except AdmissionError:
        raise
    except (OSError,ValueError,controls.ControlError,workspace_patch.PatchError) as exc:
        raise LabError(str(exc),'unsafe-workspace-patch') from exc


def host_probe_base_url(endpoint: dict) -> str:
    """Choose the host probe route without altering the endpoint used by a run."""
    if 'host_base_url' in endpoint:
        return endpoint['host_base_url']
    base_url = endpoint['base_url']
    if sys.platform == 'darwin':
        with contextlib.suppress(ValueError):
            return container_route.host_route(base_url)
    return base_url


def host_endpoint_check(endpoint: dict, key: str, timeout: float = 10.0) -> tuple[str, str, str]:
    """GET /models from the host. Returns (status, detail, reason). Container reachability is
    confirmed separately by `preflight`; a host pass does not prove the child can connect."""
    from http.client import HTTPException
    from urllib.error import HTTPError, URLError
    from urllib.request import ProxyHandler, Request
    base = host_probe_base_url(endpoint)
    try:
        req = Request(base.rstrip('/') + '/models', headers={'Authorization': key_rules.authorization(key)})
        with no_redirects.opener(ProxyHandler({})).open(req, timeout=timeout) as response:
            listing = untrusted.loads(response.read(4 * 1024 * 1024))
    except no_redirects.EndpointRedirected as exc:
        return 'fail', f'/models: {exc.reason}', 'endpoint-redirected'
    except HTTPError as exc:
        reason = 'endpoint-auth-failed' if exc.code in (401, 403) else 'endpoint-unreachable'
        return 'fail', f'HTTP {exc.code} from /models', reason
    except (URLError, OSError, ValueError, HTTPException) as exc:
        return 'fail', f'Cannot reach host route {base}: {lab_env.cause(exc)}', 'endpoint-unreachable'
    ids = [m.get('id') for m in lab_env.model_entries(listing) if isinstance(m, dict)]
    if endpoint['model'] not in ids:
        return 'fail', f'Model {printable(endpoint["model"])} not listed; server offers {ids[:5]}', 'model-not-found'
    return 'ok', f'{endpoint["model"]} is listed by the server', ''


def _host_lock_check(args) -> dict:
    """Report the lease in effect as free or held, without entering it or creating it."""
    import resources
    selected = os.environ.get('PI_LAB_LOCK_FILE')
    try:
        lease = Path(args.lock_file).expanduser().absolute()
        if selected is not None and Path(selected).expanduser().absolute() == lease:
            selected_by, origin = 'PI_LAB_LOCK_FILE', 'selected by PI_LAB_LOCK_FILE'
        elif not getattr(args, 'lock_file_explicit', False) and lease == Path(host_lock_file()).absolute():
            selected_by, origin = 'default', 'shared host lease; PI_LAB_LOCK_FILE did not select it'
        else:
            selected_by, origin = '--lock-file', 'selected by --lock-file; PI_LAB_LOCK_FILE did not select it'
    except (RuntimeError, OSError):
        return {'check': 'host-lock', 'status': 'warn', 'state': 'unknown', 'path': None, 'selected_by': 'default',
                'detail': 'No home directory is available to locate the shared host lease; pass --lock-file'}
    observed = resources.lease_state(lease)
    item = {'check': 'host-lock', 'status': 'ok', 'detail': f'free: {lease} ({origin})'}
    if observed['state'] == 'held':
        holder = observed['holder']
        held_by = resources.holder_text(holder) if holder is not None else 'Held; the holder record is not readable'
        item.update(status='warn', detail=f'{held_by}: {lease} ({origin})', reason='host-admission-busy',
                    remedy=resources.ADMISSION_FAILURES['host-admission-busy'][1], holder=holder)
    elif observed['state'] != 'free':
        item.update(status='warn', detail=f'The lease cannot be inspected; it must be a regular file, not a link: {lease} ({origin})')
    item.update(state=observed['state'], path=str(lease), selected_by=selected_by)
    return item


TMP_CHECK_OTHER_UID = 65534


def _tmp_check(args, image) -> dict:
    """/tmp must take a file and refuse programs, for the caller's uid and for an unrelated uid."""
    observed = {'caller': (image.get('capabilities') or {}).get('tmp')}
    other = copy.copy(args)
    other.uid = other.gid = TMP_CHECK_OTHER_UID
    with tempfile.TemporaryDirectory(prefix='tmp-check-', ignore_cleanup_errors=True) as td:
        top = Path(td)
        workspace, control = top / 'workspace', top / 'control'
        workspace.mkdir(); control.mkdir()
        control_channels(control, other.uid)
        state = state_dir(top, 'tmp-check', other.uid)
        name = 'pi-lab-tmp-check-' + uuid.uuid4().hex[:10]
        argv = docker_args(other, image['id'], workspace, control, state, name, 'none', access='ro')
        result = stream_run(argv + ['boundary'], top / 'logs', 60, name)
        if result.get('launch_failure'):
            failure = ContainerStartError(result, 'preflight', 'boundary')
            return {'check': 'tmp-writable', 'status': 'fail', 'process': result, 'detail': str(failure),
                    'reason': failure.reason, 'remedy': failure.remedy}
        rows = []
        for line in (top / 'logs/stdout.jsonl').read_text(errors='replace').splitlines() if (top / 'logs/stdout.jsonl').exists() else []:
            with contextlib.suppress(ValueError):
                rows += [untrusted.loads(line)] if line.startswith('{') else []
        observed['uid_' + str(TMP_CHECK_OTHER_UID)] = next((row.get('tmp') for row in rows if 'tmp' in row), None)
        if result.get('exit_code'):
            observed['error'] = (top / 'logs/stderr.log').read_text(errors='replace')[-300:] if (top / 'logs/stderr.log').exists() else ''
    good = all(type(value) is dict and value.get('writable') is True and value.get('noexec') is True
               for key, value in observed.items() if key != 'error') and 'error' not in observed
    item = {'check': 'tmp-writable', 'status': 'ok' if good else 'fail', 'observed': observed,
            'detail': (f'/tmp takes a file and refuses programs for uid {args.uid} and uid {TMP_CHECK_OTHER_UID}' if good
                       else '/tmp is not a writable noexec scratch mount for every uid')}
    if not good:
        item.update(reason='tmp-not-writable', remedy='Use an image without a VOLUME or mount on /tmp, and a Docker Engine that honours --tmpfs; '
                    'see the /tmp paragraph in references/SECURITY.md.')
    return item


def _image_contract_check(args, image) -> dict:
    """The clauses of references/IMAGE-CONTRACT.md, judged for the caller's uid and for an unrelated uid."""
    other = error = None
    if args.uid != TMP_CHECK_OTHER_UID:
        stranger = copy.copy(args)
        stranger.uid = stranger.gid = TMP_CHECK_OTHER_UID
        try:
            other = probe_image(stranger, args.image, observe_only=True)['capabilities']
        except LabError as exc:
            error = exc
    document = image_contract.evaluate(image, other)
    item = {'check': 'image-contract', 'status': 'ok', 'uids': document['uids'], 'default_user': document['default_user'],
            'clauses': document['clauses']}
    if error is not None:
        item.update(status='fail', reason=error.reason or reasons.INTERNAL_ERROR, remedy=error.remedy or remedy(error.reason or ''),
                    detail=f'The probe as uid {TMP_CHECK_OTHER_UID} failed: {lab_env.redacted(str(error))[:600]}')
    elif document['violations']:
        item.update(status='fail', reason='image-contract-violated', detail=image_contract.violation_message(document),
                    remedy=' '.join(c['remedy'] for c in document['clauses'] if c['status'] == 'failed'))
    elif (document['default_user'] or {}).get('root'):
        item.update(status='warn', detail='Every clause passed. The image\'s own user is root; the runner never uses it and always '
                    'starts the container as the caller. Add a USER instruction for anyone who runs the image by hand.')
    else:
        user = (document['default_user'] or {}).get('value')
        item['detail'] = ('Every clause passed for uid ' + ' and uid '.join(str(uid) for uid in document['uids'])
                          + (f"; the image's own user is {user}" if user else ''))
    return item


def _platform_check(native: str) -> dict:
    """What the daemon's native platform offers; a feature it lacks blocks only the run that uses it."""
    missing = host_support.missing_features(native, host_support.ARM64_FEATURES)
    item = {'check': 'platform-capabilities', 'status': 'warn' if missing else 'ok', 'platform': native,
            'available': sorted(host_support.platform_capabilities(native)), 'unavailable': sorted(missing),
            'detail': (f'{native} does not offer {host_support.describe(missing)}; a run that uses one of these is refused'
                       if missing else f'{native} offers {host_support.describe(host_support.ARM64_FEATURES)}')}
    if missing:
        item.update(reason='feature-requires-arm64', remedy=remedy('feature-requires-arm64'))
    return item


def _tilde(path) -> str:
    """The path with the home directory written as ~, when it lies under the home directory."""
    text = str(path)
    try:
        home = str(Path.home())
    except (RuntimeError, OSError):
        return text
    if text == home or text.startswith(home + os.sep):
        return '~' + text[len(home):]
    return text


def _package_check() -> dict:
    """The installed package against its release manifest. Reads only; a difference warns and never blocks."""
    import package_integrity
    root = Path(__file__).resolve().parents[1]
    try:
        result = package_integrity.check(root)
    except OSError as exc:
        result = {'state': 'damaged-manifest', 'files': 0, 'problems': [], 'reason': f'it cannot be read: {exc}'}
    shown, state = _tilde(root), result['state']
    item = {'check': 'package-integrity', 'status': 'ok'}
    if state == 'development-checkout':
        item['detail'] = (f'{shown} is a development checkout: files that are being edited differ from '
                          'MANIFEST.sha256 until it is regenerated, so they are not compared')
    elif state == 'package' and not result['problems']:
        item['detail'] = f'{shown} matches MANIFEST.sha256 ({result["files"]} files)'
    else:
        if state == 'no-manifest':
            detail = f'MANIFEST.sha256 is missing from {shown}; the package cannot be verified'
        elif state == 'damaged-manifest':
            detail = f'MANIFEST.sha256 in {shown} is damaged: {result.get("reason", "")}'
        else:
            detail = f'{shown} differs from MANIFEST.sha256: {package_integrity.describe(result)}'
        item.update(status='warn', detail=detail, reason='package-integrity', remedy=remedy('package-integrity'))
    return item


class _Unreadable(Exception):
    """A directory could not be looked at (not merely absent): which name is in use is then not known."""


def _present(path) -> bool:
    """Does the path exist? A permission or other system error is not "no": it raises _Unreadable."""
    try:
        os.stat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise _Unreadable(f'{_tilde(path)}: {exc.strerror or type(exc).__name__}') from None


def _name_row(label: str, locate) -> tuple[str, str, dict]:
    """(situation, text, where) for the state or the configuration directory.

    situation: 'set' (a variable names it), 'current', 'earlier' (the earlier name is in use because the current one
    does not exist), 'both' (the current one is in use, the earlier one also exists) or 'unreadable'."""
    try:
        where = locate()
        if where['source'].startswith('PI_LAB_'):
            return 'set', f'{label}: {_tilde(where["path"])} (set by {where["source"]})', where
        _present(where['current'])
        both = _present(where['earlier'])
    except (_Unreadable, OSError) as exc:
        problem = exc if isinstance(exc, _Unreadable) else f'{_tilde(exc.filename) if exc.filename else label}: {exc.strerror}'
        return 'unreadable', f'{label}: cannot be read ({problem})', {}
    current, earlier = _tilde(where['current']), _tilde(where['earlier'])
    if where['source'] == 'earlier-name':
        return 'earlier', f'{label}: {earlier} (earlier name)', where
    if both:
        return 'both', f'{label}: {current} (current name; {earlier} also exists)', where
    return 'current', f'{label}: {current} (current name)', where


def _runs_row(home: Path) -> tuple[str, str]:
    """(situation, text) for the results directory, from the directories alone: no variable moves it.

    default_runs_dir picks the earlier runs directory only while the current one does not exist. The situation is
    'none' (no earlier state directory), 'earlier-with-runs', 'earlier-no-runs', 'both' or 'unreadable'."""
    state = home / '.local/state'
    current, earlier = state / lab_env.CURRENT_NAME, state / lab_env.EARLIER_NAME
    try:
        if not _present(earlier):
            return 'none', f'results: {_tilde(current / "runs")} (current name)'
        earlier_runs, current_runs = _present(earlier / 'runs'), _present(current / 'runs')
        if _present(current):
            if earlier_runs and not current_runs:
                return 'both', f'results: {_tilde(earlier / "runs")} (earlier name)'
            also = f'; {_tilde(earlier / "runs")} also exists' if earlier_runs else ''
            return 'both', f'results: {_tilde(current / "runs")} (current name{also})'
        if earlier_runs:
            return 'earlier-with-runs', f'results: {_tilde(earlier / "runs")} (earlier name)'
        return 'earlier-no-runs', f'results: {_tilde(current / "runs")} (current name, not created yet)'
    except _Unreadable as exc:
        return 'unreadable', f'results: cannot be read ({exc})'


def _state_remedy(situation: str, home: Path) -> str:
    """One plain remedy per situation of the state directory names; it does not depend on any variable."""
    earlier, current = _tilde(home / '.local/state' / lab_env.EARLIER_NAME), _tilde(home / '.local/state' / lab_env.CURRENT_NAME)
    if situation == 'earlier-with-runs':
        return f'Nothing needs doing. Never rename, move or delete {earlier}.'
    if situation == 'earlier-switch':
        return (f'The results directory is inside {current}, which does not exist yet: the first run creates it, and the current '
                f'name is in use from then on. Choose a results directory outside it. Never rename, move or delete {earlier}. See HARNESSES.md.')
    if situation == 'earlier-no-runs':
        return (f'Once, run: mkdir -m 700 {earlier}/runs. Otherwise the next command that creates a run directory creates '
                f'{current}/runs, and the current name is in use from then on. Never rename, move or delete either directory. '
                'See HARNESSES.md.')
    return (f'The directories shown are in use; {earlier} also exists and may hold older runs and sessions. '
            'Never rename, move or delete either directory. See HARNESSES.md.')


def _config_remedy(situation: str, where: dict) -> str:
    earlier = _tilde(where['earlier'])
    if situation == 'earlier':
        return f'Nothing needs doing: {earlier} is in use. Never rename, move or delete it.'
    return (f'{earlier} also exists and may hold an environment saved earlier. Never rename, move or delete either '
            'configuration directory. See HARNESSES.md.')


def _results_set_by(args):
    """(directory, where) when a defaults file or PI_LAB_RESULTS_DIR sets the results directory of the commands that write
    runs, else None. doctor has no --results-dir of its own; this is the directory a `run` would use."""
    if getattr(args, '_defaults_refusal', None) is not None:
        return None  # the defaults were refused: every check, this one too, uses the built-in and typed values
    try:
        outcome = cli_defaults.resolve(sys.modules[__name__], ['results_dir'], {'results_dir': default_runs_dir()}, {}, args=args)
    except (LabError, OSError):
        return None  # a refused defaults file is reported by its own check
    source = outcome.sources.get('results_dir')
    if source in (None, cli_defaults.BUILT_IN):
        return None
    origin = outcome.origins.get(source, {}).get('results_dir') or ''
    where = origin if source == cli_defaults.ENVIRONMENT else f'{cli_defaults.LAYER_TEXT[source]}: {_tilde(origin)}' if origin else cli_defaults.LAYER_TEXT[source]
    return outcome.values['results_dir'], where


def _inside_current_state(directory, home: Path) -> bool:
    """Is `directory` the current-name state directory or below it? By resolved path (letter case ignored where the file
    system ignores it) and by identity of every folder that exists, not by the spelling that was typed."""
    state = home / '.local/state' / lab_env.CURRENT_NAME
    try:  # does the file system ignore letter case? asked of it: the same folder under a swapped spelling
        parent, swapped = os.stat(state.parent), os.stat(str(state.parent).swapcase())
        ignores_case = (parent.st_dev, parent.st_ino) == (swapped.st_dev, swapped.st_ino)
    except OSError:
        ignores_case = False
    parts = lambda path: [part.casefold() if ignores_case else part for part in Path(os.path.realpath(path)).parts]
    wanted, got = parts(state), parts(directory)
    if got[:len(wanted)] == wanted:
        return True
    try:
        info = os.stat(state)
    except OSError:
        return False
    for ancestor in (Path(os.path.realpath(directory)), *Path(os.path.realpath(directory)).parents):
        try:
            here = os.stat(ancestor)
        except OSError:
            continue
        if (here.st_dev, here.st_ino) == (info.st_dev, info.st_ino):
            return True
    return False


def _state_directory_check(args=None) -> dict:
    """Name the per-user state, configuration and results directories in effect; warn about the earlier names."""
    item = {'check': 'state-directory', 'status': 'ok'}
    try:
        home = Path.home()
    except (RuntimeError, OSError):
        return {**item, 'status': 'warn',
                'detail': 'No home directory is available to locate the state and configuration directories; set PI_LAB_STATE_DIR and PI_LAB_CONFIG_DIR'}
    state, state_text, _ = _name_row('state', lab_env.state_location)
    config, config_text, config_where = _name_row('configuration', lab_env.config_location)
    runs, runs_text = _runs_row(home)
    set_by = _results_set_by(args) if args is not None else None
    if set_by:  # a variable or a file moves the results directory: the row says so, and the advice for it falls away
        runs_text = f'results: {_tilde(set_by[0])} (set by {set_by[1]})'
        if runs in ('earlier-with-runs', 'earlier-no-runs'):  # only the earlier name exists: is the set directory inside the current one?
            runs = 'earlier-switch' if _inside_current_state(set_by[0], home) else 'earlier-with-runs'
        else:
            runs = 'both' if runs == 'both' else 'none'
    item['detail'] = '; '.join((state_text, config_text, runs_text))
    remedies = []
    if runs in ('earlier-with-runs', 'earlier-no-runs', 'earlier-switch', 'both'):
        remedies.append(_state_remedy(runs, home))
    if config in ('earlier', 'both'):
        remedies.append(_config_remedy(config, config_where))
    if remedies:
        item.update(status='warn', reason='state-directory-earlier-name')
    if 'unreadable' in (state, config, runs):
        remedies.append('Give this user read access to the directory named and the folders above it.')
        item['status'] = 'warn'
    if remedies:
        item['remedy'] = ' '.join(remedies)
    return item


def cmd_doctor(args) -> int:
    """Check every prerequisite and report all blockers at once, each with a remedy."""
    checks = []

    cuts = {}

    def add(check_name, status, detail, reason='', cut=None, **fields):
        if cut:
            cuts[check_name] = cut
        item = {'check': check_name, 'status': status, 'detail': detail}
        if reason:
            item['reason'] = reason
            item['remedy'] = remedy(reason, **fields)
        checks.append(item)

    python_status, python_detail = python_floor_check()
    add('python', python_status, python_detail, 'python-version' if python_status == 'fail' else '')
    refused = getattr(args, '_defaults_refusal', None)
    if refused is not None:  # refused before doctor started: the message and the remedy that every other command prints
        message = str(refused).rstrip()
        add('defaults', 'fail', f'{message}{"" if message.endswith(".") else "."} The other checks use the built-in and typed values.', refused.reason)
        checks[-1]['remedy'] = refused.remedy or remedy(refused.reason)
    docker_ok = False
    old_engine = unknown_engine = ''
    try:
        info = docker_info()
        try:
            unknown_engine = require_engine(info)
        except LabError as exc:
            if exc.reason != 'docker-too-old':
                raise
            old_engine = str(exc)
        docker_ok = True
        add('docker', 'ok', f'Docker {info.get("ServerVersion")} ({info.get("OSType")}/{norm_arch(info.get("Architecture", ""))})')
    except LabError as exc:
        prefix, line = getattr(exc, 'uncut', (None, None))
        # Docker's line is cut only after the final pass hides the keys, which are resolved further down.
        add('docker', 'fail', f'{prefix}: {line}' if prefix else str(exc), exc.reason or 'docker-error',
            cut=len(prefix) + 2 + 300 if prefix else None)
    if not docker_ok:
        add('docker-version', 'skip', 'Docker unavailable')
        add('platform-capabilities', 'skip', 'Docker unavailable')
        add('docker-seccomp', 'skip', 'Docker unavailable')
        add('docker-vsock', 'skip', 'Docker unavailable')
    else:
        if old_engine:
            add('docker-version', 'fail', old_engine, 'docker-too-old')
        elif unknown_engine:
            add('docker-version', 'warn', unknown_engine + '; run `doctor --probe-image` to see whether it accepts the mounts')
        else:
            add('docker-version', 'ok', f'{info["ServerVersion"]} is at least {host_support.MINIMUM_ENGINE_TEXT}')
        checks.append(_platform_check(daemon_platform(info)))
        profile = host_support.seccomp_profile(info)
        add('docker-seccomp', 'ok' if profile == host_support.SECCOMP_BUILTIN else 'warn', host_support.SECCOMP_TEXT[profile])
        if daemon_platform(info) != 'linux/amd64':
            add('docker-vsock', 'ok', 'Only AMD64 daemons need more than the seccomp profile to refuse AF_VSOCK sockets')
        else:
            gap = host_support.vsock_gap(info, daemon_platform(info))
            add('docker-vsock', 'warn' if gap else 'ok', (gap or 'The version and the security options of this engine refuse '
                'AF_VSOCK sockets to 32-bit programs as well') + '. ' + host_support.VSOCK_UNSEEN)
    if docker_ok:
        try:
            context = command(['docker', 'context', 'show']).stdout.strip()
            ctx = json.loads(command(['docker', 'context', 'inspect', context]).stdout)[0]
            host = os.environ.get('DOCKER_HOST') or ctx.get('Endpoints', {}).get('docker', {}).get('Host', '')
            if host.startswith(('ssh://', 'tcp://', 'http://', 'https://')):
                add('docker-context', 'fail', f'{context} -> {host}', 'docker-remote')
            else:
                add('docker-context', 'ok', f'{context} -> {host or "default socket"}')
        except LabError as exc:
            add('docker-context', 'fail', str(exc), 'docker-context-invalid')
        result = command(['docker', 'image', 'inspect', '--format', '{{.Architecture}}', args.image], required=False)
        text = (getattr(result, 'stderr', '') or '') + '\n' + (getattr(result, 'stdout', '') or '') if result.returncode else ''
        engine = classify_docker_error(text)
        if result.returncode and 'no such image' not in text.lower() and engine in ENGINE_REASONS:
            # The daemon went away or refused after `docker info` answered: the image is not known to be missing.
            add('image', 'fail', f'{args.image} cannot be looked up: {first_line(text)}', engine)
        elif result.returncode:
            add('image', 'fail', f'{args.image} not present locally', 'image-missing', image=args.image)
            checks[-1]['remedy'] += cli_defaults.image_hint(sys.modules[__name__], args.image)
        else:
            add('image', 'ok', f'{args.image} ({result.stdout.strip()}); run `doctor --probe-image` for a full capability probe')
    else:
        add('image', 'skip', 'Docker unavailable')

    saved_endpoint_path = None
    home_unavailable = False
    unreachable = None  # the saved environment is there or not there, but cannot be looked at
    if args.endpoint:
        endpoint_path = args.endpoint
    else:
        try:
            saved_endpoint_path = lab_env.endpoint_path()
            endpoint_path = str(saved_endpoint_path) if lab_env.present(saved_endpoint_path) else None
        except lab_env.EnvError as exc:
            endpoint_path, unreachable = None, exc
        except (RuntimeError, OSError):
            endpoint_path = None
            home_unavailable = True
    if not args.endpoint:
        session = args.session or os.environ.get('PI_LAB_SESSION')
        if home_unavailable:
            add('environment', 'warn', 'No home directory is available to inspect a saved model environment')
        elif unreachable is not None:
            add('environment', 'fail', str(unreachable), unreachable.reason)
            checks[-1]['remedy'] = unreachable.advice or checks[-1]['remedy']
        elif endpoint_path is None:
            add('environment', 'fail', 'No saved model environment', 'environment-missing')
        elif not session:
            add('environment', 'warn', 'Saved environment found; pass --session ID to check confirmation')
        else:
            gate = lab_env.evaluate(session, check=False)
            add('environment', 'ok' if gate['state'] == 'ready' else 'fail', f'{gate["state"]} (session {session})',
                '' if gate['state'] == 'ready' else 'environment-' + gate['state'])
    key = ''
    endpoint = None
    if endpoint_path:
        try:
            templates = []
            endpoint = load_endpoint(input_path(Path(endpoint_path)), templates=templates, for_host_probe=True)
            refuse_stored_key_in_templates(endpoint, templates, getattr(args, 'secrets_dir', None))
            add('endpoint-file', 'ok', f'{endpoint_path}: {endpoint["model"]} at host {host_probe_base_url(endpoint)}; child {endpoint["base_url"]}')
        except (LabError, controls.ControlError, ValueError, OSError) as exc:
            endpoint = None
            add('endpoint-file', 'fail', f'{endpoint_path}: {exc}', exc.reason if isinstance(exc, LabError) else
                'invalid-endpoint' if isinstance(exc, (OSError, ValueError)) else '')
            if isinstance(exc, OSError) and input_file_remedy('invalid-endpoint', exc):
                checks[-1]['remedy'] = input_file_remedy('invalid-endpoint', exc)
    else:
        add('endpoint-file', 'skip', 'No --endpoint given and no saved environment')
    if endpoint:
        name = endpoint['api_key_env']
        st = secret_store.status(name, getattr(args, 'secrets_dir', None))
        if st.get('store_ok') is False:
            add('endpoint-key', 'fail', st.get('store_error', 'insecure secret file'), st.get('store_reason', 'secret-store-insecure'))
            checks[-1]['remedy'] = st.get('store_remedy') or checks[-1]['remedy']
        elif st['active_source'] == 'missing':
            add('endpoint-key', 'fail', f'{name} not in environment or {st["store_path"]}', 'missing-secret', name=name)
        else:
            key = secret_store.resolve_secret(name, getattr(args, 'secrets_dir', None))[0]
            short = key_rules.skips_redaction([key])
            add('endpoint-key', 'warn' if short else 'ok', f'{name} from {st["active_source"]} ({st["fingerprint"]})' + (
                f'; fewer than {key_rules.MINIMUM_KEY_LENGTH} characters, so it is not removed from output' if short else ''))
        if key and not args.skip_network:
            status_, detail, reason = host_endpoint_check(endpoint, key)
            add('endpoint-host-reachability', status_, detail, reason, name=name)
        elif not key:
            add('endpoint-host-reachability', 'skip', 'No key available')

    if args.project:
        project = checked_path(Path(args.project))
        leaked = sorted({str(p.relative_to(project)) for pat in SECRET_PATTERNS for p in project.rglob(pat)
                         if p.is_file() and not any(part in ('node_modules', '.git') for part in p.parts)})[:10]
        if leaked:
            add('project-secrets', 'warn', 'Key-like files inside the project are excluded from snapshots but '
                f'exposed to agents with --in-place: {leaked}. Prefer `secrets set` and delete project copies.')
        else:
            add('project-secrets', 'ok', 'No key-like files in the project')

    checks.append(_host_lock_check(args))
    checks.append(_package_check())
    checks.append(_state_directory_check(args))
    import registry_maintenance
    try:
        checks.append(registry_maintenance.doctor_check(args.lock_file))
    except (RuntimeError, OSError):
        add('host-registry', 'warn', 'No home directory is available to locate the registry; pass --lock-file')

    if args.probe_image and docker_ok:
        requested_policy(args)
        with admission_lock(args.lock_file, args.lock_wait_seconds):
            try:
                require_host(args)
                probed_image = probe_image(args, args.image)
                selected = admit_image(probed_image)
                caps = probed_image['capabilities']
                add('image-probe', 'ok', f'pi {caps.get("pi")}, node {caps.get("node")}, {caps.get("architecture")}')
                add('pi-release-contract', 'ok', selected['id'])
                checks.append(_tmp_check(args, probed_image))
                checks.append(_image_contract_check(args, probed_image))
            except LabError as exc:
                add('image-probe', 'fail', lab_env.redacted(str(exc))[:1000], exc.reason or reasons.INTERNAL_ERROR, image=args.image)

    if getattr(args, 'egress_proof', False):
        checks.append(egress.doctor(sys.modules[__name__], args) if docker_ok
                      else {'check': 'egress-containment', 'status': 'skip', 'detail': 'Docker unavailable'})

    # Every failing and warning row is redacted once, here, whichever code appended it.
    checks = [lab_env.redacted_row(c) if c['status'] in ('fail', 'warn') else c for c in checks]
    for c in checks:
        if c['check'] in cuts:
            c['detail'] = c['detail'][:cuts[c['check']]]
    blockers = [c for c in checks if c['status'] == 'fail']
    report = {'schema': 1, 'document_type': 'doctor_report', 'status': 'BLOCKED' if blockers else 'READY', 'checks': checks,
              'scope': 'Prerequisite diagnostics; Pi release admission is observed only with --probe-image',
              'next_steps': [f'[{c["check"]}] {c["remedy"]}' for c in blockers if c.get('remedy')]}
    emit_document(report)
    if any(c.get('reason') == 'missing-secret' for c in blockers) and len(blockers) == 1:
        return EXIT_NEEDS_SECRET
    return 2 if blockers else 0


def python_floor_check(version=None, version_text=None):
    """Return the doctor result for the supported host Python floor."""
    version = sys.version_info if version is None else version
    return ('ok' if version >= (3, 12) else 'fail',
            platform.python_version() if version_text is None else version_text)


def cmd_secrets(args) -> int:
    store = getattr(args, 'secrets_dir', None)
    try:
        if args.secrets_op == 'set':
            if args.from_file:
                value = secret_store.clean_value(checked_path(Path(args.from_file)).read_text(encoding='utf-8'))
            elif args.stdin:
                value = secret_store.read_stdin_secret()
            else:
                value = secret_store.prompt_secret(args.name)
            if not getattr(args, 'allow_short_key', False):
                try:
                    secret_store.require_length(value)
                except secret_store.SecretError as exc:
                    raise LabError(str(exc), 'invalid-secret', remedy('invalid-secret')) from None
            path = secret_store.write_secret(args.name, value, store)
            print(json.dumps({'stored': args.name, 'path': str(path), 'mode': '0600',
                              'fingerprint': secret_store.fingerprint(value),
                              'note': 'Inference resolution prefers exported variables; application references use the store only.'}, indent=2))
            return 0
        if args.secrets_op == 'clear':
            removed = secret_store.delete_secret(args.name, store)
            print(json.dumps({'cleared': args.name, 'removed': removed}, indent=2))
            return 0
        names, refused = list(args.names), {}
        if not names:
            path = Path(args.endpoint) if args.endpoint else lab_env.endpoint_path()
            # An environment that an earlier version saved may name a key that is refused now: say what to change.
            names = [load_endpoint(checked_path(path), recorded=not args.endpoint)['api_key_env']] if path.exists() else ['PI_API_KEY']
            refused = {n: {'refused': input_rules.key_name_refusal(n)} for n in names if not input_rules.key_name_allowed(n)}
        report = [{**secret_store.status(n, store), **refused.get(n, {})} for n in names]
        print(json.dumps(report, indent=2))
        return 0 if all(r['active_source'] != 'missing' and r.get('store_ok') is not False and 'refused' not in r
                        for r in report) else EXIT_NEEDS_SECRET
    except secret_store.SecretError as exc:
        if exc.reason == 'secret-store-insecure':
            raise LabError(str(exc), 'secret-store-insecure', exc.remedy or remedy('secret-store-insecure')) from None
        raise LabError(str(exc), 'missing-secret', remedy('missing-secret', name=getattr(args, 'name', 'KEY_NAME'))) from None
    return 0


def default_runs_dir() -> str:
    try:
        home = Path.home()
    except (RuntimeError, OSError):
        return '~/.local/state/pi-agent-test-env/runs'
    new_dir = home / '.local/state/pi-agent-test-env/runs'
    old_dir = home / '.local/state/pi-agentic-development/runs'
    if lab_env.certainly_missing(new_dir) and not lab_env.certainly_missing(old_dir):
        return str(old_dir)
    return str(new_dir)


def host_lock_file() -> str:
    """The shared per-user host lease used when no explicit lease is selected."""
    new_lock = Path.home() / '.local/state/pi-agent-test-env/operation.lock'
    old_lock = Path.home() / '.local/state/pi-agentic-development/operation.lock'
    if lab_env.certainly_missing(new_lock.parent) and not lab_env.certainly_missing(old_lock.parent):
        return str(old_lock)
    return str(new_lock)


def default_lock_file() -> str:
    """An explicit PI_LAB_LOCK_FILE lease, otherwise the shared host lease.

    A dedicated lease has its own adjacent registry. Clients exclude each other
    only when they use the same lease file; selecting another lease neither
    reads nor resolves the shared registry's retained ownership.
    """
    explicit = os.environ.get('PI_LAB_LOCK_FILE')
    if explicit is None:
        try:
            return host_lock_file()
        except (RuntimeError, OSError):
            # Keep parser construction usable for commands with an explicit lease.
            return '~/.local/state/pi-agent-test-env/operation.lock'
    if not explicit or '\0' in explicit or not os.path.isabs(explicit):
        raise SystemExit('PI_LAB_LOCK_FILE must be an absolute lease path')
    return explicit


# The exit codes every command shares; the epilog of --help lists them.
EXIT_CODES_HELP = ('Exit codes: 0 pass; 1 fail, assisted or recovered; 2 blocked or wrong usage; 3 missing key; '
                   '10, 11 and 12 environment states; 70 internal error; 130 interrupted.')
FORMAT_HELP = 'Print a failure as one JSON object on stderr ({text,json}, default: %(default)s)'


def positive_seconds(text: str) -> float:
    value = float(text)
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError('must be a finite number of seconds above zero')
    return value


def typed_name(token: str) -> str | None:
    """The name of an option in a typed token, if it is a short plain one; never the value after `=`."""
    name = token.partition('=')[0]
    return name if re.fullmatch(r'--?[a-z][a-z-]{0,22}', name) else None


def usage_text(message: str) -> str:
    """The message of argparse without what the person typed: an argument that does not exist, or a value, may be a key."""
    def unrecognized(match):
        tokens = match.group(1).split(' ')
        shown = [name for name in map(typed_name, tokens) if name]
        hidden = len(tokens) - len(shown)
        return 'unrecognized arguments: ' + ' '.join(shown + ([f'({hidden} not shown)'] if hidden else []))
    message = re.sub(r'unrecognized arguments: (.*)\Z', unrecognized, message, flags=re.S)
    message = re.sub(r'ambiguous option: (\S+) could match',
                     lambda match: f'ambiguous option: {typed_name(match.group(1)) or "(not shown)"} could match', message)
    message = re.sub(r'invalid choice: .*? \(choose from', 'invalid choice: (not shown) (choose from', message, flags=re.S)
    message = re.sub(r'(invalid \S+ value): .*\Z', r'\1', message, flags=re.S)
    return re.sub(r'(ignored explicit argument).*\Z', r'\1', message, flags=re.S)


class ArgumentParser(argparse.ArgumentParser):
    """argparse, with two changes: a rejected command line never prints what was typed after an unknown option,
    and under --format json it is one failure object on stderr.

    Text format keeps argparse's usage text."""

    def error(self, message):
        message = usage_text(message)
        if OUTPUT['format'] != 'json':
            return super().error(message)
        redactor = application_credentials.Redactor(secret_store.diagnostic_secrets())
        failure = {'status': 'BLOCKED', 'reason': 'invalid-arguments', 'phase': None,
                   'message': ' '.join(failure_text(message, redactor).splitlines()),
                   'remedy': fit_command(reasons.remedy('invalid-arguments')), 'exit_code': 2}
        print(json_text(redactor.value(failure), ensure_ascii=False), file=sys.stderr)
        if OUTPUT['op'] and not OUTPUT['document']:
            document = failure_document(OUTPUT['op'], failure)
            if document is not None:
                emit_document(document)
        sys.exit(2)


def fit_command(text: str) -> str:
    """A remedy that points to `<command> --help`, with the command that was typed in place of the placeholder."""
    words = ' '.join(OUTPUT.get('command') or ())
    return text.replace('<command>', words) if words else text


def subcommands(root) -> dict:
    """The subparsers of a parser by name; empty for a command that has none."""
    for action in root._actions if root is not None else ():
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def format_option(name: str, current) -> bool:
    """Whether the typed option name is --format: exactly, or as an abbreviation that argparse takes for it."""
    registered = current._option_string_actions.get(name) if current is not None else None
    if name == '--format' or (registered is not None and registered.dest == 'format'):
        return True
    options = [option for action in current._actions for option in action.option_strings if option.startswith('--')] \
        if current is not None else []
    return name not in options and [option for option in options if option.startswith(name)] == ['--format']


def command_line(tokens: list[str], root=None) -> tuple[str, str | None, list[str]]:
    """The format, the command and the words of the command named on a command line, read before argparse has judged it.

    With `root`, the parser, an abbreviated --format (`--form json`) is found as argparse reads it."""
    fmt, op, words, skip, current = 'text', None, [], False, root
    for index, token in enumerate(tokens):
        if skip:
            skip = False
        elif token == '--':
            break
        elif token.startswith('--'):
            name, equals, value = token.partition('=')
            if format_option(name, current):
                given = value if equals else (tokens[index + 1] if index + 1 < len(tokens) else None)
                fmt = 'json' if given == 'json' else fmt
                skip = not equals
        elif not token.startswith('-'):
            op = op or token
            children = subcommands(current)
            if token in children:
                words.append(token)
                current = children[token]
    return fmt, op, words


def parser():
    p = ArgumentParser(description=__doc__, epilog=EXIT_CODES_HELP + ' The image, platform, profile, resources, host gateway, results '
                       'directory, network, exclusions and session can be set once in files and the environment: `defaults show`.',
                                formatter_class=partial(argparse.HelpFormatter, max_help_position=32))
    p.add_argument('--version', action=_VersionAction, help='Show the skill version and exit')
    sub = p.add_subparsers(dest='op', required=True, metavar='COMMAND')
    lab_env.add_parser(sub)
    for env_op in sub.choices['env']._subparsers._group_actions[0].choices.values():
        env_op.add_argument('--format', choices=['text', 'json'], default='text', help=FORMAT_HELP)

    doc = sub.add_parser('doctor', help='Check prerequisites and report remedies')
    doc.add_argument('--image', default=DEFAULT_IMAGE, help='Inspect this Docker image (default: %(default)s)')
    doc.add_argument('--endpoint', help='Check this endpoint JSON (default: saved environment, if present)')
    doc.add_argument('--session', help='Check confirmation for this session (default: PI_LAB_SESSION, if set)')
    doc.add_argument('--project', help='Scan this project for key-like files (default: skip the scan)')
    doc.add_argument('--secrets-dir', help='Use this secret store (default: PI_LAB_SECRETS_DIR or per-user store)')
    doc.add_argument('--skip-network', action='store_true', help='Skip the host model-list probe (default: probe when a key is available)')
    doc.add_argument('--probe-image', action='store_true', help='Probe container capabilities with Docker (default: inspect image metadata only)')
    doc.add_argument('--egress-proof', action='store_true',
                     help='Also run a standalone endpoint-only containment proof with Docker (default: skip it)')
    class LockFileAction(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            setattr(namespace, self.dest, values)
            setattr(namespace, 'lock_file_explicit', True)
    doc.add_argument('--lock-file', default=default_lock_file(), action=LockFileAction,
                     help='Select the host lease (default: PI_LAB_LOCK_FILE or shared per-user lease)')
    doc.add_argument('--lock-wait-seconds', type=int, default=0,
                     help='Wait this many seconds for the lease (default: %(default)s, fail if busy)')
    doc.add_argument('--platform', choices=['linux/arm64', 'linux/amd64'],
                     help='Select the container platform (default: native Docker platform)')
    doc.add_argument('--profile', choices=['core', 'browser'], default='core',
                     help='Select the capabilities to probe (default: %(default)s)')
    doc.add_argument('--browser-sandbox-policy', choices=browser_security.POLICIES, default='docker-default',
                     help='Select the browser sandbox policy (default: %(default)s)')
    doc.add_argument('--environment', help='Probe extra capabilities from reviewed environment JSON (default: baseline only)')
    doc.add_argument('--resources', help='Load resource limits from JSON (default: built-in resource policy)')
    doc.add_argument('--memory', help='Override the runtime memory cap (default: resource policy)')
    doc.add_argument('--cpus', type=float, help='Override the runtime CPU-equivalent ceiling (default: resource policy)')
    doc.add_argument('--pids-limit', type=int, help='Override the runtime task and thread cap (default: resource policy)')
    doc.add_argument('--jobs', type=int, help='Override the build/test thread limit within the CPU budget (default: resource policy)')
    doc.add_argument('--allow-browser-no-sandbox', action='store_true',
                     help='Permit unsandboxed Chromium for trusted local pages (default: off, which requires sandboxing)')
    doc.add_argument('--software-webgl', action='store_true',
                     help='Enable unsafe SwiftShader rendering for trusted tests (default: disabled)')
    doc.add_argument('--uid', type=int, default=os.getuid() if hasattr(os, 'getuid') else 1000,
                     help='Set the container user ID (default: host UID, or 1000 if unavailable)')
    doc.add_argument('--gid', type=int, default=os.getgid() if hasattr(os, 'getgid') else 1000,
                     help='Set the container group ID (default: host GID, or 1000 if unavailable)')
    doc.add_argument('--inference-env', help='Check this named indexed environment (default: use the endpoint or saved environment)')
    doc.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
    doc.add_argument('--format', choices=['text', 'json'], default='text', help=FORMAT_HELP)

    def add_runtime_parser(name, help_text):
        q = sub.add_parser(name, help=help_text)
        q.add_argument('--image', default=DEFAULT_IMAGE, required=name == 'browser-check',
                       help='Check this Docker image (required)' if name == 'browser-check'
                       else 'Select the Docker image (default: %(default)s)')
        q.add_argument('--profile', choices=['core', 'browser'], default='browser' if name == 'browser-check' else 'core',
                       help='Select the required image capabilities (default: %(default)s)')
        q.add_argument('--browser-sandbox-policy', choices=browser_security.POLICIES, default='docker-default',
                       help='Select the browser sandbox policy (default: %(default)s). '
                            'chromium-userns retains Chromium namespace and seccomp sandboxing.')
        q.add_argument('--environment', help='Probe extra capabilities from reviewed environment JSON (default: baseline only)')
        q.add_argument('--host-gateway', action='store_true',
                       help='Map host.docker.internal to host-gateway on Linux (default: no extra host mapping)')
        q.add_argument('--platform', choices=['linux/arm64', 'linux/amd64'],
                       help='Select the container platform (default: native Docker platform)')
        q.add_argument('--uid', type=int, default=os.getuid() if hasattr(os, 'getuid') else 1000,
                       help='Set the container user ID (default: host UID, or 1000 if unavailable)')
        q.add_argument('--gid', type=int, default=os.getgid() if hasattr(os, 'getgid') else 1000,
                       help='Set the container group ID (default: host GID, or 1000 if unavailable)')
        q.add_argument('--resources', help='Load resource limits from JSON (default: 2 CPUs, 4 GiB, 256 PIDs, and 2 jobs '
                                          'for runtime. CPU and memory are capped at half the Docker allocation by default.)')
        q.add_argument('--memory', help='Override the runtime memory cap, e.g. 4g, with swap disabled (default: resource policy)')
        q.add_argument('--cpus', type=float, help='Override the runtime CPU-equivalent ceiling (default: resource policy)')
        q.add_argument('--pids-limit', type=int, help='Override the runtime task and thread cap (default: resource policy)')
        q.add_argument('--jobs', type=int, help='Override the build/test thread limit within the CPU budget (default: resource policy)')
        q.add_argument('--lock-file', default=default_lock_file(),
                       help='Select the host lease (default: PI_LAB_LOCK_FILE or shared per-user lease)')
        q.add_argument('--lock-wait-seconds', type=int, default=0,
                       help='Wait this many seconds for the lease (default: %(default)s, fail if busy)')
        q.add_argument('--allow-browser-no-sandbox', action='store_true',
                       help='Permit unsandboxed Chromium for trusted local pages (default: off, which requires sandboxing)'
                       if name != 'browser-check'
                       else 'Request unsandboxed Chromium; browser-check refuses it with browser-policy-invalid '
                            '(default: off, which requires sandboxing)')
        q.add_argument('--software-webgl', action='store_true',
                       help='Enable unsafe SwiftShader rendering for trusted tests (default: disabled)')
        if name == 'browser-check':
            q.add_argument('--results-dir', default=default_runs_dir(),
                           help='Write browser evidence here (default: per-user runs directory)')
        if name in ('ensure-image', 'run', 'smoke', 'preflight'):
            format_action = q.add_argument('--format', choices=['text', 'json'], default='text', help=FORMAT_HELP)
            if name == 'ensure-image':
                # `--f` meant --format before --from-image was added, and scripts may still type it.
                q._option_string_actions['--f'] = format_action
        if name == 'ensure-image':
            q.add_argument('--policy', choices=['auto', 'reuse', 'build'], default='auto',
                           help='Choose reuse or build (default: %(default)s, try reuse before building)')
            q.add_argument('--reuse', action='append', default=[], metavar='TRUSTED_IMAGE',
                           help='Try an additional trusted image when reusing. Repeatable (default: no additional images).')
            q.add_argument('--pi-version', default=DEFAULT_VERSION,
                           help='Pin an exact reviewed Pi release (default: empty). Reuse takes no pin; builds require one.')
            q.add_argument('--base-image',
                           help='Select the base image of the bundled Dockerfile (default: the digest-pinned reference in docker/pins.json)')
            q.add_argument('--apt-package', action='append', default=[],
                           help='Install an extra APT package in the image. Repeatable (default: no extra packages).')
            q.add_argument('--receipt', help='Write the image admission receipt to this path (default: no receipt file)')
            q.add_argument('--from-image', metavar='ADMITTED',
                           help='Build --dockerfile on top of this admitted local image (default: unset, which starts from no '
                                'local image). The file starts with FROM pi-base and keeps the Pi release and Node.js of '
                                'ADMITTED; --image, which has to be given, names the new image. Its RUN lines run as root and may use the network, '
                                'so pass only a file of your own. Needs Docker Engine '
                                f'{host_support.LAYERED_ENGINE_TEXT} or later.')
            q.add_argument('--dockerfile', help='Build from this reviewed Dockerfile (default: bundled Dockerfile). '
                                                'It must honor PI_VERSION and supply the baseline tools; with --from-image '
                                                'it starts with FROM pi-base instead and needs neither.')
            q.add_argument('--build-context', help='Use this dedicated environment-only build context (default: Dockerfile directory)')
            q.add_argument('--build-cpus', type=float, help='Override the BuildKit CPU ceiling (default: resource policy)')
            q.add_argument('--build-memory', help='Override the BuildKit memory cap with swap disabled (default: resource policy)')
            q.add_argument('--build-parallelism', type=int,
                           help='Override the maximum number of parallel BuildKit steps (default: resource policy)')
            q.add_argument('--build-timeout', type=int,
                           help='Override the build wall-time limit in seconds (default: resource policy)')
            q.add_argument('--buildkit-image',
                           help='Use this trusted BuildKit image (default: the digest-pinned reference in docker/pins.json)')
        if name in ('run', 'smoke', 'preflight'):
            q.add_argument('--inference-env',
                           help='Use this confirmed indexed environment (default: bindings from a schema-2 plan, '
                                'or direct inference for a schema-1 plan)' if name == 'run'
                           else 'Use this confirmed indexed environment (default: explicit endpoint or saved environment)')
            q.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')
            q.add_argument('--endpoint', help='Use this endpoint JSON for direct inference (default: saved, session-confirmed environment)')
            q.add_argument('--session', help='Use this session for environment confirmation (default: PI_LAB_SESSION)')
            q.add_argument('--network', default='bridge',
                           help='Select container networking (default: %(default)s). Use none, endpoint-only (experimental) '
                                'via the model relay, or an existing Docker network.')
            q.add_argument('--allow-host-network', action='store_true',
                           help='Permit host or container:<id> networking (default: refuse both)')
            q.add_argument('--results-dir', default=default_runs_dir(),
                           help='Write run evidence here (default: per-user runs directory)')
            q.add_argument('--secrets-dir', help='Use this secret store (default: PI_LAB_SECRETS_DIR or per-user store)')
            q.add_argument('--prompt-secret', action='store_true',
                           help='Prompt in the terminal for a missing inference key (default: fail without prompting)')
        if name in ('run', 'smoke'):
            q.add_argument('--agent-profile', help='Use this reviewed integration profile (default: empty built-in profile)')
            q.add_argument('--event-contract', choices=['settled', 'process-exit'], default='settled',
                           help='Select the completion contract (default: %(default)s, requires agent_settled). '
                                'Every reviewed Pi release rejects process-exit.')
            q.add_argument('--project',
                           help='Use this project directory (default: unset). Required with --plan or --compiled-plan.'
                           if name == 'run' else 'Check this optional project path (default: unset). Smoke uses a fresh workspace.')
            q.add_argument('--plan', help='Run this plan JSON (default: unset). Required with --project for an ordinary run.'
                           if name == 'run' else 'Accept a plan path for CLI compatibility (default: unset). Smoke uses its built-in plan.')
            if name == 'run':
                q.add_argument('--dry-run', action='store_true',
                               help='Print what the run would do as one JSON document and start nothing (default: off, which runs the plan)')
                q.add_argument('--compiled-plan',
                               help='Run this frozen application plan.json (default: unset). Use --project with an isolated workspace.')
                q.add_argument('--max-turns', type=int,
                               help='Experimental. Set every agent stage turn ceiling to 1–100 (default: keep plan values)')
                q.add_argument('--max-total-tokens', type=int,
                               help='Experimental. Set every agent stage token ceiling to 1–10000000 (default: keep plan values)')
                q.add_argument('--agent-timeout-seconds', type=int,
                               help='Experimental. Set every agent stage timeout to 1–3600 seconds (default: keep plan values)')
            q.add_argument('--in-place', action='store_true',
                           help='Run against the original project files (default: use an isolated copy)'
                           if name == 'run' else 'Request an in-place workspace (default: off). Smoke always makes a fresh workspace.')
            q.add_argument('--exclude', action='append', default=[],
                           help='Exclude an additional name glob from the project snapshot. Repeatable (default: built-in exclusions only).'
                           if name == 'run' else 'Accept an extra project exclusion glob (default: none). Smoke takes no project snapshot.')
            q.add_argument('--include', action='append', default=[], metavar='PATTERN',
                           help='Copy paths into the project snapshot that a secret pattern (.env, .env.*, *.pem, *.key, '
                                'id_rsa*, id_ed25519*, id_ecdsa*, id_dsa*) would skip, for example .env.example. Matches a file name, or a '
                                'project-relative path when it holds a slash; case is ignored. Never restores *.pem, *.key or '
                                'id_*, a version-control directory, a built-in exclusion or a --exclude match. Repeatable '
                                '(default: none; snapshots only).'
                           if name == 'run' else 'Accept a project include pattern (default: none). Smoke takes no project snapshot.')
            q.add_argument('--max-project-mb', type=int, default=2048,
                           help='Limit workspace snapshots to this many MiB (default: %(default)s)')
            q.add_argument('--allow-setup-network', action='store_true',
                           help='Allow plan setup steps to request networking (default: deny setup networking)')
            q.add_argument('--allow-check-network', action='store_true',
                           help='Allow plan check steps to request networking (default: deny check networking)')
            q.add_argument('--keep-score-copies', action='store_true',
                           help='Keep score-workspace and every score-subject-N copy in the run directory '
                                '(default: off, which removes each once its checks no longer need it)')
            q.add_argument('--score-after-cancel', action='store_true',
                           help='Authorize eligible independent scoring after cancellation (default: skip scoring after cancellation)')

    for name, help_text in (
        ('ensure-image', 'Reuse or build an admitted Docker image'),
        ('preflight', 'Check model access from the test container'),
        ('smoke', 'Verify agent tool use with a built-in test'),
        ('run', 'Run a plan and record its results'),
    ):
        add_runtime_parser(name, help_text)

    status_cmd = sub.add_parser('status', help='Inspect run status and stage activity')
    status_cmd.add_argument('--run', help='Inspect this run directory (default: latest run in --results-dir)')
    status_cmd.add_argument('--results-dir', default=default_runs_dir(),
                            help='Look up runs here (default: per-user runs directory)')
    status_cmd.add_argument('--stage', help='Inspect the stage UUID or unique label (default: active stage, if any)')
    status_cmd.add_argument('--format', choices=['text', 'json'], default='text',
                            help='Print the status as text or as one JSON object (default: %(default)s)')
    status_cmd.add_argument('--watch', action='store_true',
                            help='Print the status on every poll until the run is sealed, then exit with its exit code (default: off, print once)')
    status_cmd.add_argument('--interval', type=positive_seconds, default=2.0,
                            help='Seconds between polls with --watch (default: %(default)s)')

    validate = sub.add_parser('validate-plan', help='Validate a plan offline')
    validate.add_argument('--plan', required=True, help='Read the plan JSON from this path (required)')
    validate.add_argument('--external-inference-bindings', action='store_true',
                          help='Allow experiment-owned schema-2 inference maps (default: validate the plan on its own)')
    validate.add_argument('--agent-profile',
                          help='Validate against this reviewed tool contract without loading tools (default: built-in profile)')

    extend_cmd = sub.add_parser('extend-budget', help='Extend an active stage budget')
    extend_cmd.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    extend_cmd.add_argument('--results-dir', default=default_runs_dir(),
                            help='Look up runs here (default: per-user runs directory)')
    extend_cmd.add_argument('--stage', help='Select a stage UUID or unique label (default: active stage)')
    extend_cmd.add_argument('--revision', type=int, help='Require this parent stage revision (default: no revision check)')
    extend_cmd.add_argument('--turns', help='Add turns, e.g. +10, or set a new ceiling (default: keep the turn ceiling)')
    extend_cmd.add_argument('--timeout', help='Add seconds, e.g. +300, or set a new ceiling (default: keep the timeout)')
    extend_cmd.add_argument('--tokens', help='Add tokens or set a new ceiling (default: keep the token ceiling)')
    extend_cmd.add_argument('--tool-calls',
                            help='Increase a declared native call ceiling, keeping reserves and phase fixed (default: keep the ceiling)')
    extend_cmd.add_argument('--budget-revision', type=int,
                            help='Require this supervisor budget revision (default: no explicit expectation)')
    extend_cmd.add_argument('--wait-seconds', type=float, default=0,
                            help='Wait up to 10 seconds for the supervisor to apply the update (default: %(default)s, return immediately)')
    extend_cmd.add_argument('--format', choices=['text', 'json'], default='text',
                            help='Print refusals as text or as one JSON object (default: %(default)s)')

    steer_cmd = sub.add_parser('steer', help='Queue guidance for the next session segment')
    steer_cmd.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    steer_cmd.add_argument('--results-dir', default=default_runs_dir(),
                           help='Look up runs here (default: per-user runs directory)')
    steer_cmd.add_argument('--stage', help='Select a stage UUID or unique label (default: active stage)')
    steer_cmd.add_argument('--revision', type=int, help='Require this parent stage revision (default: no revision check)')
    steer_cmd.add_argument('--message', required=True, help='Inject this guidance into the next session segment (required)')
    steer_cmd.add_argument('--interrupt', action='store_true',
                           help='Request interruption and authorized linked continuation (default: queue without interrupting)')
    steer_cmd.add_argument('--format', choices=['text', 'json'], default='text',
                           help='Print refusals as text or as one JSON object (default: %(default)s)')

    patch_cmd = sub.add_parser('patch-session', help='Patch a prepared stage before it starts')
    patch_cmd.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    patch_cmd.add_argument('--results-dir', default=default_runs_dir(),
                           help='Look up runs here (default: per-user runs directory)')
    patch_cmd.add_argument('--stage', help='Select a stage UUID or unique label (default: active stage selection)')
    patch_cmd.add_argument('--revision', type=int, help='Require this parent stage revision (default: no revision check)')
    patch_cmd.add_argument('--file', required=True, help='Apply this host file to the workspace (required)')
    patch_cmd.add_argument('--target', help='Write to this workspace path (default: relative --file path or its basename)')
    patch_cmd.add_argument('--message', help='Request a steering message, which patch-session rejects (default: unset)')
    patch_cmd.add_argument('--interrupt', action='store_true',
                           help='Request interruption, which patch-session rejects (default: disabled)')

    sec_cmd = sub.add_parser('secrets', help='Manage keys in the host secret store')
    sec_sub = sec_cmd.add_subparsers(dest='secrets_op', required=True, metavar='COMMAND')
    sec_set = sec_sub.add_parser('set', help='Store a key')
    sec_set.add_argument('name', nargs='?', default='PI_API_KEY', help='Name the key to store (default: %(default)s)')
    sec_set.add_argument('--stdin', action='store_true',
                         help='Read the key from standard input (default: hidden terminal prompt unless --from-file is set)')
    sec_set.add_argument('--from-file', help='Read the key from a local file (default: hidden terminal prompt unless --stdin is set)')
    sec_set.add_argument('--allow-short-key', action='store_true',
                         help=f'Accept a key of fewer than {key_rules.MINIMUM_KEY_LENGTH} characters, which is not removed from output '
                              'and stays readable in local evidence (default: disabled)')
    sec_set.add_argument('--secrets-dir', help='Use this secret store (default: PI_LAB_SECRETS_DIR or per-user store)')
    sec_clear = sec_sub.add_parser('clear', help='Remove a stored key')
    sec_clear.add_argument('name', nargs='?', default='PI_API_KEY', help='Name the key to remove (default: %(default)s)')
    sec_clear.add_argument('--secrets-dir', help='Use this secret store (default: PI_LAB_SECRETS_DIR or per-user store)')
    sec_status = sec_sub.add_parser('status', help='Show key fingerprints and sources')
    sec_status.add_argument('names', nargs='*', help='Check these keys (default: endpoint key or PI_API_KEY)')
    sec_status.add_argument('--endpoint', help='Read the default key name from this endpoint JSON (default: saved endpoint)')
    sec_status.add_argument('--secrets-dir', help='Use this secret store (default: PI_LAB_SECRETS_DIR or per-user store)')

    experiments.add_parser(sub)

    profile = sub.add_parser('validate-agent-profile', help='Validate a reviewed agent profile')
    profile.add_argument('--agent-profile', required=True, help='Read the agent profile JSON from this path (required)')
    add_runtime_parser('browser-check', 'Verify browser sandboxing and DOM access')
    pr_review_gate.add_arguments(sub.add_parser('pr-review-gate', help='Check GitHub PR review and check readiness'))

    compile_app = sub.add_parser('compile-application-plan', help='Freeze an application plan (experimental)')
    compile_app.add_argument('--spec', required=True, help='Read the application source specification from this path (required)')
    compile_app.add_argument('--output-dir', required=True, help='Write the compiled plan and inputs to this new directory (required)')
    compile_app.add_argument('--runtime-receipt', required=True, help='Bind the runtime using this admission receipt (required)')
    selector = compile_app.add_mutually_exclusive_group(required=True)
    selector.add_argument('--endpoint', help='Bind this endpoint JSON (default: unset). Choose it or --inference-env.')
    selector.add_argument('--inference-env', help='Bind this indexed environment (default: unset). Choose it or --endpoint.')
    compile_app.add_argument('--catalog-dir', help='Use this indexed catalog (default: PI_LAB_CATALOG_DIR or per-user catalog)')

    import registry_maintenance
    registry_maintenance.add_arguments(sub, default_lock_file())
    import application_owner_cleanup
    application_owner_cleanup.add_arguments(sub, default_lock_file())
    import run_cleanup
    run_cleanup.add_arguments(sub, default_lock_file(), default_runs_dir())
    register_command_modules(sub)
    cli_defaults.add_config_option(sub)
    return p


class _VersionAction(argparse.Action):
    """Print the skill version from skill.json and exit; read only when requested."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        metadata = json.loads((ROOT / 'skill.json').read_text(encoding='utf-8'))
        print(f"pi-agent-test-env {metadata['version']}")
        parser.exit()


def register_command_modules(sub):
    """Let every module named in COMMAND_MODULES add its own subcommands.

    A module that cannot be imported, that has no register function, whose register is not
    callable or fails stops the program as a blocked run (exit code 2) that names the module and
    the class of the error; a command is never dropped silently.
    """
    import importlib
    import command_modules

    def cause(exc):  # an error without text still says what it is
        return type(exc).__name__ + (f': {exc}' if str(exc) else '')

    for name in command_modules.COMMAND_MODULES:
        try:
            module = importlib.import_module(name)
            register = module.register
        except Exception as exc:
            raise LabError(f'command module {name!r} cannot be loaded: {cause(exc)}', 'internal-error') from exc
        if not callable(register):
            raise LabError(f'command module {name!r} cannot be registered: its register is a '
                           f'{type(register).__name__}, not a function taking the subparsers', 'internal-error')
        try:
            register(sub)
        except Exception as exc:
            raise LabError(f'command module {name!r} cannot be registered: {cause(exc)}', 'internal-error') from exc


def warn_platform_features(features) -> None:
    """Say offline that a valid plan needs an ARM64 daemon; which daemon runs it is not known here."""
    if features:
        note(f'Warning: a native linux/arm64 Docker daemon is needed for {host_support.describe(features)}. `run` refuses '
             'this plan on any other daemon with feature-requires-arm64; Docker was not asked which daemon this is.')


def validate_run_args(args):
    """Refuse a `run` command line that no run could carry out, before any side effect (see run_validation)."""
    import run_validation
    return run_validation.check(sys.modules[__name__], args)


def main(argv=None):
    tokens = sys.argv[1:] if argv is None else list(argv)
    OUTPUT.update(zip(('format', 'op', 'command'), command_line(tokens)), document=False)
    root = parser()  # a command module that cannot be loaded fails here, with the format read from the exact words
    OUTPUT.update(zip(('format', 'op', 'command'), command_line(tokens, root)))
    args = root.parse_args(argv)
    OUTPUT.update(format=getattr(args, 'format', 'text'), op=args.op, document=False)
    args._explicit_options={value.split('=',1)[0] for value in (sys.argv[1:] if argv is None else argv) if value.startswith('--')}
    try:cli_defaults.apply(sys.modules[__name__],args,parser,sys.argv[1:] if argv is None else argv)
    except LabError as exc:
        if args.op == 'doctor':  # doctor has to say what is wrong: it goes on with the built-in and typed values and reports the refusal
            args._defaults_refusal = exc
        else:
            if json_output() and (document:=cli_defaults.failure_document(args,classify_failure(exc))) is not None:emit_document(document)
            raise
    return execute(args)


def command_args(tokens):
    """The arguments of a command line as main() makes them: parsed, with the defaults of files and the environment applied."""
    tokens = list(tokens)
    args = parser().parse_args(tokens)
    args._explicit_options = {value.split('=', 1)[0] for value in tokens if value.startswith('--')}
    cli_defaults.apply(sys.modules[__name__], args, parser, tokens)
    return args


def execute(args):
    """Run a parsed command whose defaults are applied; returns its exit code. main() and quickstart come here."""
    import resources;resources.describe_holder(op=args.op)
    handler = getattr(args, 'handler', None)
    if handler is not None:
        return handler(args)
    if args.op in ('run','smoke','preflight'):egress.validate_request(sys.modules[__name__],args)
    if args.op in ('registry-inspect', 'registry-recover'):
        import registry_maintenance
        return registry_maintenance.command(args)
    if args.op in ('application-owner-inspect', 'application-owner-recover'):
        import application_owner_cleanup
        return application_owner_cleanup.command(args)
    if args.op in ('leftovers', 'cleanup'):
        import run_cleanup
        return run_cleanup.command(args)
    if args.op=='compile-application-plan':
        import application_preparation
        result=application_preparation.compile_artifact(args.spec,args.output_dir,args.runtime_receipt,
            endpoint_path=args.endpoint,inference_env_id=args.inference_env,catalog_root=args.catalog_dir)
        print(json.dumps({'status':'compiled_offline','plan_sha256':result['plan']['plan_sha256'],
                          'output_dir':result['root'],'qualification':'not performed'},indent=2))
        return 0
    if args.op == 'pr-review-gate':return pr_review_gate.command(args)
    if args.op in ('validate-experiment','experiment-prepare','experiment-run','experiment-resume','experiment-export','experiment-report'):return experiments.command(args,sys.modules[__name__])
    if args.op=='validate-agent-profile':
        profile=load_agent_profile(args.agent_profile);print(json.dumps({'valid':True,'profile_id':profile['id'],'sha256':agent_profiles.identity(profile)}));return 0
    if args.op == 'validate-plan':
        path, raw = read_input(load_plan, 'invalid-plan', args.plan, max_chars=None)
        import application_contracts
        if raw.get('document_type') in ('application_plan_source','application_execution_plan'):
            if args.agent_profile or args.external_inference_bindings:raise LabError('Application inputs bind profiles and inference explicitly', 'invalid-arguments')
            final=raw['document_type']=='application_execution_plan'
            plan=(application_contracts.validate_ir(raw) if final else application_contracts.validate_source(raw))
            warn_platform_features({host_support.COMPILED_PLAN})
            print(json.dumps({'valid':True,'document_type':plan['document_type'],'stages':len(plan['stages']),
                'scope':'final_representation' if final else 'source_only_unbound_runtime_inputs',
                'plan_sha256':plan.get('plan_sha256'),'runtime_qualified':False},indent=2))
            return 0
        profile=load_agent_profile(args.agent_profile) if args.agent_profile else agent_profiles.builtin()
        plan = validate_plan(raw, path.parent,profile,external_bindings=args.external_inference_bindings)
        warn_platform_features(required_features(args, plan))
        print(json.dumps({'valid': True, 'name': plan['name'], 'agents': len(plan['agents']),
                          'checks': len(plan['checks']), 'setup': len(plan['setup'])}, indent=2))
        return 0
    if args.op == 'status':
        return cmd_status(args)
    if args.op == 'extend-budget':
        return cmd_extend_budget(args)
    if args.op == 'steer':
        return cmd_steer(args)
    if args.op == 'patch-session':
        return cmd_patch_session(args)
    if args.op == 'secrets':
        return cmd_secrets(args)
    if args.op == 'doctor':
        if getattr(args,'inference_env',None):
            import indexed_broker
            return indexed_broker.doctor(args,sys.modules[__name__])
        return cmd_doctor(args)
    if args.op == 'env':
        return lab_env.run(args, lambda path: read_input(load_endpoint, 'invalid-endpoint', checked_path(path)), note)
    if args.op in ('run','smoke'):
        if args.op=='run':
            try:
                admitted = validate_run_args(args)  # reads the plan; nothing is created before it passes
            except Exception as exc:
                if admission_diagnostic(exc) is None:
                    raise
                # A host admission or indexed-selection refusal is reported as it is by a run: BLOCKED and Remedy lines.
                return cli_failure(exc, phase='admission')
            if args.dry_run:
                import run_preview
                return run_preview.dry_run(sys.modules[__name__], args, admitted)
        return run_suite(args,smoke=args.op=='smoke')
    if args.op=='preflight' and getattr(args,'inference_env',None):
        import indexed_broker
        return indexed_broker.preflight(args,sys.modules[__name__])
    requested_policy(args)  # Validate budgets before any Docker action.
    with admission_lock(args.lock_file, args.lock_wait_seconds):
        return dispatch(args)


# Runner-owned and input errors: reported as BLOCKED (exit 2), never as internal faults.
RUNNER_ERRORS = (LabError, controls.ControlError, lab_env.EnvError, secret_store.SecretError,
                 workspace_patch.PatchError, ValueError, OSError)


def browser_check(args):
    """Independent, credential-free browser admission; no model environment required."""
    if args.profile != 'browser':
        raise LabError('browser-check requires the browser profile', 'browser-policy-invalid')
    if args.allow_browser_no_sandbox:
        raise LabError('browser-check requires verified sandboxing; the opt-out is available only for separate trusted browser runs', 'browser-policy-invalid')
    host = require_host(args)
    if not host.get('daemon_architecture') or args.platform != getattr(args, 'native_platform', None):
        raise LabError('browser-check requires the Docker daemon native platform; emulation cannot qualify native admission', 'browser-policy-invalid')
    root = checked_path(Path(args.results_dir)) / ('browser-' + uuid.uuid4().hex)
    root.mkdir(parents=True, mode=0o700)
    args._attempt_root = root
    args._attempt_identity = {'run_id': str(uuid.uuid4()), 'attempt_id': str(uuid.uuid4())}
    save(root / 'identity.json', {'schema': 2, **args._attempt_identity})
    report = {'schema': 1, 'document_type': 'browser_admission', 'status': 'BLOCKED',
              'image_reference': args.image, 'host': host, 'evidence': str(root),
              'credentials_supplied': False, 'pi_participant_invocations': 0,
              'scope': 'Browser DOM/JavaScript and sandbox admission only; no application or model qualification',
              **({'cli_defaults': args._cli_defaults} if getattr(args, '_cli_defaults', None) else {})}
    save(root / 'browser-admission.json', report)
    try:
        args.frozen_browser_security = browser_security.freeze(args, root / 'browser-security')
        report['browser_security'] = args.frozen_browser_security
        image = probe_image(args, args.image); report['image'] = image
        report['provenance'] = provenance.execution({}, image, ROOT)
        workspace = root / 'workspace'; workspace.mkdir()
        args.network = 'none'
        process = run_stage(args, image['id'], root, workspace, 'browser',
                            ['browser'] + (['--webgl'] if args.software_webgl else []), network='none', timeout=90)
        report['process'] = process
        require_started_container(process, 'preflight', 'browser')
        stdout = root / 'browser' / 'stdout.jsonl'
        observations = [untrusted.loads(line) for line in stdout.read_text().splitlines() if line.strip()]
        report['observations'] = observations
        dom = [row for row in observations if isinstance(row, dict) and row.get('browser_dom_ok') is True]
        sandbox = [row['browser_sandbox'] for row in observations if isinstance(row, dict) and isinstance(row.get('browser_sandbox'), dict)]
        passed = (process.get('exit_code') == 0 and process.get('cleanup_confirmed') is True and len(dom) == 1
                  and dom[0].get('no_browser_sandbox') is False
                  and (not args.software_webgl or dom[0].get('webgl_ok') is True)
                  and len(sandbox) == 1 and sandbox[0].get('namespace_and_seccomp_verified') is True)
        report['status'] = 'PASS' if passed else 'BLOCKED'
        if not passed:
            detail = (root / 'browser/stderr.log').read_text(errors='replace')
            report['reason'] = 'browser-sandbox-blocked' if any(s in detail for s in ('namespace', 'sys_chroot', 'No usable sandbox')) else 'browser-admission-failed'
            if report['reason'] == 'browser-sandbox-blocked':report['remedy'] = remedy(report['reason'])
    except KeyboardInterrupt:
        report['reason'] = 'cancelled'
        raise
    except (OSError, ValueError, LabError, controls.ControlError) as exc:
        code = outcomes.reason_of(exc)
        report['reason'] = code if code != reasons.INTERNAL_ERROR else 'browser-admission-failed'
        report['error_type'] = type(exc).__name__
        if isinstance(exc, ContainerStartError):
            report.update(phase=exc.phase, reason=exc.reason, remedy=exc.remedy, process=exc.process)
    finally:
        save(root / 'browser-admission.json', report)
    print(json_text(report, indent=2))
    return 0 if report['status'] == 'PASS' else 2


def dispatch(args):
    if args.op == 'browser-check':
        return browser_check(args)
    if args.op == 'ensure-image':
        emit_document(ensure_image(args))
        return 0
    if args.op == 'preflight':
        return preflight_only(args)
    return run_suite(args, smoke=args.op == 'smoke')


def _busy_holder(infrastructure, exc):
    """Name the lease holder in a host-admission-busy failure; returns its text line or ''."""
    import resources
    infrastructure.pop('holder', None)
    if infrastructure.get('reason') != 'host-admission-busy':
        return ''
    holder = infrastructure['holder'] = resources.admission_holder(exc)
    return resources.holder_text(holder) if holder is not None else ''


def classify_failure(exc, phase=None) -> dict:
    """What a command failure is: its status, reason, exit code and raw message and remedy.

    The text view, the JSON view and the stdout document all read this one classification."""
    diagnostic = admission_diagnostic(exc)
    if diagnostic is not None and phase is None:
        return {'kind': 'admission', 'status': 'BLOCKED', 'exit_code': 2, 'diagnostic': diagnostic,
                'reason': diagnostic['reason'], 'phase': None,
                'message': diagnostic.get('message', diagnostic['reason']), 'remedy': diagnostic.get('remedy')}
    fields = outcomes.failure_fields(exc, diagnostic)
    code = fields['reason']
    if diagnostic is not None or isinstance(exc, RUNNER_ERRORS):
        failure = {'kind': 'blocked', 'status': exc.status if isinstance(exc, LabError) else 'BLOCKED',
                   'exit_code': EXIT_NEEDS_SECRET if code == 'missing-secret' else 2,
                   'reason': code, 'phase': phase,
                   'message': diagnostic.get('message', code) if diagnostic is not None else str(exc),
                   'remedy': fit_command(fields['remedy']) if fields.get('remedy') else None,
                   # An exception the runner did not map to a cause keeps its class name on the terminal.
                   'unmapped': code == reasons.INTERNAL_ERROR and not isinstance(exc, (LabError, controls.ControlError))}
        if isinstance(exc, ContainerStartError):
            failure.update(phase=exc.phase, launch={'stage': exc.stage, 'process': exc.process})
        return failure
    # An unexpected exception keeps its class name on the terminal; the saved record keeps a code.
    return {'kind': 'internal', 'status': 'INTERNAL', 'exit_code': 70, 'reason': reasons.INTERNAL_ERROR, 'phase': phase,
            'message': str(exc), 'remedy': reasons.remedy(reasons.INTERNAL_ERROR), 'class': type(exc).__name__}


def with_move(message: str) -> str:
    """The message of a failure, under --format json with the sentence about a name that has moved: see giving_name."""
    return f'{message.rstrip(".")}. {OUTPUT["moved"]}' if json_output() and OUTPUT['moved'] else message


def emit_failure(exc, *, phase=None, held_by='', outcome=None, exit_code=None):
    """Print a redacted command failure and return its process exit code.

    Text: the BLOCKED or INTERNAL line and its remedy on stderr. JSON: one object on stderr.
    A note about a command that ends otherwise gives `outcome` and `exit_code`, the status and the exit code
    the command ends with: the line and the object carry them in place of the failure's own."""
    failure = classify_failure(exc, phase)
    if exit_code is not None:
        failure = {**failure, 'status': outcome or failure['status'], 'exit_code': exit_code}
    return _print_failure(exc, failure, held_by=held_by)


def _print_failure(exc, failure, *, held_by=''):
    redactor = application_credentials.Redactor(secret_store.diagnostic_secrets())

    def sanitize(text):
        return failure_text(text, redactor)

    if json_output():
        if failure['kind'] == 'admission':
            held_by = _busy_holder({**failure['diagnostic'], 'error_digest': outcomes.error_digest(exc)}, exc)
        message = failure['message'] if failure['kind'] != 'internal' else f"{failure['class']}: {failure['message']}"
        message = ' '.join(sanitize(with_move(message)).splitlines())
        if held_by:
            message = ' '.join([message, *sanitize(held_by).splitlines()])
        record = {'status': failure['status'], 'reason': failure['reason'], 'phase': failure['phase'],
                  'message': message, 'remedy': sanitize(failure['remedy']) if failure['remedy'] else None,
                  'exit_code': failure['exit_code']}
        if OUTPUT['op'] in ('ensure-image', 'preflight') and 'launch' in failure:
            record.update(failure['launch'])
        print(json_text(redactor.value(record), ensure_ascii=False), file=sys.stderr)
        return failure['exit_code']
    if failure['kind'] == 'admission':
        infrastructure = {**failure['diagnostic'], 'error_digest': outcomes.error_digest(exc)}
        held_by = _busy_holder(infrastructure, exc)
        document = {'schema': 1, 'document_type': 'admission_failure', 'status': 'BLOCKED',
                    'exit_code': 2, 'infrastructure': infrastructure}
        print(json.dumps(redactor.value(document)), file=sys.stderr)
    else:
        phase = failure['phase']
        location = f' phase={phase}' if phase and failure['kind'] == 'blocked' else ''
        if failure['kind'] == 'blocked':
            unmapped = f' ({type(exc).__name__})' if failure['unmapped'] else ''
            label = f'{failure["status"]} [{failure["reason"]}]{location}{unmapped}'
        else:
            label = f'INTERNAL [{type(exc).__name__}]'
        print(printable_line(' '.join(sanitize(f'{label}: {failure["message"]}').splitlines())), file=sys.stderr)
        if failure['kind'] == 'blocked' and failure['remedy']:
            print('Remedy: ' + printable_line(' '.join(sanitize(failure['remedy']).splitlines())), file=sys.stderr)
    if held_by:
        print(printable_lines(sanitize(held_by)), file=sys.stderr)
    if os.environ.get('PI_LAB_DEBUG') == '1':
        print(printable_lines(sanitize(''.join(traceback.format_exception(exc)))), end='', file=sys.stderr)
    return failure['exit_code']


def failure_document(op: str, failure: dict) -> dict | None:
    """The one document a command prints on stdout when it fails before printing its own (None if it prints none).

    `failure` is a classified failure: status, reason, remedy and exit_code."""
    if op == 'delegate':  # its document has fields of its own (see delegate.py)
        import delegate
        return delegate.failure_document(failure)
    kind = DOCUMENT_TYPES.get(op)
    if kind is None:
        return None
    redactor = application_credentials.Redactor(secret_store.diagnostic_secrets())
    if kind == 'run_result':
        # The same record as an evidence-free run result: status, reason and exit code of the failure.
        document = outcomes.fallback(outcomes.initial(), 'command', failure['reason'],
                                     status=failure['status'], exit_code=failure['exit_code'])
        return redactor.value(document)
    document = {'schema': 1, 'document_type': kind, 'status': failure['status'],
                'reason': failure['reason'], 'remedy': failure['remedy'] or None,
                'exit_code': failure['exit_code']}
    if 'launch' in failure:
        document.update(phase=failure['phase'], **failure['launch'])
    return redactor.value(document)


def cli_failure(exc, phase=None):
    code = emit_failure(exc, phase=phase)
    if OUTPUT['op'] and not OUTPUT['document']:
        document = failure_document(OUTPUT['op'], classify_failure(exc, phase))
        if document is not None:
            emit_document(document)
    return code


def interruption() -> dict:
    """The classified failure of a command that an interrupt or a termination signal stopped."""
    return {'kind': 'interrupted', 'status': 'INTERRUPTED', 'exit_code': 130, 'reason': 'interrupted', 'phase': None,
            'message': with_move('Interrupted'), 'remedy': reasons.remedy('interrupted')}


@secret_store.diagnostic_scope()
def cli(argv=None):
    OUTPUT.update(format='text', op=None, command=(), document=False, short_key=False, kernel_filters=False, moved=None)
    try:
        return main(argv)
    except KeyboardInterrupt:
        if json_output():
            failure = interruption()
            print(json.dumps({key: failure[key] for key in ('status', 'reason', 'phase', 'message', 'remedy', 'exit_code')}),
                  file=sys.stderr)
            if OUTPUT['op'] and not OUTPUT['document'] and (document := failure_document(OUTPUT['op'], failure)) is not None:
                emit_document(document)
        else:
            print('INTERRUPTED', file=sys.stderr)
        return 130
    except Exception as exc:
        return cli_failure(exc)


if __name__ == '__main__':
    # SIGINT works even when inherited as ignored; SIGTERM, SIGHUP (closed
    # terminal, lost SSH session) and SIGQUIT take the same cleanup path.
    resources.install_interrupt_handlers()
    sys.exit(cli())
