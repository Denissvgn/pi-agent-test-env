"""A file that `run` reads is read once, as it was before the offline check existed.

Some inputs can be read only once: a process substitution (`<(cat file)`), a pipe on standard input, a named
FIFO. The offline check of a run reads each input and hands what it read to the run, so the run uses what was
checked and a one-pass input still works. These tests run the real command line with a fake `docker` first
on PATH (tests/fake_docker.py) and look at what the fake docker was asked to launch; a FIFO that is opened
twice would hang, so every run has a time limit.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_docker

STAGES = ['probe', 'boundary', 'preflight', 'agent', 'check']
PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_KEY'}
ENVIRONMENT = {'schema': 1, 'required_commands': [], 'probes': []}
LIMIT = 40
COUNT = '''
import atexit, json, os, sys
watch = json.loads(os.environ['WATCH'])
counts = {}
def hook(event, args):
    if event == 'open' and isinstance(args[0], str):
        for name, path in watch.items():
            if os.path.realpath(args[0]) == path:
                counts[name] = counts.get(name, 0) + 1
sys.addaudithook(hook)
atexit.register(lambda: open(os.environ['COUNTS'], 'w').write(json.dumps(counts)))
'''


def resolves(path, **options):
    """Whether a child process that is given the same descriptors finds something at `path` once it is resolved."""
    probe = 'from pathlib import Path; import sys; sys.exit(0 if Path(sys.argv[1]).resolve().exists() else 1)'
    return subprocess.run([sys.executable, '-c', probe, path], **options).returncode == 0


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        _, self.state, self.environment = fake_docker.install(self.root)
        self.environment['FIXTURE_ENDPOINT_KEY'] = 'fixture-key-0123456789abcdef'
        self.plan, self.endpoint = self.root / 'plan.json', self.root / 'endpoint.json'
        self.plan.write_text(json.dumps(PLAN))
        self.endpoint.write_text(json.dumps(ENDPOINT))

    def run_cli(self, *extra, plan=True, endpoint=True, **options):
        argv = ['run', '--project', self.project, '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease']
        if plan:
            argv += ['--plan', self.plan]
        if endpoint:
            argv += ['--endpoint', self.endpoint]
        return fake_docker.run_command_line([*argv, *extra], home=self.home, environment=self.environment,
                                            timeout=options.pop('timeout', LIMIT), **options)

    def launched(self):
        return [item['operation'][0] for item in fake_docker.read_lines(self.state / 'launches.jsonl')]

    def assertAsTheBaseDid(self, result, resolvable, reason, text):
        """What the base did with a descriptor that is a pipe, decided by trying its path in a child.

        macOS resolves /dev/fd/N and /dev/stdin to a path that can be opened, so the run reads the pipe once and
        launches every stage. Linux resolves them to /proc/PID/fd/pipe:[N], which does not exist: the base refuses
        such a path (c97a654 does exactly this) and so does the check; nothing is launched."""
        if resolvable:
            self.assertLaunchedEverything(result)
            return
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f'BLOCKED [{reason}]', result.stderr)
        self.assertIn(text, result.stderr)
        self.assertEqual(self.launched(), [])

    def assertLaunchedEverything(self, result):
        self.assertNotIn('BLOCKED', result.stderr)
        self.assertEqual(self.launched(), STAGES, result.stderr)


class OnePassInputTests(Fixture):
    def test_the_command_line_with_files_runs_through_every_stage(self):
        self.assertLaunchedEverything(self.run_cli())

    def test_an_endpoint_from_a_process_substitution(self):
        reader, writer = os.pipe()
        os.write(writer, json.dumps(ENDPOINT).encode())
        os.close(writer)
        try:
            name = f'/dev/fd/{reader}'
            resolvable = resolves(name, pass_fds=(reader,))
            result = self.run_cli('--endpoint', name, endpoint=False, pass_fds=(reader,))
        finally:
            os.close(reader)
        self.assertAsTheBaseDid(result, resolvable, 'invalid-endpoint', 'No such file or directory')

    def test_an_endpoint_from_standard_input_as_a_pipe(self):
        resolvable = resolves('/dev/stdin', input='')
        result = self.run_cli('--endpoint', '/dev/stdin', endpoint=False, input=json.dumps(ENDPOINT))
        self.assertAsTheBaseDid(result, resolvable, 'invalid-endpoint', 'No such file or directory')

    def test_an_endpoint_from_standard_input_as_a_file(self):
        with open(self.endpoint) as redirected:
            result = self.run_cli('--endpoint', '/dev/stdin', endpoint=False, stdin=redirected)
        self.assertLaunchedEverything(result)

    def test_an_endpoint_from_a_named_fifo(self):
        fifo = self.root / 'endpoint.fifo'
        os.mkfifo(fifo)

        def feed():
            with open(fifo, 'w') as stream:  # one writer: a second open for reading would block for good
                stream.write(json.dumps(ENDPOINT))
        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            result = self.run_cli('--endpoint', fifo, endpoint=False)
        except subprocess.TimeoutExpired:
            self.fail('the command line opened the FIFO twice and waited for ever')
        self.assertLaunchedEverything(result)

    def test_an_environment_file_from_a_process_substitution(self):
        reader, writer = os.pipe()
        os.write(writer, json.dumps(ENVIRONMENT).encode())
        os.close(writer)
        try:
            result = self.run_cli('--environment', f'/dev/fd/{reader}', pass_fds=(reader,))
        finally:
            os.close(reader)
        self.assertLaunchedEverything(result)

    def test_a_prompt_file_from_standard_input_as_a_pipe(self):
        self.plan.write_text(json.dumps({**PLAN, 'agents': [{'name': 'dev', 'prompt_file': '/dev/stdin', 'require_tools': ['read']}]}))
        resolvable = resolves('/dev/stdin', input='')
        result = self.run_cli(input='Read the specification')
        self.assertAsTheBaseDid(result, resolvable, 'invalid-plan', 'FileNotFoundError')

    def test_a_prompt_file_from_standard_input_as_a_file(self):
        self.plan.write_text(json.dumps({**PLAN, 'agents': [{'name': 'dev', 'prompt_file': '/dev/stdin', 'require_tools': ['read']}]}))
        prompt = self.root / 'prompt.md'
        prompt.write_text('Read the specification')
        with open(prompt) as redirected:
            result = self.run_cli(stdin=redirected)
        self.assertLaunchedEverything(result)

    def test_each_input_is_opened_as_often_as_before_the_check_existed(self):
        """The counts that the same command line had at the base of the offline check."""
        (self.root / 'prompt.md').write_text('Read the specification')
        (self.root / 'artifact.py').write_text('print(1)')
        environment, resources, plan = self.root / 'environment.json', self.root / 'resources.json', self.root / 'plan-files.json'
        environment.write_text(json.dumps(ENVIRONMENT))
        resources.write_text(json.dumps({'runtime': {'cpus': 1}}))
        plan.write_text(json.dumps({**PLAN, 'agents': [{'name': 'dev', 'prompt_file': 'prompt.md', 'require_tools': ['read']}],
                                    'checks': [{'name': 'oracle', 'argv': ['python3', '/opt/pi-scorer/artifact.py'], 'scorer': {
                                        'schema': 1, 'id': 'answer', 'version': '1',
                                        'assets': [{'source': 'artifact.py', 'target': 'artifact.py'}],
                                        'score_domain': {'min': 0, 'max': 1, 'direction': 'higher', 'pass_threshold': 1},
                                        'required_assertions': ['answer'], 'zero_test_policy': 'fail',
                                        'all_skipped_policy': 'fail'}}]}))
        watched = {'plan': plan, 'prompt file': self.root / 'prompt.md', 'endpoint': self.endpoint,
                   'environment': environment, 'resources': resources}
        self.environment.update(WATCH=json.dumps({name: str(path) for name, path in watched.items()}),
                                COUNTS=str(self.root / 'counts.json'))
        result = fake_docker.run_command_line(
            ['run', '--project', self.project, '--plan', plan, '--endpoint', self.endpoint, '--environment', environment,
             '--resources', resources, '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease'],
            home=self.home, environment=self.environment, timeout=LIMIT, prelude=COUNT)
        self.assertLaunchedEverything(result)
        counts = json.loads((self.root / 'counts.json').read_text())
        # The resource file is read twice at the base: by the run's admission and again by the host check.
        self.assertEqual(counts, {'plan': 1, 'prompt file': 1, 'endpoint': 1, 'environment': 1, 'resources': 2})


if __name__ == '__main__':
    unittest.main()
