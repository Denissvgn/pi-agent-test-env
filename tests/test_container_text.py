"""What a container prints, names and leaves behind: a run ends with a sealed record, and every command shows plain text.

The real command line runs against the fake docker, whose containers run the lines of Python that a test gives them."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts')]
import stage_control as controls  # noqa: E402
from test_interrupt_and_preflight_causes import Runner  # noqa: E402
from test_unreadable_outbox import ESCAPES, controls_in, strict  # noqa: E402

# A container runs the code of its operation, when there is some. An agent's code finds its trace in `lines`.
FRONT = r'''    if os.environ.get('CODE_' + operation[0].upper()):
        import contextlib, io, time
        def source(target):
            return Path(next(item for item in args if ',dst=' + target in item).split('src=', 1)[1].split(',', 1)[0])
        lines = []
        if operation[0] == 'agent':
            control, workspace = source('/opt/pi-control,'), source('/workspace')
            outbox = control / 'outbox'
            stage = json.loads((control / 'stage.json').read_text())
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                agent(args)
            lines = text.getvalue().splitlines()
        exec(os.environ['CODE_' + operation[0].upper()])
        print('\n'.join(lines), flush=True)
    el'''


class Scripted(Runner):
    def setUp(self):
        super().setUp()
        docker = Path(self.environment['PATH']) / 'docker'
        script, branch = docker.read_text(), "if operation[:1] == ['probe']:\n"
        self.assertEqual(script.count('    ' + branch), 1)
        docker.write_text(script.replace('    ' + branch, FRONT + branch))
        self.results = self.root / 'results'

    def runTest(self):
        """A test class may use one set-up for all its tests."""

    def plain(self, done):
        self.assertEqual(controls_in(done.stdout + done.stderr), [])
        self.assertNotIn('Traceback', done.stderr)
        return done


class Trace(Scripted):
    """A trace, an outbox or a check that is no such thing fails the agent or nothing: never the runner."""

    AGENTS = {
        'an event nested 100000 levels': ("lines.insert(5, '{\"type\":\"message_update\",\"assistantMessageEvent\":{\"type\":\"done\",\"x\":'"
                                          " + '[' * 100000 + ']' * 100000 + '}}')", 'agent_incomplete'),
        'an update whose type is a list': ("lines.insert(5, json.dumps({'type': 'message_update', 'assistantMessageEvent': {'type': []}}))",
                                           'agent_incomplete'),
        'a call whose id is a list': ("lines.insert(5, json.dumps({'type': 'tool_execution_start', 'toolCallId': [1], 'toolName': {}}))",
                                      'agent_incomplete'),
        'half of a character as session id': ("lines[0] = json.dumps({**json.loads(lines[0]), 'id': '\\ud800'})", 'agent_incomplete'),
        'half of a character as event type': ("lines.append(json.dumps({'type': '\\ud800'}))", 'agent_incomplete'),
        'half of a character in the final text': ("lines = [line.replace('\"text\": \"', '\"text\": \"\\\\ud800') for line in lines]", 'pass'),
        'counts of 4300 digits': ("import re; lines = [re.sub(r'\"(input|totalTokens)\": \\d+', r'\"\\1\": ' + '9' * 4300, line) for line in lines]", 'pass'),
        '400000 lines that are no JSON': ("lines = ['x'] * 400000 + lines", 'agent_incomplete'),
        'an event type of 12 MB': ("lines.insert(5, json.dumps({'type': 'x' * 12000000}))", 'agent_incomplete'),
        'an outbox without permissions': ('outbox.chmod(0)', 'pass'),
        'nested files in the outbox': ("[(outbox / name).write_text('[' * 65536) for name in ('heartbeat.json', 'limits_ack.json', 'steer_ack.json')]", 'pass'),
    }

    def ended(self, outcome, **code):
        done = self.plain(self.line(self.words('run', self.results), **code))
        document = strict(done.stdout)
        self.assertEqual((done.returncode, document['sealed'], document['verdict']['outcome'], document['verdict']['reason']),
                         (outcome != 'pass', True, outcome, 'completed'))
        listed = strict(self.line(['runs', 'list', '--format', 'json', '--results-dir', str(self.results)]).stdout)['runs']
        self.assertEqual([row['sealed'] for row in listed if row['id'] == Path(os.readlink(self.results / 'latest')).name], [True])

    def test_an_agent_that_prints_or_leaves_anything_ends_with_a_sealed_record(self):
        for name, (code, outcome) in self.AGENTS.items():
            with self.subTest(agent=name):
                self.ended(outcome, CODE_AGENT=code)

    def test_a_check_that_prints_no_utf8_is_a_check(self):
        self.ended('pass', CODE_CHECK=r"sys.stdout.buffer.write(b'\xff\xfe\n'); sys.stdout.flush()")


class Commands(unittest.TestCase):
    """Each command on one run whose agent put control characters wherever it can write text."""

    AGENT = r'''
E = ''' + repr(ESCAPES) + r'''
(outbox / 'heartbeat.json').write_text(json.dumps({'schema': 2, 'stage_id': stage['stage_id'], 'status': E, 'last_tool': E, 'recent_tools': [E]}))
sys.stderr.write(E + 'log\n')
(workspace / ('new\n' + E)).write_text(E + 'content\n')
os.mkfifo(workspace / ('left out\n' + E))
lines = [line.replace('"text": "', '"text": "' + json.dumps(E)[1:-1]) for line in lines]
'''

    @classmethod
    def setUpClass(cls):
        cls.fixture = Scripted()
        cls.addClassCleanup(cls.fixture.doCleanups)
        cls.fixture.setUp()
        cls.environment = {'CODE_AGENT': cls.AGENT}
        cls.ran = cls.fixture.line([word for word in cls.fixture.words('run', cls.fixture.results) if word not in ('--format', 'json')],
                                   **cls.environment)
        cls.run_root = os.readlink(cls.fixture.results / 'latest')

    def shown(self, *words, code=0, document=False, **environment):
        done = self.fixture.plain(self.fixture.line(words, **environment))
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return strict(done.stdout) if document else done.stdout + done.stderr

    def on_run(self, *words, **options):
        return self.shown(*words, '--results-dir', str(self.fixture.results), **options)

    def test_run(self):
        self.fixture.plain(self.ran)
        self.assertEqual(self.ran.returncode, 0, self.ran.stderr)
        self.assertIn('left out\\x0a\\x1b', self.ran.stderr)
        self.assertIn('\x9b', json.dumps(strict(self.ran.stdout), ensure_ascii=False))

    def test_smoke(self):
        self.shown(*self.fixture.words('smoke', self.fixture.root / 'smoke'), document=True, **self.environment)

    def test_status(self):
        words = ('status', '--run', self.run_root, '--stage', 'agent-1-dev')
        text = self.on_run(*words)
        self.assertIn('Heartbeat Status: \\x1b]0;t\\x07', text)
        self.assertIn('stderr.log', text)
        self.assertEqual(self.on_run(*words, '--format', 'json', document=True)['telemetry']['status'], ESCAPES)

    def test_status_with_watch(self):
        words = ('status', '--run', self.run_root, '--stage', 'agent-1-dev', '--watch')
        self.assertIn('\\x1b[2J', self.on_run(*words))
        self.on_run(*words, '--format', 'json', document=True)

    def test_runs(self):
        for words in (('list',), ('show', self.run_root), ('prune', '--keep', '0')):
            with self.subTest(command=words[0]):
                self.on_run('runs', *words)
                self.on_run('runs', *words, '--format', 'json', document=True)

    def test_report(self):
        self.assertIn('\\x1b[2J', self.on_run('report', '--run', self.run_root, '--agent-text'))

    def test_diff_and_apply(self):
        project = str(self.fixture.root / 'project')
        for words in (('diff', '--stat'), ('apply', '--check')):
            with self.subTest(command=words):
                self.assertIn('new\\x0a\\x1b', self.on_run(*words, '--run', self.run_root, '--project', project))
                self.on_run(*words, '--run', self.run_root, '--project', project, '--format', 'json', document=True)

    def test_leftovers_and_cleanup(self):
        self.on_run('leftovers', '--run', self.run_root)
        self.on_run('cleanup', '--run', self.run_root, '--lock-file', str(self.fixture.root / 'lease'))

    def test_a_probe_and_a_browser_that_print_control_characters(self):
        write = f'sys.stderr.write({ESCAPES!r}); print(json.dumps({{"browser_sandbox": {ESCAPES!r}}}, ensure_ascii=False)); sys.exit(3)'
        common = ('--results-dir', str(self.fixture.root / 'other'), '--lock-file', str(self.fixture.root / 'lease'))
        self.assertIn('\\x1b[2J', self.shown('preflight', '--endpoint', str(self.fixture.root / 'endpoint.json'), *common, code=2, CODE_PROBE=write))
        self.shown('browser-check', '--image', 'fixture', '--profile', 'browser', *common, code=2, document=True, CODE_BROWSER=write)
        self.shown('doctor', '--image', 'fixture', '--lock-file', str(self.fixture.root / 'lease'), code=2, CODE_PROBE=write)
        self.shown('doctor', '--image', 'fixture', '--lock-file', str(self.fixture.root / 'lease'), code=2, CODE_BOUNDARY=write)


class Operator(Scripted):
    """The commands of the operator work while the agent writes acknowledgements without an end."""

    AGENT = r'''
end = time.monotonic() + 60
(state / 'agent.tmp').write_text('1'); (state / 'agent.tmp').replace(state / 'agent.pid')
acks, count = outbox / 'acks', 0
acks.mkdir(exist_ok=True)
while time.monotonic() < end and not (state / 'stop').exists():
    for path in (control / 'inbox' / 'directives').glob('*.json'):
        order = json.loads(path.read_text()); count += 1
        answer = {key: order.get(key) for key in ('schema', 'id', 'run_id', 'attempt_id', 'stage_id', 'segment_id', 'expected_stage_revision')}
        answer.update(status=['active', 'observed', 'applied', 'rejected', str(count)][count % 5], budget_revision=count % 10000)
        (acks / 'new').write_text(json.dumps(answer)); (acks / 'new').replace(acks / path.name)
    if os.environ.get('CLOSED') and count > 5:
        outbox.chmod(0)
        while time.monotonic() < end and not (state / 'stop').exists(): time.sleep(.02)
    time.sleep(.01)
'''

    def wait(self, what, ready):
        deadline = time.monotonic() + 60
        while not ready():
            self.assertIsNone(self.process.poll(), 'the run ended before ' + what)
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(.05)

    def start(self, **environment):
        environment = {**{key: value for key, value in os.environ.items() if key != 'HOME' and key != 'PATH'
                          and not key.startswith(('PI_', 'XDG_', 'DOCKER_', 'FAKE_DOCKER_'))},
                       **self.environment, 'HOME': str(self.home), 'PYTHONDONTWRITEBYTECODE': '1', 'CODE_AGENT': self.AGENT, **environment}
        self.process = subprocess.Popen([sys.executable, str(ROOT / 'scripts/pi_lab.py'), *self.words('run', self.results)],
                                        cwd=self.home, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, env=environment)
        self.addCleanup(self.finish)
        self.wait('the agent started', (self.state / 'agent.pid').exists)
        self.run_root = Path(os.readlink(self.results / 'latest'))

    def finish(self):
        (self.state / 'stop').write_text('')
        for outbox in self.results.glob('*/controls/*/outbox'):
            outbox.chmod(0o700)
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate()

    def operate(self, *words):
        done = self.plain(self.line([*words, '--run', str(self.run_root)]))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return strict(done.stdout)

    def events(self, status):
        return [event for event in controls.history(self.run_root) if event['status'] == status]

    def statuses(self, command):
        return sorted(event['child_status'] for event in self.events('observed') if event.get('id') == command['command_id'])

    def cancelled(self):
        self.process.send_signal(signal.SIGTERM)
        out, err = self.process.communicate(timeout=60)
        document = strict(out)
        self.assertEqual((document['status'], document['sealed'], document['verdict']['outcome']), ('INTERRUPTED', True, 'cancelled'), err)
        self.assertNotEqual(document['verdict']['reason'], 'internal-error')

    ALL = ['active', 'applied', 'observed', 'rejected', 'unknown']

    def test_steer_a_new_limit_and_a_cancel_work_and_the_record_counts_what_was_left_out(self):
        self.start()
        first = self.operate('steer', '--message', 'one')
        self.wait('every status was seen', lambda: self.statuses(first) == self.ALL)
        time.sleep(1)  # some more passes of the loop, each of which meets a new acknowledgement
        self.assertEqual(self.statuses(first), self.ALL)
        self.assertEqual(self.operate('extend-budget', '--turns', '+1', '--wait-seconds', '10')['status'], 'applied')
        second = self.operate('steer', '--message', 'two')
        self.wait('the second command was seen', lambda: self.statuses(second))
        self.cancelled()
        counted = [event for event in self.events('observed') if 'observations_left_out' in event]
        self.assertEqual([(event['trusted'], event.get('child_status')) for event in counted], [(False, None)])
        self.assertGreater(counted[0]['observations_left_out'], 0)

    def test_a_history_full_of_observations_leaves_room_for_the_operator(self):
        self.start()
        first = self.operate('steer', '--message', 'one')
        self.wait('an acknowledgement was seen', lambda: self.statuses(first))
        with controls.history_lock(self.run_root):
            known = controls.history(self.run_root)
            sample = next(event for event in known if event['status'] == 'observed')
            with (self.run_root / 'interventions.jsonl').open('a') as history:
                history.writelines(json.dumps({**sample, 'sequence': number, 'observation_digest': f'{number:064d}'}) + '\n'
                                   for number in range(len(known) + 1, 10_050))
        self.operate('steer', '--message', 'two')
        self.assertEqual(self.operate('extend-budget', '--turns', '+1', '--wait-seconds', '10')['status'], 'applied')
        self.cancelled()

    def test_an_outbox_that_the_agent_closed_leaves_the_operator_in_control(self):
        self.start(CLOSED='1')
        self.operate('steer', '--message', 'one')
        self.wait('the outbox was closed', lambda: any(path.stat().st_mode & 0o777 == 0
                                                       for path in self.results.glob('*/controls/*/outbox')))
        time.sleep(1)
        self.assertEqual(self.plain(self.line(['status', '--run', str(self.run_root)])).returncode, 0)
        self.operate('steer', '--message', 'two')
        self.assertEqual(self.operate('extend-budget', '--turns', '+1', '--wait-seconds', '10')['status'], 'applied')
        self.cancelled()


if __name__ == '__main__':
    unittest.main()
