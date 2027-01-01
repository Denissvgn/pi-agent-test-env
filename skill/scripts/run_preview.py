"""`run --dry-run`: print what a run would do, and start nothing.

The document is built offline from a command line that run_validation has admitted. It takes no
lease, creates no directory, starts no process, opens no socket and reads no secret store. It prints no
key, credential or environment value; the only environment values it reads are those that a ${NAME}
template of the endpoint file names, as a run does, and the document shows such a field as written. The
Docker arguments of every stage come from the same functions that launch the stages of a real run
(`docker_args` and the helpers that add the options of a stage kind); only values that exist when a run
starts are replaced, and the document lists each placeholder. A run that cannot be shown offline is
refused with `dry-run-unsupported`: a partial preview is never printed as a complete one.
"""
import argparse
from pathlib import Path

from diagnostics import LabError
import host_support
import ownership_registry
import resources

# Stand-ins for values that exist only when a run starts. They pass the checks of the real functions
# (a run id is a label value, a platform a name) and are replaced by their <placeholder> in the document.
PLACEHOLDERS = {
    'dry-run-run-id': ('<run-id>', 'the identifier of the run; it names the run directory below --results-dir'),
    'dry-run-attempt-id': ('<attempt-id>', 'the identifier of the attempt, assigned when the run starts'),
    'dry-run-stage-id': ('<stage-id>', 'the identifier of one stage container, assigned when the stage starts'),
    'dry-run-segment-id': ('<segment-id>', 'the identifier of one agent session segment, assigned when it starts'),
    'dry-run-container-name': ('<container-name>', 'the generated name of the stage container'),
    'dry-run-image-id': ('<image-id>', 'the immutable id of the image, read from Docker after the image is checked'),
    'dry-run-platform': ('<platform>', 'the platform of the Docker daemon, unless --platform names one'),
    'dry-run-native-platform': ('<native-platform>', 'the platform of the Docker daemon, which HOST_ARCH reports also when --platform names another'),
    'probe-dry-run-random': ('probe-<random>', 'a scratch directory of the image probe, made when the probe starts'),
    'dry-run-launch-id': ('<launch-id>', 'the identifier of the launch record that the run writes before it starts a container'),
    'dry-run-registry-id': ('<registry-id>', 'the identifier of the launch registry of the host lease'),
    'dry-run-chromium-path': ('<chromium-path>', 'the Chromium path that the image reports, for a browser profile'),
}
RUN, ATTEMPT, STAGE, SEGMENT, CONTAINER, IMAGE, PLATFORM, NATIVE, PROBE, LAUNCH, REGISTRY, CHROMIUM = PLACEHOLDERS
NOT_CHECKED = [
    'The Docker daemon, its resources and the platform it runs.',
    f'The Docker Engine version: a run needs {host_support.MINIMUM_ENGINE_TEXT} or newer and refuses an older one or Podman.',
    'The features that need a native ARM64 daemon (native tool budgets, compiled application plans and the '
    'chromium-userns policy): a run refuses them on another daemon; the dry run shows none of them.',
    'The image: that it exists, its platform and the Pi release it carries. The event contract, the endpoint '
    'settings and the agent profile are refused here only when no reviewed Pi release accepts them.',
    'The saved model environment, when --endpoint is not given, and its confirmation for the session: only its '
    'saved host mapping is read, for the Docker arguments.',
    'The model endpoint and the key: no key is read and no request is sent.',
    'That no ${NAME} template of the endpoint file holds the key itself: a run refuses that only after it has taken '
    'the lease and read the key.',
    'The values of application credentials, and that each reference is stored: only their names are shown; without '
    '--endpoint, that none of them names the key variable of the saved environment.',
    'That a named Docker network passed to --network exists.',
    'The project copy: its size, unreadable entries and the files the copy leaves out.',
    'The host lease and the launch registry.',
]


def state_path(workspace, label) -> Path:
    """Where `state_dir` puts the writable runtime state of a stage; that function makes it, this one only names it."""
    return Path(workspace) / '.pi-lab' / label


def unsupported(args, admitted) -> list[str]:
    """Why this run cannot be shown offline, one reason per cause; empty when it can."""
    import egress
    reasons = []
    if admitted.compiled is not None:
        reasons.append('a compiled application plan is read, frozen and verified against the runner when the run starts')
    if getattr(args, 'inference_env', None) or getattr(args, '_indexed_plan_selection', False):
        reasons.append('indexed inference takes its endpoints and keys from the catalog and runs its own gateway network')
    if args.network == egress.MODE:
        reasons.append('--network endpoint-only creates its network and relay, and rewrites the stage arguments, when the run starts')
    if any(egress.NATIVE_BUDGET_FIELDS & set(task) for task in (admitted.plan or {}).get('agents', [])):
        reasons.append('native tool budgets start a helper that owns the network of the stage')
    if getattr(args, 'browser_sandbox_policy', 'docker-default') != 'docker-default':
        reasons.append('the selected browser sandbox policy copies its seccomp profile into the run directory')
    return reasons


def dry_run(lab, args, admitted) -> int:
    """Print the dry-run document of an admitted run and return 0."""
    reasons = unsupported(args, admitted)
    if reasons:
        raise LabError('--dry-run cannot show this run: ' + '; '.join(reasons), 'dry-run-unsupported')
    document = build(lab, args, admitted)
    lab.note('Dry run: nothing was started, created or sent. The document on stdout lists what a run would do.')
    lab.emit_document(document, ensure_ascii=False)
    return 0


def shown(value):
    """The value with every stand-in replaced by its placeholder."""
    if isinstance(value, str):
        for stand_in, (placeholder, _) in PLACEHOLDERS.items():
            value = value.replace(stand_in, placeholder)
        return value
    if isinstance(value, list):
        return [shown(item) for item in value]
    if isinstance(value, dict):
        return {key: shown(item) for key, item in value.items()}
    return value


def build(lab, args, admitted) -> dict:
    import egress
    import segments
    if not args.endpoint:
        lab.lab_env.use_saved_host_gateway(args)
    plan, profile = admitted.plan, admitted.profile
    runtime = admitted.policy['runtime']
    results = lab.checked_path(Path(args.results_dir))
    runroot = results / RUN
    in_place = bool(args.in_place)
    workspace = admitted.project if in_place else runroot / 'workspace'
    helpers = runroot / 'trusted-runtime'
    # The namespace a real run holds after the host check: the limits as the run derives them from the
    # request, where only the daemon's allocation could lower them further, and the platform left to the daemon.
    launch = argparse.Namespace(**vars(args))
    launch.platform = args.platform or PLATFORM
    launch.memory, launch.cpus = resources.mebibytes(resources.memory_bytes(runtime['memory'])), resources.cpu_limit(runtime['cpus'])
    launch.pids_limit, launch.jobs = runtime['pids_limit'], resources.job_limit(runtime['jobs'], launch.cpus)
    launch._attempt_identity = {'run_id': RUN}
    launch.native_platform = NATIVE
    # The image probe runs before the image reports a Chromium path; later stages use the reported one.
    probing = argparse.Namespace(**vars(launch))
    if args.profile == 'browser':
        launch.chromium_path = CHROMIUM
    stages = []

    def add(label, kind, operation, argv, network, access, timeout, **extra):
        # Every launch carries the two labels of its registry record (the registry writes it first).
        logdir = runroot / label
        if kind == 'image-probe':
            logdir = probe_root / 'logs'
        elif kind == 'agent':
            logdir = logdir / 'segments' / SEGMENT
        labelled = ownership_registry.with_launch_labels(lab.docker_launch_arguments(argv, logdir), LAUNCH, REGISTRY)
        stages.append(shown({'label': label, 'kind': kind, 'network': network, 'access': access,
                             'timeout_seconds': timeout, 'operation': operation,
                             'docker_arguments': labelled, **extra}))

    def stage_arguments(workspace_path, network, access, key, *, scorer_root=None, operation, task=None):
        network = egress.stage_network(lab, launch, operation[0], network)
        argv = lab.docker_args(launch, IMAGE, workspace_path, runroot / 'controls' / STAGE,
                               state_path(runroot / 'children', STAGE), CONTAINER, network, access, key,
                               helpers=helpers)
        if scorer_root is not None:
            argv[-2:-2] = lab.scorer_mount_arguments(scorer_root)
        argv[-2:-2] = lab.stage_identity_arguments(RUN, ATTEMPT)
        return network, argv + operation

    probe_root = lab.checked_path(Path.home() / '.cache' / 'pi-agent-test-env') / PROBE
    probe = lab.docker_args(probing, IMAGE, probe_root / 'workspace', probe_root / 'control',
                            state_path(probe_root, 'probe'), CONTAINER, 'none')
    add('image-probe', 'image-probe', ['probe', '--profile', args.profile], probe + ['probe', '--profile', args.profile],
        'none', 'rw', lab.probe_timeout(admitted.environment))
    for label, operation, network in (('boundary', ['boundary'], 'none'),
                                      ('preflight', ['preflight'], None)):
        key = label == 'preflight'
        network, argv = stage_arguments(workspace, network, 'rw', key, operation=operation)
        add(label, label, operation, argv, network, 'rw', 150 if key else 120, inference_key='by name only' if key else None)
    if args.profile == 'browser':
        operation = ['browser'] + (['--webgl'] if args.software_webgl else [])
        network, argv = stage_arguments(workspace, 'none', 'rw', False, operation=operation)
        add('browser', 'browser', operation, argv, network, 'rw', 120)
    for index, task in enumerate(plan['setup']):
        network, argv = stage_arguments(
            workspace, args.network if task['network'] == 'inherit' else 'none', 'rw', False, operation=['check'])
        add(f'setup-{index + 1}-{task["name"]}', 'setup', ['check'], argv, network, 'rw', task['timeout_seconds'],
            command=task['argv'])
    profile_root = runroot / 'agent-profile' if profile['kind'] != 'builtin' else None
    for index, task in enumerate(plan['agents']):
        network = egress.stage_network(lab, launch, 'agent', None)
        names = list(task.get('application_secrets', {}))
        argv = lab.docker_args(launch, IMAGE, workspace, runroot / 'controls' / STAGE,
                               state_path(runroot / 'children', SEGMENT), CONTAINER, network, task['access'], True,
                               helpers=helpers)
        segments.agent_launch_arguments(argv, names, profile_root, SEGMENT)
        command = segments.agent_container_command(SEGMENT)
        add(f'agent-{index + 1}-{task["name"]}', 'agent', command, argv + command, network, task['access'],
            task['timeout_seconds'] + 30, inference_key='by name only', application_credentials=sorted(names))
    for index, task in enumerate(plan['checks']):
        scorer_root = runroot / 'scorers' / str(index) if task.get('scorer') else None
        network, argv = stage_arguments(
            runroot / f'score-subject-{index}', args.network if task['network'] == 'inherit' else 'none',
            'ro' if scorer_root else 'rw', False, scorer_root=scorer_root, operation=['check'])
        add(f'check-{index + 1}-{task["name"]}', 'check', ['check'], argv, network, 'ro' if scorer_root else 'rw',
            task['timeout_seconds'], command=task['argv'])
    return shown({
        'schema': 1,
        'document_type': 'run_dry_run',
        'status': 'DRY_RUN',
        'exit_code': 0,
        'scope': ('An offline preview. Nothing was started, created, read from a secret store or sent: no lease, '
                  'no results directory, no Docker call, no network request, no key printed. Values that exist only when a run '
                  'starts appear as <placeholders>, listed under placeholders; what a run checks on the host is '
                  'listed under not_checked.'),
        'run': {
            'project': str(admitted.project),
            'plan_file': str(admitted.plan_path),
            'results_dir': str(results),
            'run_directory': str(runroot),
            'lock_file': str(Path(args.lock_file).expanduser()),
            'image': {'reference': args.image, 'id': IMAGE},
            'platform': args.platform or PLATFORM,
            'profile': args.profile,
            'agent_profile': {'id': profile['id'], 'kind': profile['kind']},
            'event_contract': args.event_contract,
            'defaults': getattr(args, '_cli_defaults', None),
        },
        'plan': plan,
        'workspace': {
            'mode': 'IN_PLACE_ORIGINAL_FILES' if in_place else 'isolated-copy',
            'path': str(workspace),
            **({} if in_place else {
                'built_in_exclusions': sorted(lab.EXCLUDES), 'secret_patterns': list(lab.SECRET_PATTERNS),
                'exclude': list(args.exclude), 'include': list(args.include), 'max_project_mb': args.max_project_mb}),
            'score_copies': ('kept in the run directory (--keep-score-copies)' if getattr(args, 'keep_score_copies', False)
                             else 'score-workspace and each score-subject-N are removed once the checks no longer need them'),
        },
        'limits': {
            'resources_requested': runtime,
            'host_budget': admitted.policy['host_budget'],
            'resources_effective': ('the CPU limit and thread count in the stage arguments are the ones the run passes '
                                    'unless the Docker allocation lowers them: it is known only when the run starts, '
                                    'and never above the requested values'),
            'budget_overrides': admitted.overrides or {},
            'stages': {task['name']: {key: task[key] for key in ('timeout_seconds', 'max_turns', 'max_total_tokens')}
                       for task in plan['agents']},
        },
        'network': {'mode': args.network, 'allow_setup_network': args.allow_setup_network,
                    'allow_check_network': args.allow_check_network,
                    'allow_host_network': args.allow_host_network},
        'endpoint': endpoint_view(args, admitted),
        'secrets': {
            'values': ('names only: no key or credential value is printed or sent; the only environment values that '
                       'are read are those a ${NAME} template of the endpoint file names, as a run reads them, and '
                       'none is printed'),
            'inference_key_variable': (admitted.endpoint or {}).get('api_key_env'),
            'application_credentials': {task['name']: sorted(task.get('application_secrets', {}))
                                        for task in plan['agents'] if task.get('application_secrets')},
        },
        'stages': stages,
        'placeholders': {placeholder: meaning for placeholder, meaning in PLACEHOLDERS.values()},
        'not_checked': NOT_CHECKED,
    })


def endpoint_view(args, admitted) -> dict:
    endpoint, document = admitted.endpoint, admitted.endpoint_document
    if endpoint is None:
        return {'source': 'saved environment', 'session': 'confirmed for the session when the run starts',
                'resolved': 'when the run starts; not read now, except the saved host mapping',
                'host_gateway': bool(args.host_gateway)}
    shown_keys = ('base_url', 'host_base_url', 'model', 'context_window', 'max_tokens', 'input', 'reasoning',
                  'compat', 'sampling', 'transient_retries')
    view = {key: endpoint[key] for key in shown_keys if key in endpoint}
    # A field with a ${NAME} template is shown as the file writes it: the run replaces the template with the
    # value of the variable, and no value of the environment is printed.
    templated = []
    for key in ('base_url', 'host_base_url', 'model'):
        written = document.get(key, document.get('base_url') if key == 'host_base_url' else None)
        if isinstance(written, str) and '${' in written:
            view[key] = written
            templated.append(key)
    return {'source': 'file', 'file': str(Path(args.endpoint).expanduser()), **view,
            **({'templates': {'fields': templated, 'note': 'shown as written: a run replaces each ${NAME} with the '
                                                           'value of that environment variable'}} if templated else {}),
            'api_key_env': endpoint['api_key_env'],
            'api_key': 'not read: taken from that variable or the secret store when the run starts'}
