"""A fake `docker` executable for tests that run the real command line.

`install(root)` writes an executable named `docker` into a new directory and returns the directory, the
state directory and the environment to put in front of a child process. The fake answers the calls that a
`run` makes (`info`, `context`, `image inspect`, `inspect`, `rm`) and treats `docker run` like the stage
containers do: it appends the complete argument list of every launch to `launches.jsonl` (the names of the
variables that carry a value, never the values) and prints what the worker would print:

    probe                          the capabilities of an image that carries Pi 0.87.1, or the release of the option `release`
    boundary                       a writable noexec /tmp
    preflight, browser, check      nothing, exit 0
    agent                          a trace that verifies for the tools the task requires

With the option `layers=1` it also answers the calls of a layered image build (tests/fake_docker_layers.py). With
`images=1` an image exists only once it was built or tagged and carries its own release (tests/fake_docker_images.py).

`run_command_line(...)` starts the real `pi_lab.py` with that environment. It wraps `stream_run` only to
note each launch's time limit in `timeouts.jsonl`; the launch itself is the real one. Nothing here starts a
real container.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skill' / 'scripts'
RUNTIME = ROOT / 'skill' / 'runtime'
EXAMPLES = ROOT / 'skill' / 'references' / 'pi-0.87.1.examples.json'
RELEASE = '0.87.1'

SCRIPT = '''#!{python}
import copy, json, os, signal, subprocess, sys
from pathlib import Path
sys.path.insert(0, {runtime!r})
import release_contracts
state = Path(os.environ['FAKE_DOCKER_STATE'])
args = sys.argv[1:]
arch = os.environ.get('FAKE_DOCKER_ARCH', 'aarch64')
image_arch = os.environ.get('FAKE_DOCKER_IMAGE_ARCH', {{'aarch64': 'arm64', 'x86_64': 'amd64'}}.get(arch, arch))
release = os.environ.get('FAKE_DOCKER_RELEASE', {release!r})
chromium = os.environ.get('FAKE_DOCKER_CHROMIUM', '/usr/bin/chromium')
outcomes = json.loads(os.environ.get('FAKE_DOCKER_STAGE_OUTCOMES', '{{}}'))

def container(name):
    return state / (name + '.json')

def log(name, value):
    with open(state / name, 'a') as stream:
        stream.write(json.dumps(value) + '\\n')

def trace(model, tools):
    records = json.load(open({examples!r}))['event_examples'][0]['records']
    out = [copy.deepcopy(item) for item in records[:2]]
    for number, tool in enumerate(tools, 1):
        block = [records[2]] + (records[3:5] if number == 1 else []) + records[5:12]
        for item in block:
            out.append(json.loads(json.dumps(item).replace('call-1', 'call-%d' % number).replace('"read"', '"%s"' % tool)))
    out += [copy.deepcopy(item) for item in records[12:]]
    end = next(item for item in out if item['type'] == 'agent_end')
    messages = [end['messages'][0]]
    for number, tool in enumerate(tools, 1):
        for message in end['messages'][1:3]:
            messages.append(json.loads(json.dumps(message).replace('call-1', 'call-%d' % number).replace('"read"', '"%s"' % tool)))
    messages.append(end['messages'][3])
    end['messages'] = messages
    return json.loads(json.dumps(out).replace('example/model', model))

def contract(operation):
    """What the worker reports about the image contract: every tool open to all, a read-only root, a writable /tmp.
    FAKE_DOCKER_CONTRACT is JSON that changes it: {{"uid": only this uid, "tools": {{name: fields}}, "writes": {{place: bool}}}}."""
    names = ['python3', 'node', 'npm', 'pi', 'git', 'bash', 'rg'] + (['chromium'] if operation[-1:] == ['browser'] else [])
    tools = [{{'name': name, 'kind': 'baseline', 'path': '/usr/bin/' + name, 'resolved': '/usr/bin/' + name, 'mode': '0755',
              'owner': 0, 'usable': True}} for name in names]
    uid = int(args[args.index('--user') + 1].split(':')[0]) if '--user' in args else 1000
    writes = {{place: {{'written': place == '/tmp', 'error': None if place == '/tmp' else 'EROFS'}}
              for place in ('/', '/usr/local', '/opt', '/home', '/tmp')}}
    changes = json.loads(os.environ.get('FAKE_DOCKER_CONTRACT') or '{{}}')
    if changes.get('uid') in (None, uid):
        for name, fields in changes.get('tools', {{}}).items():
            for tool in tools:
                if tool['name'] == name:
                    tool.update(fields)
        for place, written in changes.get('writes', {{}}).items():
            writes[place] = {{'written': written, 'error': None if written else 'EROFS'}}
    return {{'identity': {{'uid': uid, 'gid': uid, 'passwd_entry': False}}, 'tools': tools, 'writes': writes}}

def probe(operation):
    if '--observe-only' in operation:
        observed = contract(operation)
        print(json.dumps({{'uid': observed['identity']['uid'], 'image_contract': observed}}))
        return
    selected = release_contracts._selected(release)
    pins = {{field: ([selected[field]['version']] if selected[field] else []) for field in release_contracts.VALIDATOR_PACKAGES}}
    result = {{'pi': release, 'node': os.environ.get('FAKE_DOCKER_NODE', 'v24.0.0'), 'release_contract': release_contracts.identity(release),
              'validators': pins, 'required_flags': [], 'image_contract': contract(operation),
              'tmp': {{'writable': True, 'noexec': True, 'filesystem': 'tmpfs', 'error': None}}}}
    result['uid'] = result['image_contract']['identity']['uid']
    if operation[-1:] == ['browser']:  # the worker reports the path of Chromium for the browser profile only
        result['chromium_path'] = chromium
    print(json.dumps(result))

def control_mount(argv):
    mount = next(item for item in argv if item.startswith('type=bind,') and ',dst=/opt/pi-control,' in item)
    return Path(mount.split('src=', 1)[1].split(',', 1)[0])

def agent_task_path(argv, control):
    return argv[argv.index('--task') + 1].replace('/opt/pi-control', str(control), 1)

def agent(argv):
    control = control_mount(argv)
    task_path = agent_task_path(argv, control)
    task = json.load(open(task_path))
    model = json.load(open(control / 'endpoint.json'))['model']
    mode = os.environ.get('FAKE_DOCKER_REVIEWER_REPLY') if task.get('name') == 'reviewer' else None
    tools = task.get('require_tools') or ['read']
    if mode == 'missing-tool':
        tools = []
    events = trace(model, tools)
    if mode in ('cut', 'cut-then-stop', 'cut-zero', 'empty'):
        start = max(i for i, item in enumerate(events) if item['type'] == 'turn_start')
        end = next(i for i, item in enumerate(events) if i > start and item['type'] == 'turn_end') + 1
        if mode == 'cut-then-stop':
            events[end:end] = copy.deepcopy(events[start:end])
        for item in events[start:end]:
            if item['type'] != 'message_end':
                continue
            message = item['message']
            if mode == 'empty':
                message['content'] = []
            else:
                used = {{'cut': 1024, 'cut-then-stop': 768, 'cut-zero': 0}}[mode]
                message.update(stopReason='length', content=[{{'type': 'text', 'text': 'synthetic partial reply'}}],
                               usage={{'input': 50, 'output': used, 'totalTokens': used + 50}})
    events[0]['id'] = task['session_id']
    context = json.load(open(task_path.replace('task.json', 'profile-context.json')))
    profile = context['profile']
    receipt = {{'type': 'entry_appended', 'entry': {{'customType': 'pi_lab_profile', 'data': {{
        **{{key: context[key] for key in ('run_id', 'attempt_id', 'stage_id', 'segment_id', 'profile_sha256')}},
        'active_tools': context['allowed_tools'], 'registered_tools': profile['tools'],
        'assets_sha256': {{asset['target']: asset['sha256'] for asset in profile['assets']}}}}}}}}
    events.insert(1, receipt)
    mount = next((item for item in argv if item.startswith('type=bind,') and ',dst=/opt/pi-profile,' in item), None)
    if mount and 'fixture_lookup' in profile['tools']:
        table = json.load(open(Path(mount.split('src=', 1)[1].split(',', 1)[0]) / 'fixtures.json'))
        sha = next(asset['sha256'] for asset in profile['assets'] if asset['target'] == 'fixtures.json')
        def fixture(node):
            if isinstance(node, dict):
                if node.get('name') == 'fixture_lookup' and 'arguments' in node:
                    node['arguments'] = {{'key': 'alpha'}}
                if node.get('toolName') == 'fixture_lookup' and node.get('type') == 'tool_execution_start':
                    node['args'] = {{'key': 'alpha'}}
                if node.get('toolName') == 'fixture_lookup' and node.get('type') == 'tool_execution_end':
                    node['result']['details'] = {{'component_id': 'fixture-lookup', 'table_sha256': sha, 'key': 'alpha',
                                                  'found': True, 'value': table['alpha']}}
                for value in node.values():
                    fixture(value)
            elif isinstance(node, list):
                for value in node:
                    fixture(value)
        fixture(events)
    for item in events:
        if item['type'] == 'agent_settled' and release != {release!r}:
            item['aborted'] = False  # later releases say it; the examples are of the first one
        print(json.dumps(item), flush=True)

if os.environ.get('FAKE_DOCKER_LAYERS'):
    sys.path.insert(0, {tests!r})
    import fake_docker_layers
    fake_docker_layers.handle(args, state, globals())
if os.environ.get('FAKE_DOCKER_IMAGES'):
    sys.path.insert(0, {tests!r})
    import fake_docker_images
    fake_docker_images.handle(args, state, globals())

if (state / 'daemon-offline').exists():
    print('Cannot connect to the Docker daemon. Is the docker daemon running?', file=sys.stderr)
    sys.exit(1)
if args[:1] == ['info']:
    if '{{{{.ID}}}}' in args:
        print('fake-daemon')
    else:
        print(json.dumps({{'ID': 'fake-daemon', 'ServerVersion': os.environ.get('FAKE_DOCKER_VERSION', '27.0.0'), 'OSType': 'linux', 'Architecture': arch,
                          'NCPU': 8, 'MemTotal': 16 * 1024 ** 3, 'Warnings': [],
                          'SecurityOptions': ['name=seccomp,profile=builtin', 'name=cgroupns']}}))
elif args[:2] == ['context', 'show']:
    print('default')
elif args[:2] == ['context', 'inspect']:
    print(json.dumps([{{'Endpoints': {{'docker': {{'Host': 'unix:///var/run/docker.sock'}}}}}}]))
elif args[:2] == ['image', 'inspect']:
    print(json.dumps([{{'Id': 'sha256:' + 'a' * 64, 'Os': 'linux', 'Architecture': image_arch, 'Config': {{'Env': [], 'User': os.environ.get('FAKE_DOCKER_USER', 'node')}},
                       'RepoDigests': [], 'Created': '2026-01-01T00:00:00Z'}}]))
elif args[:2] == ['container', 'inspect'] or args[:2] == ['network', 'inspect']:
    if args[0] == 'container' and outcomes and container(args[-1]).exists():
        print(json.dumps([{{'State': json.loads(container(args[-1]).read_text())}}]))
    else:
        print('Error response from daemon: No such container: ' + args[-1], file=sys.stderr)
        sys.exit(1)
elif args[:1] == ['inspect']:
    if outcomes:
        path = container(args[-1])
        if not path.exists():
            print('Error: No such object: ' + args[-1], file=sys.stderr)
            sys.exit(1)
        observed = json.loads(path.read_text())
    else:
        observed = {{'ExitCode': 0, 'OOMKilled': False, 'Error': ''}}
    print(json.dumps([{{'State': observed, 'HostConfig': {{}}}}]))
elif args[:1] == ['rm']:
    if outcomes:
        container(args[-1]).unlink(missing_ok=True)
    print(args[-1])
elif args[:1] == ['run']:
    worker = args.index('/opt/pi-lab/worker.py')
    operation = args[worker + 1:]
    log('launches.jsonl', {{'argv': ['docker', *args], 'operation': operation, 'environment_names': sorted(
        name for name in os.environ if name.startswith('PI_') and os.environ[name])}})
    if outcomes:
        kind = operation[0]
        outcome = outcomes.get(kind)
        if kind == 'check':
            task = json.loads((control_mount(args) / 'task.json').read_text())
            outcome = outcomes.get(task['name'])
        elif kind == 'agent':
            task = json.loads(Path(agent_task_path(args, control_mount(args))).read_text())
            outcome = outcomes.get(task['name'], outcome)
        if outcome in ('refused', 'daemon-offline'):
            if outcome == 'daemon-offline':
                (state / 'daemon-offline').touch()
                print('Cannot connect to the Docker daemon. Is the docker daemon running?', file=sys.stderr)
            else:
                print('docker: Error response from daemon: requested runtime is unavailable.', file=sys.stderr)
            sys.exit(125)
        Path(args[args.index('--cidfile') + 1]).write_text('b' * 64)
        never_started = outcome in ('created', 'created-exit1')
        started = '0001-01-01T00:00:00Z' if never_started else '2026-01-01T00:00:00.001Z'
        name = args[args.index('--name') + 1]
        code = {{'created': 125, 'created-exit1': 1, 'exit125': 125, 'failed': 1, 'interrupt': 130}}.get(outcome, 0)
        error = 'requested runtime is unavailable' if never_started else ''
        container(name).write_text(json.dumps({{'StartedAt': started, 'ExitCode': code, 'OOMKilled': False, 'Error': error}}))
        if never_started:
            print('docker: Error response from daemon: ' + error, file=sys.stderr)
            sys.exit(code)
        if outcome in ('exit125', 'failed'):
            sys.exit(subprocess.call([sys.executable, '-c', 'raise SystemExit(' + str(code) + ')']))
        if outcome == 'interrupt':
            os.kill(os.getppid(), signal.SIGINT)
            sys.exit(code)
        if outcome == 'incomplete':
            sys.exit(0)
    if operation[:1] == ['probe']:
        probe(operation)
    elif operation[:1] == ['boundary']:
        print(json.dumps({{'tmp': {{'writable': True, 'noexec': True, 'filesystem': 'tmpfs', 'error': None}}}}))
    elif operation[:1] == ['agent']:
        agent(args)
else:
    log('other.jsonl', {{'argv': ['docker', *args]}})
'''

WRAPPER = '''
import json, os, sys
sys.path.insert(0, {scripts!r})
import pi_lab as lab
original = lab.stream_run
def recording(argv, logdir, timeout, name, *args, **options):
    with open(os.path.join(os.environ['FAKE_DOCKER_STATE'], 'timeouts.jsonl'), 'a') as stream:
        stream.write(json.dumps({{'name': name, 'timeout': timeout}}) + '\\n')
    return original(argv, logdir, timeout, name, *args, **options)
lab.stream_run = recording
sys.argv = ['pi_lab.py', *sys.argv[1:]]
sys.exit(lab.cli())
'''


def install(root, **options):
    """A fake docker under `root`; returns (bin directory, state directory, environment for a child)."""
    root = Path(root)
    bin_dir, state = root / 'fake-bin', root / 'fake-state'
    bin_dir.mkdir()
    state.mkdir()
    docker = bin_dir / 'docker'
    docker.write_text(SCRIPT.format(python=sys.executable, runtime=str(RUNTIME), examples=str(EXAMPLES), release=RELEASE,
                                    tests=str(Path(__file__).resolve().parent)))
    docker.chmod(0o755)
    environment = {'FAKE_DOCKER_STATE': str(state), 'PATH': str(bin_dir)}  # nothing else on PATH: no git, no node
    environment.update({f'FAKE_DOCKER_{name.upper()}': str(value) for name, value in options.items()})
    return bin_dir, state, environment


def read_lines(path):
    path = Path(path)
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def run_command_line(argv, *, home, environment, cwd=None, stdin=None, pass_fds=(), timeout=120, prelude='', input=None):
    """The real pi_lab.py with a fake docker first on PATH and a private home; returns the CompletedProcess."""
    # XDG_CONFIG_HOME would put the saved environment and the secrets of a test into the caller's directory: a test
    # that wants one passes it in `environment`.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('PI_APP_', 'PI_LAB_', 'XDG_')) and key not in ('PI_API_KEY', 'DOCKER_HOST', 'PATH')}
    env.update(PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE='1', HOME=str(home), **environment)
    return subprocess.run([sys.executable, '-c', prelude + WRAPPER.format(scripts=str(SCRIPTS)), *[str(item) for item in argv]],
                          env=env, cwd=cwd, stdin=stdin, capture_output=True, text=True, timeout=timeout, pass_fds=pass_fds, input=input)
