#!/usr/bin/env python3
"""Run `preflight` and `smoke` of the real command line against a scripted model.

Pi, its image, the container boundary, the worker and the sealed record are the
real ones; only the model is a script, tools/qualification/service.py. This says
nothing about a model and qualifies nothing.

    scripted_smoke.py image --work DIR            build the core image of the newest reviewed Pi release
    scripted_smoke.py complete --work DIR         preflight and smoke pass
    scripted_smoke.py wrong-sequence --work DIR   the model leaves out the write: smoke ends with exit 1

Each command ends with 0 only when what happened is what it expects, and it reads
the reason in the record besides the exit code: a smoke that was blocked, or that
failed for another reason than the missing tool, is an error. The service listens
on the address of Docker's default bridge, which is where --host-gateway leads a
container on Linux, and not on the other addresses of this host. Its key is made
for one command and is in no file under DIR/evidence, the only files to publish.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / 'skill'
sys.path.insert(0, str(SKILL / 'runtime'))
import release_contracts

PI_LAB = SKILL / 'scripts/pi_lab.py'
SERVICE = REPO / 'tools/qualification/service.py'
RESOURCES = SKILL / 'assets/resources/low-impact.json'
PINS = SKILL / 'docker/pins.json'
TAG = 'pi-agent-tests:scripted-smoke'
MODEL = 'qualification-diagnostic'
KEY_NAME = 'SCRIPTED_SMOKE_API_KEY'
MACHINES = {'linux/amd64': ('amd64', 'x86_64'), 'linux/arm64': ('arm64', 'aarch64')}
PRINTING = threading.Lock()
MODES = {'complete': 'smoke', 'wrong-sequence': 'smoke-wrong-sequence'}


class SmokeError(Exception):
    """The smoke could not be judged: something it needs did not work."""


def harmless(line):
    """One line as the runner of a workflow can only read it as text.

    The runner takes commands from the log: `::name::` at the start of a line, where it first trims leading space,
    and `##[name]` anywhere in a line. So indenting a line does not help; the two marks are taken apart instead.
    Every character that is not printable ASCII is written as its escape, so none can end the line, be trimmed, or
    stand unseen inside a mark."""
    line = ''.join(c if ' ' <= c <= '~' else c.encode('unicode_escape').decode() for c in line)
    return re.sub(r'##(?=\[)', r'##\\', re.sub(r':(?=:)', r':\\', line))


def say(text, indent=''):
    """Everything that this program prints, whoever wrote it: its own lines and those of other programs.

    Only argparse prints by itself: the usage, and arguments that the caller of this program chose. A line is one
    write under a lock, so that the pieces of two lines, each harmless, never meet in one."""
    for line in text.splitlines():
        with PRINTING:
            print(indent + harmless(line) + '\n', end='', flush=True)


def relay(source):
    """Print what a program writes to its stderr, as it comes."""
    with open(source, 'rb') as stream:
        while line := stream.readline(65536):
            say(line.decode(errors='replace'))


def field(value, *path):
    """The value at a path of keys and indexes of a JSON document, or None."""
    for key in path:
        try:
            value = value[key]
        except (KeyError, IndexError, TypeError):
            return None
    return value


def differences(document, expected):
    """One line for each expected (path, value) that the document does not have."""
    return [f'{".".join(map(str, path))} is {field(document, *path)!r}, expected {value!r}'
            for path, value in expected if field(document, *path) != value]


def judge_image(code, receipt, platform, release, pins):
    """What is wrong with an image receipt; nothing for an image built natively from the pinned digests."""
    architecture, machine = MACHINES[platform]
    return differences({'exit': code, 'receipt': receipt}, [
        (('exit',), 0), (('receipt', 'action'), 'built'), (('receipt', 'platform'), platform),
        (('receipt', 'host', 'daemon_architecture'), architecture), (('receipt', 'host', 'host_machine'), architecture),
        (('receipt', 'capabilities', 'architecture'), machine), (('receipt', 'release_contract', 'release'), release),
        (('receipt', 'base_image'), pins['base_image']), (('receipt', 'base_source'), 'pins'),
        (('receipt', 'buildkit', 'image'), pins['buildkit_image'])])


def judge_preflight(code, report, image):
    return differences({'exit': code, 'report': report}, [
        (('exit',), 0), (('report', 'process', 'exit_code'), 0), (('report', 'image', 'id'), image)])


def judge_smoke(case, code, result, image, platform, release):
    """What is wrong with the outcome of a smoke; nothing when it ended as the case expects, for its reason."""
    architecture, machine = MACHINES[platform]
    passed = case == 'complete'
    expected = [
        (('exit',), 0 if passed else 1), (('result', 'exit_code'), 0 if passed else 1),
        (('result', 'status'), 'PASS' if passed else 'FAIL'), (('result', 'sealed'), True),
        (('result', 'image', 'id'), image), (('result', 'image', 'platform'), platform),
        (('result', 'image', 'capabilities', 'architecture'), machine),
        (('result', 'host', 'daemon_architecture'), architecture), (('result', 'host', 'host_machine'), architecture),
        (('result', 'release_contract', 'release'), release),
        # Everything around the agent worked, so a failure is the failure of the agent.
        (('result', 'infrastructure', 'status'), 'ready'), (('result', 'infrastructure', 'reason'), None),
        (('result', 'termination', 'reason'), 'completed'),
        (('result', 'agents', 0, 'process', 'exit_code'), 0), (('result', 'agents', 0, 'process', 'cleanup_confirmed'), True),
        (('result', 'agents', 0, 'invocation_verified'), passed), (('result', 'invocation', 'status'), 'verified' if passed else 'invalid'),
        # The verifier ran in a container of its own, and agrees.
        (('result', 'checks', 0, 'name'), 'independent-proof'), (('result', 'checks', 0, 'process', 'exit_code'), 0 if passed else 1),
        (('result', 'task_result', 'status'), 'pass' if passed else 'fail')]
    if passed:
        expected += [(('result', 'verdict', 'outcome'), 'pass'), (('result', 'agents', 0, 'errors'), [])]
    else:
        # The only complaint is the tool that is missing, so it was no refused key, no lost connection, no limit.
        expected += [(('result', 'verdict', 'outcome'), 'agent_incomplete'), (('result', 'verdict', 'attribution'), 'model'),
                     (('result', 'agents', 0, 'errors'), ['Required successful tool missing: write'])]
    return differences({'exit': code, 'result': result}, expected)


def bridge_address():
    """The address of this host on Docker's default bridge: where host-gateway leads, unless the daemon is told otherwise."""
    reply = subprocess.run(['docker', 'network', 'inspect', 'bridge', '--format', '{{json .IPAM.Config}}'],
                           capture_output=True, text=True, timeout=30)
    try:
        found = [row['Gateway'] for row in json.loads(reply.stdout) if row.get('Gateway')]
        address = next(item for item in found if ipaddress.ip_address(item).version == 4)
    except (ValueError, TypeError, StopIteration):
        raise SmokeError('The default bridge of Docker names no IPv4 gateway: ' + reply.stderr.strip()[:300]) from None
    if ipaddress.ip_address(address).is_unspecified:
        raise SmokeError('The default bridge of Docker names no usable gateway')
    return address


class Service:
    """The scripted model as a process of this host, on one address, with keys of its own."""

    def __init__(self, work, mode, address):
        (work / 'private').mkdir(exist_ok=True, mode=0o700)
        self.folder = Path(tempfile.mkdtemp(prefix=mode + '-', dir=work / 'private'))
        self.mode, self.address = mode, address
        self.key, self.observer = secrets.token_hex(32), secrets.token_hex(32)
        self.process = None

    def __enter__(self):
        control = self.folder / 'control.json'
        with os.fdopen(os.open(control, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            json.dump({'mode': self.mode, 'nonce': secrets.token_hex(16), 'app_keys': {},
                       'inference_key': self.key, 'observer_key': self.observer}, stream)
        with socket.socket() as probe:  # a free port of that address
            probe.bind((self.address, 0))
            self.port = probe.getsockname()[1]
        with (self.folder / 'service.log').open('wb') as log:
            self.process = subprocess.Popen(
                [sys.executable, str(SERVICE), '--control', str(control), '--bind', self.address, '--port', str(self.port),
                 '--observations', str(self.folder / 'observations.json')], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 30
        while True:
            try:
                self.observed()
                return self
            except (OSError, ValueError) as exc:
                if self.process.poll() is not None or time.monotonic() > deadline:
                    self.__exit__()
                    raise SmokeError(f'The scripted service did not answer ({type(exc).__name__}): '
                                     + (self.folder / 'service.log').read_text(errors='replace')[-2000:]) from None
            time.sleep(.1)

    def observed(self):
        """What the service recorded; only this service knows the observer key, so an answer is its own."""
        request = urllib.request.Request(f'http://{self.address}:{self.port}/observer',
                                         headers={'X-Qualification-Observer': self.observer})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
            return json.load(response)

    def __exit__(self, *_exc):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def endpoint(self):
        """The endpoint file of this service, as a container with --host-gateway reaches it."""
        path = self.folder / 'endpoint.json'
        path.write_text(json.dumps({'base_url': f'http://host.docker.internal:{self.port}/v1', 'model': MODEL,
                                    'context_window': 32768, 'max_tokens': 2048, 'api_key_env': KEY_NAME}))
        return path


def pi_lab(work, argv, timeout, key=None):
    """Run the real command line with state of its own; returns its exit code and the document it printed."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith(('PI_LAB_', 'PI_APP_'))}
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    environment['PI_LAB_NO_DEFAULTS'] = '1'  # defaults files of whoever runs this say nothing about the platform
    if key:
        environment[KEY_NAME] = key
    argv = [str(item) for item in [*argv, '--resources', RESOURCES, '--lock-file', work / 'state/operation.lock']]
    say('$ pi_lab.py ' + ' '.join(argv))
    # Its stderr also carries the output of the image build, from npm, Debian and Docker: it goes through say() too.
    source, sink = os.pipe()
    process = subprocess.Popen([sys.executable, str(PI_LAB), *argv], stdout=subprocess.PIPE, stderr=sink, text=True, env=environment)
    os.close(sink)
    reader = threading.Thread(target=relay, args=(source,), daemon=True)
    reader.start()
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.send_signal(signal.SIGINT)  # the command removes its container
        try:
            process.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        raise SmokeError(f'{argv[0]} did not end within {timeout} seconds') from None
    finally:
        reader.join(timeout=30)  # a process that outlives the command may keep the pipe open
    try:
        document = json.loads(output)
    except ValueError:
        document = None
    say(f'exit {process.returncode}')
    return process.returncode, document


def publish(work, name, document, keys=()):
    """Save a document among the files to upload, unless a key of the service is in it."""
    body = json.dumps(document, ensure_ascii=False, indent=2) + '\n'
    if any(key in body for key in keys):
        raise SmokeError(f'{name} holds a key and is not published')
    (work / 'evidence').mkdir(exist_ok=True)
    (work / 'evidence' / name).write_text(body)


def explain(document, keys):
    """After a failure: the errors that the containers of this run wrote, without the keys."""
    folder = field(document, 'run_dir')
    folder = Path(folder) if isinstance(folder, str) else None
    for path in sorted(folder.rglob('stderr.log')) if folder else []:
        text = path.read_text(errors='replace')[-4000:]
        for key in keys:
            text = text.replace(key, '<REDACTED>')
        if text.strip():
            say(f'{path.relative_to(folder)}:', '  ')
            say(text, '    ')


def verdict(name, problems):
    for problem in problems:
        say(f'{name}: {problem}', '  ')
    say(f'{name}: ' + ('as expected' if not problems else 'NOT as expected'))
    return not problems


def build(work, platform):
    release, pins = release_contracts.RELEASES[-1], json.loads(PINS.read_text())
    code, receipt = pi_lab(work, ['ensure-image', '--policy', 'build', '--profile', 'core', '--platform', platform,
                                  '--image', TAG, '--pi-version', release], 3000)
    if receipt is not None:
        publish(work, 'image-receipt.json', receipt)
    return verdict('image', judge_image(code, receipt, platform, release, pins))


def run(work, platform, case, listen=None):
    try:
        receipt = json.loads((work / 'evidence/image-receipt.json').read_text())
        image, release = receipt['id'], receipt['release_contract']['release']
    except (OSError, ValueError, KeyError) as exc:
        raise SmokeError(f'No receipt of the image: run the image command first ({type(exc).__name__})') from None
    with Service(work, MODES[case], listen or bridge_address()) as service:
        keys = (service.key, service.observer)
        options = ['--image', image, '--profile', 'core', '--platform', platform, '--endpoint', service.endpoint(),
                   '--host-gateway', '--results-dir', work / 'state/runs', '--secrets-dir', work / 'state/secrets']
        steps = []
        if case == 'complete':
            code, report = pi_lab(work, ['preflight', *options], 600, service.key)
            steps.append(('preflight', report, judge_preflight(code, report, image)))
        if not any(problems for _, _, problems in steps):
            code, result = pi_lab(work, ['smoke', *options], 1200, service.key)
            if result is not None:
                publish(work, case + '-result.json', result, keys)
            steps.append(('smoke, ' + case, result, judge_smoke(case, code, result, image, platform, release)))
        good = [verdict(name, problems) for name, _, problems in steps]
        for (_, document, problems) in steps:
            if problems:
                explain(document, keys)
        if not all(good):
            say('requests that the scripted model answered: ' + str(len(service.observed()['requests'])), '  ')
        return all(good)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['image', *MODES])
    parser.add_argument('--work', type=Path, required=True, help='Directory outside the repository for state and evidence')
    parser.add_argument('--platform', choices=sorted(MACHINES), default='linux/amd64', help='Native platform (default: %(default)s)')
    parser.add_argument('--listen', help='Address of the service (default: this host on the default bridge of Docker)')
    args = parser.parse_args(argv)
    work = args.work.absolute()
    if work.resolve().is_relative_to(REPO):
        parser.error('--work must be outside the repository')
    work.mkdir(parents=True, exist_ok=True)
    try:
        good = build(work, args.platform) if args.command == 'image' else run(work, args.platform, args.command, args.listen)
    except (SmokeError, OSError, subprocess.SubprocessError) as exc:
        say(f'{args.command}: {type(exc).__name__}: {exc}')
        return 2
    except Exception:  # its message may quote a document; Python would print it as it is
        say(traceback.format_exc())
        return 2
    return 0 if good else 1


if __name__ == '__main__':
    sys.exit(main())
