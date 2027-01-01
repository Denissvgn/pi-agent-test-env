"""The closed list of reason codes: what each one means and what to do about it.

A reason code is the stable, machine-readable answer to "why was this run blocked
or what failed". It is recorded as `infrastructure.reason` in `result.json`, as
`verdict.reason` for an infrastructure fault, and as `reason` in a `doctor` row.
This module is the one place that lists them. Every other module that names a
code, whether at a raise site or in a table, uses a code from `TABLE`, and a test
fails when it does not or when a listed code is used nowhere. Codes that were
published keep their exact spelling; new codes are lower case with hyphens and at
most four words. The six that predate that rule keep their underscores.

    reasons.lookup(code)             -> Reason or None
    reasons.meaning(code)            -> one line saying what the code means, '' if unknown
    reasons.remedy(code, **fields)   -> the default remedy, '' if unknown; a placeholder
                                        without a field stays visible as <name>
    reasons.attribution(code)        -> 'configuration', 'infrastructure' or 'endpoint'
    reasons.reference_table()        -> the Markdown table of skill/references/REASON-CODES.md

`python3 skill/scripts/reasons.py` prints that table. The module imports nothing
from the runner, so any tool may load it.
"""
from __future__ import annotations

import re
import sys
from types import MappingProxyType
from typing import NamedTuple

CONFIGURATION = 'configuration'
INFRASTRUCTURE = 'infrastructure'
ENDPOINT = 'endpoint'
ATTRIBUTIONS = (CONFIGURATION, INFRASTRUCTURE, ENDPOINT)
# The code of an error that carried none, and of a state the runner's own checks rule out.
INTERNAL_ERROR = 'internal-error'
# Published before the hyphen rule; these spellings are interfaces and never change.
UNDERSCORE_CODES = frozenset((
    'check_not_started', 'control_lock_busy', 'controller_lost', 'evidence_destination_unavailable',
    'evidence_finalization_failed', 'verdict_unavailable'))
MAX_WORDS = 4
_NEW_CODE = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+){0,%d}' % (MAX_WORDS - 1))


class Reason(NamedTuple):
    code: str
    attribution: str
    meaning: str
    remedy: str


_SANDBOX_HINT = ('If this command runs inside an AI agent\'s command sandbox, the sandbox (not Docker) may be '
                 'denying access: re-run the SAME command with elevated/unsandboxed execution after the user '
                 'approves it. Never mount the Docker socket into a Pi child to work around this.')
_NETWORK_SANDBOX_HINT = ('If this command runs inside an AI agent\'s command sandbox, the sandbox (not the network) may '
                         'be denying access: re-run the SAME command with elevated/unsandboxed execution after the '
                         'user approves it. Never grant a Pi child extra network access to work around this.')

TABLE = (
    Reason('admission-error', INFRASTRUCTURE,
           'A host admission failure carried no catalogued code.',
           ('Keep dependent execution stopped and inspect the admission lock and the launch '
            'registry; do not bypass the host lease.')),
    Reason('admission-lock-insecure', INFRASTRUCTURE,
           'Refusing a symlinked admission-lock file',
           ('Use the reviewed same-user admission lock outside the project. Resolve the unsafe lock '
            'path with its owner before retrying; do not delete an active lock or substitute a '
            'bypass lock.')),
    Reason('admission-lock-unavailable', INFRASTRUCTURE,
           'The admission lock could not be accessed',
           ('Check access to the reviewed admission-lock directory and file on the parent host. '
            'Preserve existing lock ownership and do not bypass the lease.')),
    Reason('host-admission-busy', INFRASTRUCTURE,
           ('Another pi-agent-test-env operation holds the host lock; wait or use '
            '--lock-wait-seconds'),
           ('Wait for the owning operation to finish, or use --lock-wait-seconds with a bounded '
            'value up to 3600. A holder record whose pid no longer exists is not a stuck lock: the '
            'kernel releases the lease when its process dies. Do not delete the lock or use another '
            'lock file to bypass admission.')),
    Reason('host-registry-capacity', INFRASTRUCTURE,
           'The bounded host launch registry has insufficient capacity',
           ('Keep dependent execution stopped. Run `registry-compact` with the same lease to '
            'archive released records that no retained ownership needs; if pending, quarantined or '
            'owner-proof records still fill the registry, resolve them with registry-recover or the '
            'owner cleanup procedure. Do not delete records by hand or bypass the host lease.')),
    Reason('host-registry-unsafe', INFRASTRUCTURE,
           'Prior owned execution cannot be safely reconciled',
           ('Keep dependent execution stopped. Inspect the owner-only launch registry and confirm '
            'owned writer absence and sensitive cleanup before requesting recovery; do not delete '
            'records or bypass the host lease. When `registry-recover` is refused as well because of a '
            'run with an application helper, such as a native tool budget (after every such run up to '
            'version 4.11.0), REGISTRY-RECOVERY.md, "When an application helper keeps the lease '
            'blocked", has the checks and the way out.')),
    Reason('gateway-state-unusable', CONFIGURATION,
           'The private directory of the inference gateway cannot be made owner-only in gateway/ of the state directory.',
           ('Make gateway/ in the state directory yours with mode 0700 (`chmod 700 <directory>`) or set '
            'PI_LAB_STATE_DIR to a shorter directory of your own; the run wrote no key.')),
    Reason('resource-policy-invalid', CONFIGURATION,
           'The resource policy or admission wait is invalid',
           ('Review the resource policy and CLI overrides against RESOURCES.md. Use finite '
            'supported limits and a lock wait in 0..3600 seconds; correct the input before '
            'dispatch.')),
    Reason('docker-cli-missing', INFRASTRUCTURE,
           'The docker command is not installed on this host.',
           ('Install Docker Desktop (macOS/Windows) or Docker Engine (Linux) on the host, then '
            're-run `doctor`.')),
    Reason('docker-context-invalid', INFRASTRUCTURE,
           'The selected Docker context does not exist or cannot be used.',
           ('Select a valid local context: `docker context ls`, then `docker context use '
            'desktop-linux` (Docker Desktop) or `default`.')),
    Reason('docker-daemon-unavailable', INFRASTRUCTURE,
           'The Docker daemon is not running or cannot be reached.',
           ('Start Docker Desktop (macOS: `open -a Docker`) or the engine (Linux: `sudo systemctl start '
            'docker`), wait until `docker info` succeeds, then re-run. Check `docker context ls` points '
            'to the local engine. ' + _SANDBOX_HINT)),
    Reason('docker-error', INFRASTRUCTURE,
           'Docker failed for a reason the runner could not classify.',
           'Run `docker info` in a terminal to see the full error. ' + _SANDBOX_HINT),
    Reason('docker-permission-denied', INFRASTRUCTURE,
           'Docker refused access to this user or sandbox.',
           (_SANDBOX_HINT + ' Outside a sandbox: make sure Docker Desktop is running as this user; on Linux '
            'add the user to the `docker` group and log in again, or use rootless Docker with '
            'DOCKER_HOST set.')),
    Reason('docker-remote', INFRASTRUCTURE,
           'The Docker daemon is remote, but bind sources must exist on the daemon host.',
           ('This runner needs a local daemon because bind sources must exist on the daemon host. '
            'Run the orchestrator on that host.')),
    Reason('docker-too-old', INFRASTRUCTURE,
           ('The Docker engine is older than 25.0, the minimum of this runner, or older than 25.0.3, which '
            '`ensure-image --from-image` needs.'),
           ('Upgrade Docker Engine or Docker Desktop to 25.0 or later, and the `docker` command itself when it '
            'is older, then re-run `doctor`. (`docker version` shows the version of the engine under Server '
            'and that of the command under Client; Docker Desktop has its own version number.) '
            '`ensure-image --from-image` needs Engine 25.0.3 or later.')),
    Reason('unsupported-engine', INFRASTRUCTURE,
           'The container engine behind the docker command is Podman, not Docker.',
           ('Install Docker Engine or Docker Desktop and make the `docker` command use it: remove the '
            'podman-docker shim, or select a Docker context or DOCKER_HOST that does not lead to Podman. '
            'Then re-run `doctor`.')),
    Reason('feature-requires-arm64', CONFIGURATION,
           'The plan or the options use a feature that only a native ARM64 Docker daemon offers.',
           ('Run on a host whose Docker daemon is native linux/arm64 (emulation with --platform does not '
            'qualify), or leave the feature named in the message out: the native tool budget fields of the '
            'plan, the compiled plan, or --browser-sandbox-policy chromium-userns.')),
    Reason('docker-unavailable', INFRASTRUCTURE,
           'Docker has no usable Linux container engine for this runner.',
           ('Switch Docker to Linux containers (Docker Desktop: use the Linux engine), then re-run '
            '`doctor`.')),
    Reason('docker-resources-unusable', INFRASTRUCTURE,
           ('Docker cannot hold the resource limits of the run: it has too little CPU or memory, does not '
            'report them, or cannot enforce a limit.'),
           ('Run `docker info` and compare its CPUs, Total Memory and WARNING lines with the message. Give '
            'Docker more CPU and memory (Docker Desktop: Settings, Resources) or raise the host_budget '
            'fractions of a --resources file; on Linux, enable the cgroup limit that is missing. Then '
            're-run `doctor --probe-image`. See RESOURCES.md.')),
    Reason('command-failed', INFRASTRUCTURE,
           'A host command that the runner needs could not be started or exited with an error.',
           ('Run the command named in the message in a terminal to see why it fails, fix the cause, '
            'then re-run; run `doctor` to check the prerequisites together.')),
    Reason('internal-error', INFRASTRUCTURE,
           ('The runner hit an unexpected error: an exception it does not map to a cause, or a state '
            'its own checks rule out.'),
           ('Re-run once with `PI_LAB_DEBUG=1` to include a traceback, keep the evidence directory '
            'and report the failure; do not retry in a loop.')),
    Reason('runtime-modified', INFRASTRUCTURE,
           ('A file of the installed skill (a runtime helper or the pinned browser policy) is missing, '
            'changed, or is not a regular reviewed file.'),
           ('Do not edit the installed skill during a run. Reinstall the skill from its reviewed '
            'source, then start a new run.')),
    Reason('tmp-not-writable', INFRASTRUCTURE,
           'The image does not give containers a writable noexec /tmp for every user id.',
           ('Use an image without a VOLUME or mount on /tmp, and a Docker Engine that honours '
            '--tmpfs; see the /tmp paragraph in references/SECURITY.md.')),
    Reason('python-version', CONFIGURATION,
           'The Python interpreter is older than the supported floor.',
           'Install Python 3.12 or later, then re-run `doctor`.'),
    Reason('platform-unsupported', CONFIGURATION,
           'The selected platform is neither linux/arm64 nor linux/amd64, or the host is native Windows.',
           ('Pass --platform linux/arm64 or linux/amd64, matching the Docker daemon and the image. On '
            'Windows, run the command inside WSL 2.')),
    Reason('root-user-refused', CONFIGURATION,
           'The runner was started as root without an explicit non-zero --uid.',
           ('Run as a non-root host user, or pass a non-zero --uid and prepare the ownership of the '
            'evidence and project directories.')),
    Reason('path-unsupported', CONFIGURATION,
           'A path contains a comma or a newline, which Docker bind specifications cannot carry.',
           'Move the project or evidence directory to a path without commas or newlines.'),
    Reason('path-inside-project', CONFIGURATION,
           ('A path the runner owns (lock file, control or runtime directory) lies inside the '
            'project, where agents could change it.'),
           ('Keep the lock file, the secret store and the evidence directory outside the project; '
            'pass a path outside it with --lock-file, --secrets-dir or --results-dir.')),
    Reason('symlink-refused', CONFIGURATION,
           'A runner directory, record or control channel is a symbolic link or not a regular file of this user.',
           ('Replace the link with a real directory or file owned by this user, or pass another '
            'path, then re-run.')),
    Reason('image-missing', CONFIGURATION,
           'The selected image is not present locally or could not be reused.',
           ('Reuse or build the image: `python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image --image '
            '{image} --policy auto --pi-version RELEASE`, with the Pi release that the image is for; references/SUPPORT.md lists the releases.')),
    Reason('image-incompatible', CONFIGURATION,
           ('The image reports validator packages that the selected Pi release does not review, or a layered '
            'image does not keep what its base has.'),
           ('The image installs a validator package (TypeBox or pi-schema) at a version the '
            'selected Pi release does not review, or its probe did not report them. Rebuild with '
            '`ensure-image --policy build` from the bundled Dockerfile, or select an image built '
            'for this exact Pi release; do not bypass admission.')),
    Reason('image-platform-mismatch', CONFIGURATION,
           'The image was built for another platform than the one selected.',
           ('Select an image built for the platform of --platform, or pass the platform the image '
            'was built for.')),
    Reason('image-unsafe', CONFIGURATION,
           ('The image declares volumes, the reserved application-credential namespace or a baked '
            'credential.'),
           ('Build a clean image from the bundled Dockerfile: no VOLUME entries, no PI_APP_* '
            'variables and no key in its environment.')),
    Reason('image-contract-violated', CONFIGURATION,
           'The image does not meet a clause of the image contract that the probe checks.',
           ('Read the clause, the path and the mode in the message and change the image as the clause says; '
            'references/IMAGE-CONTRACT.md lists every clause. The probe helper comes from the skill, so '
            'a rebuild is only needed when the image itself is at fault.')),
    Reason('image-build-failed', INFRASTRUCTURE,
           'The bounded image build was refused, failed or ran past its wall-time budget.',
           ('Read the build output printed above the message; under `quickstart --format json` its last lines '
            'are in `build_output` of the image step. Check that Docker can download the packages, '
            'that the disk has free space and that Docker has the CPU and memory of the build policy, then '
            're-run `ensure-image`; raise --build-timeout if the build ran out of time.')),
    Reason('image-probe-failed', CONFIGURATION,
           'The capability probe of the image failed or did not report valid JSON.',
           ('Read the probe error in the message, rebuild the image with `ensure-image --policy '
            'build` or select another image, then re-run.')),
    Reason('invalid-build-input', CONFIGURATION,
           ('An image build request has no verified Pi version, an invalid package spec or an '
            'unsafe Dockerfile or context.'),
           ('Pass --pi-version with an exact version, valid --apt-package specs, and a reviewed '
            'Dockerfile with a dedicated build context that is not / or your home directory.')),
    Reason('invalid-layer-dockerfile', CONFIGURATION,
           ('A layered build cannot start: the Dockerfile does not begin with `FROM pi-base`, or an option '
            'chooses what the base image already decides.'),
           ('Make `FROM pi-base` the first FROM of the file and leave out --base-image, --pi-version and '
            '--apt-package: the image named by --from-image brings Pi and the baseline tools, and a RUN line '
            'installs the rest.')),
    Reason('invalid-environment-file', CONFIGURATION,
           'The --environment file for the image probe is not valid.',
           ('Fix the file to match schema 1 (required_commands and at most 12 probes with the '
            'documented fields); see references/PROJECTS.md.')),
    Reason('unsupported-pi-release', CONFIGURATION,
           'The image or request names a Pi release that is not reviewed for this runner.',
           ('Select an explicitly reviewed Pi {releases} native image. Verify the observed version and '
            'contract; do not bypass admission or fall back to another release.')),
    Reason('unsupported-pi-settings', CONFIGURATION,
           'The endpoint settings are not supported by the selected Pi release.',
           ('Review PI-COMPATIBILITY.md; omit numeric reasoning budgets for this profile or qualify '
            'the explicitly selected release.')),
    Reason('unsupported-event-contract', CONFIGURATION,
           'The event contract is not the one the reviewed Pi release requires.',
           ('Use the agent_settled event contract; process-exit completion is historical inspection '
            'only.')),
    Reason('invalid-agent-profile', CONFIGURATION,
           'The --agent-profile file is missing, unreadable or not a valid profile.',
           ('Check the file with `python3 "$SKILL_DIR/scripts/pi_lab.py" validate-agent-profile '
            '--agent-profile FILE`, fix what it reports, or omit --agent-profile.')),
    Reason('unsupported-agent-profile', CONFIGURATION,
           'The agent profile is not supported by the selected Pi release.',
           ('Choose a profile that the selected release admits (see AGENT-PROFILES.md) or omit '
            '--agent-profile.')),
    Reason('invalid-plan', CONFIGURATION,
           'The plan file or one of its fields is not valid.',
           ('Fix the field named in the message so the plan matches the plan schema in '
            'TEST-CONTRACT.md, then run `validate-plan` before `run`.')),
    Reason('invalid-arguments', CONFIGURATION,
           'The command line asks for something the command does not support.',
           ('Read the message, correct the command line and run it again. '
            '`python3 "$SKILL_DIR/scripts/pi_lab.py" {command} --help` lists the options of a command.')),
    Reason('interrupted', CONFIGURATION,
           'The command was stopped by an interrupt (Ctrl-C) or by SIGTERM, SIGHUP or SIGQUIT before it finished.',
           'Run the command again. For an interrupted run, `leftovers` lists what it left behind.'),
    Reason('invalid-defaults', CONFIGURATION,
           'A defaults file, a PI_LAB_ variable or a --config option is not valid, or names something it may not set.',
           ('Fix the file or the variable that the message names, or pass the option on the command line, which '
            'wins over both. `doctor` reports the refusal and goes on with the built-in and typed values, and '
            'PI_LAB_NO_DEFAULTS=1 makes one command read no file and no variable; `defaults show` stops at the same '
            'refusal until the file is valid, then prints what is in effect and where each value comes from. A project '
            'file (pi-lab.json) may set only profile, resources and exclude; the image, the platform, the network, '
            'the results directory, host_gateway and the session come from you.')),
    Reason('dry-run-unsupported', CONFIGURATION,
           'A dry run cannot show this run without contacting the host, so it shows nothing.',
           ('Run without --dry-run, or check the plan with `validate-plan`. A dry run cannot show a '
            'compiled plan, indexed inference (--inference-env or a schema-2 plan), an endpoint-only '
            'network, native tool budgets or the chromium-userns browser policy: each depends on '
            'resources that exist only when the run starts.')),
    Reason('invalid-project', CONFIGURATION,
           'The project path is not a usable project directory.',
           'Pass a project directory that is neither / nor your complete home directory.'),
    Reason('project-missing', CONFIGURATION,
           'A file or directory the plan requires is missing from the project.',
           ('Create the path in the project, or adapt required_paths, protected_paths and the stage '
            'cwd values of the plan.')),
    Reason('project-unreadable', CONFIGURATION,
           'A file or directory of the project cannot be read, so the project cannot be copied or hashed.',
           ('Fix the permissions of the path named in the message, then re-run. An --exclude pattern helps '
            'only for a directory: the hashes of the project cover excluded files too.')),
    Reason('too-many-links', CONFIGURATION,
           'The protected paths hold links to more targets than the runner can guard.',
           ('Protect fewer paths, or remove or replace the links below the protected paths, then '
            're-run; a run is never started with only part of the protected set guarded.')),
    Reason('protected-record-too-large', CONFIGURATION,
           'The protected input record exceeds its size limit.',
           'Protect fewer paths or use a smaller workspace, then re-run.'),
    Reason('protected-record-invalid', INFRASTRUCTURE,
           'A protected input record cannot be read or uses an invalid format.',
           'Inspect the named record and report the runner error.'),
    Reason('project-too-large', CONFIGURATION,
           'The project copy exceeds the size limit.',
           ('Add --exclude patterns for generated or vendored files, stage a smaller checkout, or '
            'raise --max-project-mb if the host can afford it.')),
    Reason('owner-proof-workspace-unsupported', CONFIGURATION,
           'The initial workspace cannot be recorded by the application helper owner proof.',
           ('Fix the reported path or its read access, or reduce the copied tree with --exclude or a smaller checkout, '
            'then rerun using the same lease.')),
    Reason('network-not-allowed', CONFIGURATION,
           'A setup or check stage asks for network access that was not allowed.',
           ('Review the stage and pass --allow-setup-network or --allow-check-network only if it '
            'must reach the network.')),
    Reason('in-place-inspection-error', CONFIGURATION,
           'The runner could not inspect an entry of the project for --in-place.',
           ('Restore inspection access or use an isolated snapshot; no writable project stage '
            'started.')),
    Reason('in-place-linked-entry', CONFIGURATION,
           'The project holds a symbolic link or hard link and --in-place was requested.',
           'Remove the link or use an isolated snapshot instead of --in-place.'),
    Reason('application-credentials', CONFIGURATION,
           ('An application credential could not be resolved or would be visible to a stage that '
            'must not hold it.'),
           ('Map each PI_APP_* variable to a name in the host secret store, assign it to an agent '
            'stage, and keep credential values out of the project and the plan.')),
    Reason('budget-override-invalid', CONFIGURATION,
           'A budget override is out of range or conflicts with the plan.',
           ('Use integers from 1 to the documented maximum for --max-turns, --max-total-tokens and '
            '--agent-timeout-seconds; do not combine them with a compiled plan or a conflicting '
            'native tool budget.')),
    Reason('isolation-probe-failed', CONFIGURATION,
           'The filesystem isolation probe failed in the selected image.',
           ('Read boundary/stderr.log in the evidence directory; select an image and Docker engine '
            'that pass the isolation probe.')),
    Reason('preflight-failed', ENDPOINT,
           'The model endpoint preflight failed, and no other code names the cause.',
           ('Read preflight/stderr.log in the evidence directory, check the endpoint with `env '
            'check`, then re-run; no fallback model is used.')),
    Reason('browser-probe-failed', CONFIGURATION,
           'The real Chromium smoke stage failed.',
           ('Read browser/stderr.log in the evidence directory; do not disable the Chromium '
            'sandbox, see BROWSER.md.')),
    Reason('browser-policy-invalid', CONFIGURATION,
           'The browser profile or sandbox policy is not valid for this command or platform.',
           ('Use the browser profile with verified sandboxing on the native platform of the Docker '
            'daemon; see BROWSER.md.')),
    Reason('browser-sandbox-blocked', CONFIGURATION,
           'Chromium could not start with its sandbox in the selected image and policy.',
           ('Review BROWSER.md and the explicit chromium-userns policy. Qualify it with '
            'browser-check on the selected native image, then freeze a new admitted run. Do not '
            'disable Chromium sandboxing, add capabilities or silently change a frozen campaign.')),
    Reason('browser-admission-failed', INFRASTRUCTURE,
           'The browser admission stage ended without a verified browser and sandbox.',
           ('Read browser/stderr.log in the evidence directory and repeat `browser-check` on the '
            'selected native image; do not disable the Chromium sandbox.')),
    Reason('setup-failed', CONFIGURATION,
           'A setup command of the plan failed.',
           ('Read the log of the setup stage named in the message, fix the command or the project '
            'and re-run.')),
    Reason('check_not_started', INFRASTRUCTURE,
           'A check stage never started, so its result is unknown.',
           ('Read the log directory of the check in the evidence, fix the launch problem (Docker, '
            "the image or its limits) and run again; the agent's work is not the cause.")),
    Reason('invalid-stage-control', CONFIGURATION,
           'A stage control command names an unknown, ambiguous or finished stage.',
           'Run `status` for the run, pick a running stage and pass its label with --stage.'),
    Reason('unsafe-workspace-patch', CONFIGURATION,
           'A workspace patch was refused as unsafe.',
           'Send only reviewed, regular-file changes inside the workspace, then try again.'),
    Reason('budget-update-refused', CONFIGURATION,
           'The budget update was refused as invalid, late or stale.',
           ('Run `status` for the current budget revision and limits, then send a larger finite '
            'value while the stage is still running.')),
    Reason('steering-refused', CONFIGURATION,
           'The steering message is empty or too large.',
           'Send a non-empty message of at most 128 KiB.'),
    Reason('run-not-found', CONFIGURATION,
           'No run exists in the results directory, or the results directory cannot be read.',
           ('Pass --run with an existing run directory or --results-dir with the directory that '
            'holds runs.')),
    Reason('cleanup-lease-mismatch', CONFIGURATION,
           ('The run was admitted under another host lease than the one cleanup was given, so cleanup '
            'cannot tell whether the supervisor of the run is still active.'),
           'Repeat cleanup with --lock-file set to the lease that the message names.'),
    Reason('accounting-unavailable', INFRASTRUCTURE,
           ('Ownership or budget accounting of a stage is unavailable or unconfirmed, so the runner '
            'cannot say what the stage used or may use.'),
           ('Do not extend the budget or retry the stage. Keep the evidence directory, read the stage '
            'records in it, and start a new authorized attempt.')),
    Reason('invalid-experiment', CONFIGURATION,
           ('An experiment definition is not valid, or the command does not fit the prepared experiment.'),
           ('Read the message. Correct the definition (see EXPERIMENTS.md) and check it with '
            '`validate-experiment`, or take the step the message names: a new --experiment-dir, '
            '`experiment-resume`, or a new `experiment-prepare`.')),
    Reason('experiment-busy', INFRASTRUCTURE,
           'Another controller holds the lease of this experiment.',
           ('Wait until the other controller ends, or stop it. A lease of a process that no longer exists '
            'is released by the kernel; never delete the lease file.')),
    Reason('experiment-state-unsafe', INFRASTRUCTURE,
           ('A record, sealed result or cleanup state of an experiment is missing, changed or unconfirmed, '
            'so it cannot be trusted.'),
           ('Keep dependent execution stopped and never replace or edit a sealed result. Restore the '
            'experiment directory from its source, confirm that no writer container is left, then use '
            '`experiment-resume`, or prepare a new experiment.')),
    Reason('session-unusable', INFRASTRUCTURE,
           'The Pi session of a stage cannot be read or continued safely.',
           ('Do not edit or move session files under the run directory; start a new attempt instead '
            'of continuing this stage.')),
    Reason('control_lock_busy', INFRASTRUCTURE,
           'A control-plane lock stayed held for longer than the bounded wait.',
           ('Find the process that holds the lock (a stopped steer, extend-budget or patch '
            'command), end it and try again.')),
    Reason('endpoint-unreachable', ENDPOINT,
           'The model server could not be reached.',
           ('Check the model server is running and listens on the LAN interface, the firewall allows the '
            'port, and the base_url host/port are right. Inside Docker, localhost and 127.0.0.1 are the '
            'container itself: reach a server on this host as host.docker.internal, on Linux with --host-gateway. '
            + _NETWORK_SANDBOX_HINT)),
    Reason('endpoint-redirected', ENDPOINT,
           'The model server answered with a redirect, which is never followed because the key would go with it.',
           ('Put the final address of the server into base_url, and into host_base_url when it is set. A '
            'redirect to another host or to a login page often means that the address belongs to a web '
            'interface or a gateway and not to the API.')),
    Reason('endpoint-auth-failed', ENDPOINT,
           'The model server rejected the key.',
           ('The server rejected the key. Store the correct one: `python3 '
            '"$SKILL_DIR/scripts/pi_lab.py" secrets set {name}`.')),
    Reason('endpoint-error', ENDPOINT,
           'The model server returned errors that the retry policy did not absorb.',
           ('Read the server log, fix the cause or try again later; do not fall back to another '
            'model.')),
    Reason('chat-failed', ENDPOINT,
           'The chat completion check against the model server failed.',
           ('Check that the server answers a /chat/completions request for the exact model, then '
            'run `env check` again.')),
    Reason('model-not-found', CONFIGURATION,
           'The exact model ID is not listed by the server.',
           ('The exact model ID is not in /v1/models. Load it on the server, or correct `model` in '
            'the endpoint file. No fallback model is allowed.')),
    Reason('invalid-endpoint', CONFIGURATION,
           'The endpoint definition is not valid.',
           ('Fix the field named in the message in the endpoint file; see PROJECTS.md for the '
            'accepted fields. The variable of the key (api_key_env, or the credential name of a catalog '
            'entry) is PI_API_KEY or a name that ends with _API_KEY or _TOKEN.')),
    Reason('invalid-base-url', CONFIGURATION,
           ('The base URL is not an http(s) URL that ends in /v1 without credentials, query or '
            'fragment.'),
           'Pass a base URL of the form scheme, host, optional port and /v1, without credentials, query or fragment.'),
    Reason('base-url-loopback', CONFIGURATION,
           'The base URL of the saved model environment is a loopback address, which inside Docker is the container.',
           ('Pass host.docker.internal with the same port as the host of --base-url, on Linux together with '
            '--host-gateway, and keep the loopback address as --host-base-url.')),
    Reason('context-unknown', CONFIGURATION,
           'The context window of the model is not given and the server does not report it.',
           ('Pass the loaded context window to `env save` with --context-window. '
            'Use --max-tokens to set the reply cap explicitly.')),
    Reason('context-too-small', CONFIGURATION,
           'The context window of the model is smaller than the endpoint requires.',
           ('Load the model with a larger context window or lower context_window and max_tokens in '
            'the endpoint file.')),
    Reason('missing-secret', CONFIGURATION,
           'The endpoint key is set neither in the environment nor in the secret store.',
           ('Store the key once with hidden terminal input: `python3 "$SKILL_DIR/scripts/pi_lab.py" '
            'secrets set {name}` (the user types it; it is never shown or written to the project). '
            'Or export {name} in the parent shell, or pipe it: `<password-manager command> | '
            'python3 "$SKILL_DIR/scripts/pi_lab.py" secrets set {name} --stdin`. Never ask the user '
            'to paste a key into chat.')),
    Reason('invalid-secret', CONFIGURATION,
           'A secret name or value, or the way it is supplied, is not acceptable.',
           ('Use a name like UNSLOTH_API_KEY, a single-line key without whitespace, and either a '
            'terminal for hidden input or --stdin with piped input.')),
    Reason('secret-store-insecure', CONFIGURATION,
           'The secret store is not owner-only, is a symbolic link, lies inside the project or cannot be read or written to by you.',
           ('Run the command the message names: `chmod 700 <store>` for the directory, `chmod 600 <file>` for a '
            'key, `chmod u+w <store>` for a store that you cannot store a key in. Store and keys must belong to you and '
            'not be symbolic links; store a linked key again with `secrets set`.')),
    Reason('environment-missing', CONFIGURATION,
           'No saved model environment exists.',
           ('No saved model environment. Ask the user for the server base URL, run `env discover`, '
            'let the user choose a model, and `env save`.')),
    Reason('environment-no-environment', CONFIGURATION,
           'No saved model environment exists.',
           ('No saved model environment. Ask the user for the server base URL, run `env discover`, '
            'let the user choose a model, and `env save`.')),
    Reason('environment-needs-confirmation', CONFIGURATION,
           'The saved model environment is not confirmed in this session.',
           ('Show the saved environment to the user; on approval run `env confirm --session ID`, '
            'otherwise run discover/save for a new one.')),
    Reason('environment-needs-session', CONFIGURATION,
           'A saved environment command needs a session id.',
           'Run `env new-session`, keep the id for this conversation and pass --session ID.'),
    Reason('environment-broken', CONFIGURATION,
           'The saved model environment fails its live check.',
           ('The saved environment fails its live check. Tell the user the reason and ask whether '
            'to fix the variable or set up a new environment.')),
    Reason('environment-corrupt', CONFIGURATION,
           'The saved model environment file is unreadable or malformed.',
           ('Remove the saved environment with `env clear` and set it up again with `env discover` '
            'and `env save`. When the message says that a folder or file cannot be reached, `env clear` cannot remove it: '
            'run the chmod that the failure names first.')),
    Reason('environment-invalid-input', CONFIGURATION,
           'An input for the saved model environment is not valid.',
           'Correct the value named in the message and run the environment command again.'),
    Reason('confirmation-conflict', CONFIGURATION,
           'A confirmation for this environment already exists.',
           ('Run `env status --session ID` to see the confirmation; save the environment again if '
            'its configuration changed.')),
    Reason('confirmation-invalid', CONFIGURATION,
           'The confirmation record is invalid or its directory is not safe.',
           ('Run `env confirm --session ID` again; if it persists, remove the confirmation '
            'directory that the message names.')),
    Reason('invalid-session', CONFIGURATION,
           'The session id is not valid.',
           ('Use a session id of 1 to 64 letters, digits, dots, underscores or hyphens, as `env '
            'new-session` prints.')),
    Reason('missing-session', CONFIGURATION,
           'The command needs a session id and none was given.',
           'Run `env new-session`, keep the id for this conversation and pass --session ID.'),
    Reason('catalog-insecure', CONFIGURATION,
           'The inference catalog is not an owner-only set of regular, singly linked files.',
           'Use an owner-only catalog of regular, singly linked files.'),
    Reason('catalog-invalid', CONFIGURATION,
           'The inference catalog does not follow its documented schema or bounds.',
           'Repair the bounded catalog using the documented schema.'),
    Reason('credential-unavailable', CONFIGURATION,
           'The credential source named for an inference environment cannot be read.',
           'Configure the explicitly selected credential source securely.'),
    Reason('environment-configuration-changed', CONFIGURATION,
           'The selected inference environment changed after it was confirmed.',
           'Confirm the new configuration and prepare a fresh execution.'),
    Reason('environment-index-stale', CONFIGURATION,
           'The inference catalog changed since it was listed.',
           'List the catalog again and select the intended named environment.'),
    Reason('environment-not-found', CONFIGURATION,
           'No inference environment with the selected name exists.',
           'Select an existing named inference environment.'),
    Reason('environment-revoked', CONFIGURATION,
           'The selected inference environment was revoked.',
           'Select and confirm an active environment; retain existing sealed results.'),
    Reason('environment-unconfirmed', CONFIGURATION,
           'The selected inference environment is not confirmed in this session.',
           'Confirm the selected environment in this session before execution.'),
    Reason('inference-authority-changed', CONFIGURATION,
           'The authority for the selected credential source changed after preparation.',
           'Reauthorize the selected credential source and prepare a fresh execution.'),
    Reason('inference-configuration-secret', CONFIGURATION,
           'An inference configuration holds a secret value instead of a credential reference.',
           'Use nonsecret configuration values and named credential references only.'),
    Reason('inference-input-unsafe', CONFIGURATION,
           'A project, plan or configuration input holds a credential or cannot be inspected.',
           'Use inspectable, credential-free projects, plans and configuration inputs.'),
    Reason('inference-quarantined', INFRASTRUCTURE,
           ('An upstream inference request ended in an uncertain state, so the gateway stopped '
            'admitting.'),
           'Reconcile upstream uncertainty before new inference admission.'),
    Reason('inference-queue-expired', INFRASTRUCTURE,
           'The frozen inference queue budget ran out before the stage was admitted.',
           'Inspect the frozen queue budget; prepare an explicitly approved adjustment.'),
    Reason('selection-conflict', CONFIGURATION,
           'An agent stage binding has more than one owner.',
           'Choose one explicit owner for each agent stage binding.'),
    Reason('transient-retries-unsupported', CONFIGURATION,
           'transient_retries was set on an endpoint that is served through the indexed gateway.',
           ('Omit transient_retries: the indexed gateway quarantines an uncertain upstream request, '
            'so retries apply only to direct endpoints.')),
    Reason('unsupported-api-adapter', CONFIGURATION,
           ('The inference environment selects an API adapter that is not reviewed for this Pi '
            'release.'),
           'Select the reviewed Chat Completions adapter for the exact Pi release.'),
    Reason('egress-cleanup-unconfirmed', INFRASTRUCTURE,
           'A network or relay container of endpoint-only mode was not confirmed removed.',
           ('Run `docker ps -a` and `docker network ls` with the filter '
            'label=org.pi-agent-test-env.egress and remove what is listed, or start any run under '
            'the same host lock: the ownership registry reconciles its own leftovers.')),
    Reason('egress-not-contained', INFRASTRUCTURE,
           'The containment proof of endpoint-only mode failed, so no key entered a container.',
           ('No key entered a container. Read network.proof in the run record, or run `doctor '
            '--egress-proof`, to see which probe reached what. If the network could not be created '
            '(network_create), check that Docker has its macvlan network driver; on Linux it '
            'needs the kernel modules macvlan and dummy. When the message says that Docker reports '
            'no seccomp support, the mode was refused before the proof: use an engine whose '
            'kernel supports seccomp. Do not use endpoint-only on this '
            'Docker engine until the proof passes; update Docker, or choose another network mode '
            'knowing that it does not restrict destinations.')),
    Reason('egress-proof-unavailable', INFRASTRUCTURE,
           'The containment proof of endpoint-only mode could not run.',
           ('Run `doctor` without --egress-proof to check Docker and the image, then repeat the '
            'proof with an admitted local image.')),
    Reason('egress-relay-exited', INFRASTRUCTURE,
           'The relay container of endpoint-only mode stopped while stages were running.',
           ('The relay between the stage containers and the model endpoint is not running. Read '
            'egress/relay.log in the run directory and start a new run; no stage is started without '
            'the relay.')),
    Reason('egress-route-unsupported', CONFIGURATION,
           'The endpoint address cannot be relayed in endpoint-only mode.',
           ('Give the endpoint a host name in base_url (for a server on this host: '
            'host.docker.internal, with --host-gateway on Linux). An https URL with an IP literal '
            'cannot be relayed without failing the certificate check, and a loopback address means '
            'the container itself.')),
    Reason('feature-conflict', CONFIGURATION,
           'Endpoint-only mode was combined with a feature that manages its own networks.',
           ('Use --network endpoint-only only with a plain run, smoke, preflight or a serial '
            'schema-1 experiment and an explicit or saved endpoint. --inference-env and indexed or '
            'parallel execution, compiled application plans and native tool budgets manage their '
            'own networks: keep --network bridge for them.')),
    Reason('network-mode-refused', CONFIGURATION,
           'The selected Docker network mode is not allowed.',
           ('Use --network none, bridge, endpoint-only or the name of an existing user-defined '
            'Docker network. host and container:<id> remove the network boundary of the child; they '
            'are accepted only with --allow-host-network after reading SECURITY.md.')),
    Reason('controller_lost', INFRASTRUCTURE,
           'The supervising controller of the run was lost.',
           ('Check whether the parent process was stopped or its terminal closed, then start a new '
            'run; the recorded evidence of stages that finished stays valid.')),
    Reason('evidence_destination_unavailable', INFRASTRUCTURE,
           'The evidence directory could not be created or written.',
           ('Pass --results-dir with a writable directory outside the project, with free space, '
            'then re-run.')),
    Reason('evidence_finalization_failed', INFRASTRUCTURE,
           'The result file could not be sealed.',
           ('Check free space and permissions of the evidence directory; the run record that was '
            'saved remains, and a new run is needed.')),
    Reason('unclassified', INFRASTRUCTURE,
           'A failed record matched no documented outcome, so it is not blamed on the model.',
           'Read result.json and the stage logs, then report the record as a runner defect.'),
    Reason('verdict_unavailable', INFRASTRUCTURE,
           'The verdict could not be derived from a malformed record.',
           ('Read result.json directly; the record is malformed and should be reported as a runner '
            'defect.')),
    Reason('check-invalid', CONFIGURATION,
           'A --check value is empty or is not a valid command.',
           'Pass one program and its arguments, for example --check "python3 -m unittest discover -s tests".'),
    Reason('check-required', CONFIGURATION,
           'No check was given and the project kind has no default check.',
           'Pass --check COMMAND, for example --check "python3 -m unittest discover -s tests".'),
    Reason('check-shell-syntax', CONFIGURATION,
           'A --check value needs a shell, which checks never use.',
           ('Pass one program and its arguments, or repeat --check for several commands; put pipes '
            'and redirects in a script, and variables and wildcards in single quotes to pass them on '
            'literally.')),
    Reason('output-exists', CONFIGURATION,
           'The output file already exists and is not overwritten.',
           'Choose another --output or remove the existing file.'),
    Reason('output-invalid', CONFIGURATION,
           'The output file cannot be created.',
           'Choose an --output in an existing, writable directory.'),
    Reason('project-invalid', CONFIGURATION,
           'The --project path is not a directory.',
           'Pass the project directory with --project.'),
    Reason('protect-invalid', CONFIGURATION,
           'A --protect path does not exist in the project or leaves it.',
           'Pass paths relative to the project that exist and stay inside it.'),
    Reason('task-invalid', CONFIGURATION,
           'The task text is empty, too large or not UTF-8 text.',
           'Pass a non-empty UTF-8 task of at most 100000 bytes with --task or --task-file.'),
    Reason('run-not-sealed', CONFIGURATION,
           'The run has no sealed result, so its change is not final.',
           'Wait for the run to end (`status --watch`), or name a finished run with --run.'),
    Reason('run-not-passed', CONFIGURATION,
           'The run did not end as PASS, so its change is not applied by default.',
           ('Read the result and the diff of the run. Pass --allow-failed only if you want this change '
            'although the run did not pass.')),
    Reason('run-not-applicable', CONFIGURATION,
           'The run left no separate change to show or apply, for example because it ran in place.',
           ('Name a run that worked on a copy of a project and reached its change record. The files of an '
            'in-place run are already in the project.')),
    Reason('run-owner-proof', CONFIGURATION,
           ('An owner proof in the host registry covers every file of the run directory, or whether one '
            'does cannot be told; a record that apply wrote there would stop later runs under that lease '
            'from starting.'),
           ('Leave the run directory as it is. Write the change to a file with `diff --patch FILE` and '
            'apply that patch to the project yourself, for example with `git apply FILE`.')),
    Reason('change-record-invalid', CONFIGURATION,
           'A record of the run that describes its change is missing, damaged or contradicts itself.',
           'Do not use this run directory; run the plan again.'),
    Reason('workspace-changed', CONFIGURATION,
           'The copy in the run directory is no longer what the run recorded.',
           ('Something changed workspace/ after the run ended. Run the plan again, or compare and copy '
            'the files yourself.')),
    Reason('project-changed', CONFIGURATION,
           'The project is not in the state that the run copied.',
           ('Restore the state that the run started from, for example with your version control, or run '
            'the plan again on the project as it is now. A change that was already applied reports this too.')),
    Reason('project-busy', INFRASTRUCTURE,
           'Another apply is writing to this project.',
           'Wait until the other apply has ended, then try again.'),
    Reason('protected-path', CONFIGURATION,
           'The change touches a path that the plan protects.',
           ('Review the change and make it in the project yourself if you want it. No option applies a '
            'change to a protected path.')),
    Reason('unsafe-change-path', CONFIGURATION,
           ('The change names a path or a link that could leave the project, a reserved directory, or two '
            'spellings of one path.'),
           ('Nothing of this change is applied. Review the path that the message names and make that part '
            'of the change yourself.')),
    Reason('uncopied-path-exists', CONFIGURATION,
           'The change would replace something in the project that the run never copied.',
           ('Compare the two versions yourself, or move the path that the message names out of the project '
            'and run the plan again.')),
    Reason('confirmation-required', CONFIGURATION,
           'The change was not confirmed.',
           'Read the list that `apply --check` prints, then pass --yes or answer y on a terminal.'),
    Reason('apply-failed', INFRASTRUCTURE,
           'The change could not be written completely.',
           ('Read apply.json in the run directory: it lists what was applied and what was not. Fix the '
            'cause in the message and restore the project with your version control before you try again.')),
    Reason('run-busy', INFRASTRUCTURE,
           'Another `runs prune` works in this results directory, or `runs prune` is removing the run that apply was given.',
           ('Wait until the other command has ended, then repeat this one. If `runs prune` removed the run, '
            'it is gone: run the plan again.')),
    Reason('prune-incomplete', INFRASTRUCTURE,
           'A run that `runs prune` selected could not be removed completely, or a removal that was cut short could not be finished.',
           ('Repeat `runs prune --yes`: a run that is only partly removed is hidden and has lost its seal, and the next '
            'prune finishes it. If the same row fails again, fix the cause that it names, or remove the directory that '
            '`left` names yourself. A run that changed meanwhile is not an '
            'error: it is listed under skipped.')),
    Reason('package-integrity', CONFIGURATION,
           'The installed skill files differ from MANIFEST.sha256, or the manifest is missing or damaged.',
           ('Reinstall the skill from a release archive, then re-run `doctor`. A source tree that is not a '
            'release may differ from its manifest; files you changed on purpose are reported here and do not stop a run.')),
    Reason('state-directory-earlier-name', CONFIGURATION,
           'A per-user state or configuration directory has the earlier name, or both names exist.',
           ('Follow the remedy of the doctor row for your case. Never rename, move or delete either directory or create '
            'the current-name one by hand. Details: references/HARNESSES.md, "Earlier and current names".')),
    Reason('gateway-python-unsupported', INFRASTRUCTURE,
           'The Python of the image lacks private http.client members that the inference gateway uses.',
           ('Rebuild the image from the bundled Dockerfile so that it ships a supported Python, then run '
            '`ensure-image` again. The message names the missing members and the Python version.')),
)


def _checked(table):
    seen = {}
    for row in table:
        if not isinstance(row, Reason) or row.attribution not in ATTRIBUTIONS:
            raise ValueError(f'Malformed reason entry: {row!r}')
        if row.code in seen:
            raise ValueError(f'Duplicate reason code: {row.code}')
        if row.code not in UNDERSCORE_CODES and not _NEW_CODE.fullmatch(row.code):
            raise ValueError(f'Reason code is not lower case with hyphens and at most {MAX_WORDS} words: {row.code}')
        if not row.meaning or not row.remedy or '\n' in row.meaning or '\n' in row.remedy:
            raise ValueError(f'Reason {row.code} needs a one-line meaning and a one-line remedy')
        seen[row.code] = row
    return MappingProxyType(seen)


BY_CODE = _checked(TABLE)
CODES = frozenset(BY_CODE)


def lookup(code):
    """The table row of `code`, or None for anything that is not a listed code (including non-strings)."""
    return BY_CODE.get(code) if isinstance(code, str) else None


def meaning(code) -> str:
    row = lookup(code)
    return row.meaning if row else ''


def attribution(code) -> str:
    row = lookup(code)
    return row.attribution if row else ''


def remedy(code, **fields) -> str:
    """The default remedy of `code`. A placeholder with no field shows as <name>."""
    row = lookup(code)
    if row is None:
        return ''
    return re.sub(r'\{(\w+)\}', lambda m: str(fields.get(m.group(1), '<' + m.group(1) + '>')), row.remedy)


def codes_with(kind):
    """The codes of one attribution, as a frozenset."""
    return frozenset(row.code for row in TABLE if row.attribution == kind)


def reference_table() -> str:
    """The Markdown table that skill/references/REASON-CODES.md carries, sorted by code.

    `python3 "$SKILL_DIR/scripts/pi_lab.py"` shows as `pi_lab.py`, as the page says."""
    def cell(text):
        return text.replace('|', '\\|')
    lines = ['| Code | Attribution | Meaning | Remedy |', '|---|---|---|---|']
    for row in sorted(TABLE, key=lambda r: r.code):
        text = re.sub(r'\{(\w+)\}', r'<\1>', row.remedy)
        text = text.replace('python3 "$SKILL_DIR/scripts/pi_lab.py"', 'pi_lab.py')
        lines.append(f'| `{row.code}` | {row.attribution} | {cell(row.meaning)} | {cell(text)} |')
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    sys.stdout.write(reference_table())
