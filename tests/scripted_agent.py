"""A stand-in for Pi that talks to the scripted model, and a `docker` that starts it.

`play()` does what Pi does with a model: it sends the conversation, runs the tool calls of the answer with
the paths of a container mapped to directories of the test, and sends the results back. What it wrote can
then be given to the real verifier with `verify()`. It knows the tools read, write and bash, and no answer.

`docker()` is the fake of fake_docker.py with four answers of its own, so that one command after the other
runs without Docker: the default bridge is 127.0.0.1, a build succeeds and is logged, `preflight` and the
agent speak to the real service, and the check runs the real verifier. The trace that the agent prints
names the tools that really succeeded.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

sys.dont_write_bytecode = True
VERIFIER = Path(__file__).resolve().parents[1] / 'skill/runtime/verify-smoke.py'


def ask(base_url, key, route, body=None):
    request = urllib.request.Request(base_url + route, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=60) as response:
        return response.read().decode()


def mapped(text, control, workspace):
    return text.replace('/opt/pi-control/', str(control) + '/').replace('/workspace/', str(workspace) + '/')


def use(name, arguments, control, workspace):
    """Run one tool call; returns (succeeded, the text that the model gets)."""
    if name == 'read':
        path = Path(mapped(arguments['path'], control, workspace))
        return (True, path.read_text()) if path.is_file() else (False, 'ENOENT: no such file')
    if name == 'write':
        Path(mapped(arguments['path'], control, workspace)).write_text(arguments['content'])
        return True, 'written'
    command = shlex.split(mapped(arguments['command'], control, workspace))
    assert name == 'bash' and command[0] == 'python3', (name, arguments)
    done = subprocess.run([sys.executable, *command[1:]], capture_output=True, text=True, timeout=120)
    return done.returncode == 0, done.stdout + done.stderr


def play(base_url, key, control, workspace, turns=10):
    """One conversation to its end; returns [(tool, succeeded, text)] and the final text of the model."""
    messages, used = [{'role': 'user', 'content': 'the prompt of the smoke'}], []
    for _ in range(turns):
        reply = ask(base_url, key, '/chat/completions', {'model': 'qualification-diagnostic', 'stream': True, 'messages': messages})
        chunks = [json.loads(line[6:]) for line in reply.splitlines() if line.startswith('data: {')]
        delta = chunks[0]['choices'][0]['delta']
        calls = delta.get('tool_calls', [])
        if not calls:
            return used, delta['content']
        messages.append({'role': 'assistant', 'tool_calls': calls})
        for call in calls:
            good, text = use(call['function']['name'], json.loads(call['function']['arguments']), control, workspace)
            used.append((call['function']['name'], good, text))
            messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': text})
    raise AssertionError('The model did not finish')


def verify(control, workspace):
    """The real verifier of the smoke, with its two paths mapped."""
    source = mapped(VERIFIER.read_text(), control, workspace)
    return subprocess.run([sys.executable, '-c', source], capture_output=True, text=True, timeout=120)


def docker(real, arguments):
    """Answer a docker call; `real` is the fake docker for everything else."""
    state = Path(os.environ['FAKE_DOCKER_STATE'])

    def other(argv):
        os.execv(sys.executable, [sys.executable, real, *argv])
    if arguments[:3] == ['network', 'inspect', 'bridge']:
        print('[{"Subnet":"127.0.0.0/8","Gateway":"127.0.0.1"}]')
        return 0
    if arguments[:2] == ['buildx', 'build']:
        with open(state / 'builds.jsonl', 'a') as stream:
            stream.write(json.dumps(arguments) + '\n')
        sys.stderr.write(os.environ.get('SCRIPTED_AGENT_BUILD_OUTPUT', ''))
        return 0
    if arguments[:1] == ['inspect'] and arguments[-1].startswith('buildx_buildkit_'):
        print(json.dumps([{'Id': 'builder', 'Image': 'buildkit', 'HostConfig': {
            'CpuPeriod': 100000, 'CpuQuota': 100000, 'Memory': 2 * 1024 ** 3, 'MemorySwap': 2 * 1024 ** 3}}]))
        return 0
    if '/opt/pi-lab/worker.py' not in arguments:
        return other(arguments)
    start = arguments.index('/opt/pi-lab/worker.py') + 1
    operation = arguments[start:]
    sources = dict(reversed([part.split('=', 1)[1] for part in item.split(',')[1:3]]) for item in arguments if item.startswith('type=bind,'))
    control, workspace = Path(sources['/opt/pi-control']), Path(sources['/workspace'])
    if operation[0] == 'probe':
        done = subprocess.run([sys.executable, real, *arguments], capture_output=True, text=True, check=True)
        machine = {'aarch64': 'aarch64', 'x86_64': 'x86_64'}[os.environ['FAKE_DOCKER_ARCH']]
        print(json.dumps({**json.loads(done.stdout), 'architecture': machine}))
        return 0
    if operation[0] == 'check':
        done = verify(control, workspace)
        sys.stderr.write(done.stderr)
        return done.returncode
    if operation[0] not in ('preflight', 'agent'):
        return other(arguments)
    if 'host.docker.internal:host-gateway' not in arguments:
        sys.exit('The container has no route to the host')
    endpoint = json.loads((control / 'endpoint.json').read_text())
    base_url, key = endpoint['base_url'].replace('host.docker.internal', '127.0.0.1'), os.environ['PI_LAB_API_KEY']
    if operation[0] == 'preflight':
        if os.environ.get('SCRIPTED_AGENT_FAULT') == 'preflight':
            sys.exit('PI_LAB_ERROR: Cannot reach API from the Pi container: ' + key + '\n::error::not a command')
        assert endpoint['model'] in ask(base_url, key, '/models')
        return 0
    task_path = Path(mapped(operation[operation.index('--task') + 1], control, workspace))
    task = json.loads(task_path.read_text())
    used, _ = play(base_url, key, control, workspace)
    task['require_tools'] = [name for name, good, _ in used if good]  # the trace of the fake names these
    with tempfile.TemporaryDirectory() as temporary:
        (Path(temporary) / 'task.json').write_text(json.dumps(task))
        (Path(temporary) / 'profile-context.json').write_text((task_path.with_name('profile-context.json')).read_text())
        operation[operation.index('--task') + 1] = temporary + '/task.json'
        return subprocess.run([sys.executable, real, *arguments[:start], *operation]).returncode


if __name__ == '__main__':
    sys.exit(docker(sys.argv[1], sys.argv[2:]))
