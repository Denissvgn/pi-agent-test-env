"""The verdict and the reason name what really stopped a run: an interrupt that was asked for, or what a preflight met.

The real command line runs against the fake docker. Its preflight stage is the real worker code, which talks to a
stub server on 127.0.0.1 with a made-up key; its agent stage can wait for the interrupt that `steer` sends.
"""
import argparse
import contextlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts')]
import fake_docker  # noqa: E402
import indexed_contract  # noqa: E402
import indexed_execution  # noqa: E402
import inference_catalog  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
from numeric_server import NumericThreadingHTTPServer  # noqa: E402
from test_experiments import ExperimentFixture  # noqa: E402
from test_indexed_contract import config  # noqa: E402

KEY = 'made-up-key-0123456789abcdef'
BODY = 'words-that-only-the-server-wrote'

# Put in front of the agent branch of the fake docker: the preflight worker for real, and an agent that waits.
FRONT = r'''    elif operation[:1] == ['preflight']:
        sys.path.insert(0, RUNTIME)
        import worker
        control = next(item for item in args if ',dst=/opt/pi-control,' in item).split('src=', 1)[1].split(',', 1)[0]
        try:
            worker.preflight(json.loads((Path(control) / 'endpoint.json').read_text()), '--chat' in operation)
        except Exception as exc:
            print(f'PI_LAB_ERROR: {exc}', file=sys.stderr)
            sys.exit(2)
    elif operation[:1] == ['agent'] and os.environ.get('AGENT'):
        import io, contextlib, signal, time
        control = next(item for item in args if ',dst=/opt/pi-control,' in item).split('src=', 1)[1].split(',', 1)[0]
        task = json.load(open(args[args.index('--task') + 1].replace('/opt/pi-control', control, 1)))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            agent(args)
        lines = out.getvalue().splitlines()
        session = next(item for item in args if item.endswith(',dst=/pi-state') or ',dst=/pi-state,' in item)
        session = Path(session.split('src=', 1)[1].split(',', 1)[0]) / 'sessions'
        session.mkdir(parents=True, exist_ok=True)
        if not os.environ.get('NO_SESSION'):
            (session / 's.jsonl').write_text(json.dumps({'type': 'session', 'version': 3, 'id': task['session_id'],
                                                         'cwd': '/workspace'}) + '\n')
        if task.get('resume_session'):
            print('\n'.join(lines))
        else:
            sent = []
            signal.signal(signal.SIGUSR1, lambda *unused: sent.append(1))
            # `working` has written the start of its trace; `ended` has written all of it, and its container is up.
            print('\n'.join(lines if os.environ['AGENT'] == 'ended' else lines[:4]), flush=True)
            (state / 'agent.tmp').write_text(str(os.getpid()))
            (state / 'agent.tmp').replace(state / 'agent.pid')
            deadline = time.monotonic() + 60
            while not sent and time.monotonic() < deadline:
                time.sleep(.05)
            sys.exit(int(os.environ['AGENT_EXIT']))
'''
KILL = r'''elif args[:1] == ['kill']:
    import signal
    os.kill(int((state / 'agent.pid').read_text()), signal.SIGUSR1)
else:
    log('other.jsonl', '''


class Stub:
    """A model server whose answer `mode` chooses."""

    def __init__(self):
        self.mode = 'ok'
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def answer(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                status, headers = 200, {}
                chat = self.path.endswith('/chat/completions')
                body = {'data': [{'id': 'fixture-model', 'context_window': 4096 if stub.mode == 'context' else 8192}]}
                if chat:
                    body = {'id': 'reply', 'choices': [] if stub.mode == 'no-choices' else [{'message': {'content': 'ok'}}]}
                if stub.mode in ('401', '403', '500') or stub.mode == 'chat-500' and chat:
                    status, body = int(stub.mode[-3:]), {'error': BODY}
                elif stub.mode == 'redirect':
                    status, headers = 302, {'Location': f'http://elsewhere.invalid/{BODY}'}
                elif stub.mode == 'unknown':
                    body = {'data': [{'id': BODY}]}
                if self.path.endswith('/props'):
                    status = 404
                raw = BODY.encode() if stub.mode == 'junk' else json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_POST = answer

        self.server = NumericThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Runner(unittest.TestCase):
    """A home, a project, a fake docker and a stub server of one test."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.home, project = self.root / 'home', self.root / 'project'
        self.home.mkdir()
        project.mkdir()
        (project / 'SPEC.md').write_text('spec\n')
        _, self.state, self.environment = fake_docker.install(self.root)
        docker = Path(self.environment['PATH']) / 'docker'
        script = docker.read_text()
        branch, other = "    elif operation[:1] == ['agent']:\n", "else:\n    log('other.jsonl', "
        self.assertEqual((script.count(branch), script.count(other)), (1, 1))
        front = FRONT.replace('RUNTIME', repr(str(ROOT / 'runtime')))
        docker.write_text(script.replace(branch, front + branch).replace(other, KILL))
        self.environment['FIXTURE_API_KEY'] = KEY
        (self.root / 'plan.json').write_text(json.dumps({
            'schema': 1, 'required_paths': ['SPEC.md'],
            'agents': [{'name': 'dev', 'prompt': 'Read', 'require_tools': ['read']}],
            'checks': [{'name': 'oracle', 'argv': ['true']}]}))
        self.endpoint('endpoint.json', self.stub.port)
        self.endpoint('down.json', closed_port())

    def endpoint(self, name, port):
        (self.root / name).write_text(json.dumps({
            'base_url': f'http://127.0.0.1:{port}/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'}))

    def words(self, command, results, endpoint='endpoint.json', extra=()):
        words = [command, '--format', 'json', '--endpoint', str(self.root / endpoint), '--results-dir', str(results),
                 '--lock-file', str(self.root / 'lease'), *extra]
        if command == 'run':
            words += ['--project', str(self.root / 'project'), '--plan', str(self.root / 'plan.json')]
        return words

    def line(self, words, **environment):
        return fake_docker.run_command_line(words, home=self.home, environment={**self.environment, **environment},
                                            timeout=90)

    def failure(self, text):
        """The one failure object among the lines of stderr."""
        found = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
        self.assertEqual(len(found), 1, text)
        return found[0]


class Preflight(Runner):
    """One failed preflight reads the same from `run`, `smoke` and `preflight`."""

    # What the server does: the reason, the outcome of a run and its attribution.
    ANSWERS = {
        '401': ('endpoint-auth-failed', 'endpoint_auth_failed', 'endpoint'),
        '403': ('endpoint-auth-failed', 'endpoint_auth_failed', 'endpoint'),
        'unknown': ('model-not-found', 'blocked', 'configuration'),
        'context': ('context-too-small', 'blocked', 'configuration'),
        'down': ('endpoint-unreachable', 'endpoint_unreachable', 'endpoint'),
        'redirect': ('endpoint-redirected', 'endpoint_error', 'endpoint'),
        '500': ('endpoint-error', 'endpoint_error', 'endpoint'),
        'junk': ('preflight-failed', 'endpoint_error', 'endpoint'),
    }
    CHAT = {'chat-500': 'endpoint-error', 'no-choices': 'chat-failed'}  # only `preflight` sends a chat request

    def ask(self, mode, command):
        self.stub.mode = mode
        done = self.line(self.words(command, self.root / f'results-{mode}-{command}',
                                    'down.json' if mode == 'down' else 'endpoint.json'))
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        return json.loads(done.stdout), self.failure(done.stderr)

    def nothing_of_the_server(self, *values):
        text = json.dumps(values)
        for secret in (BODY, KEY, f'127.0.0.1:{self.stub.port}', 'elsewhere.invalid'):
            self.assertNotIn(secret, text)

    def test_run_smoke_and_preflight_give_the_same_reason_and_a_verdict_that_fits_it(self):
        for mode, (reason, outcome, attribution) in self.ANSWERS.items():
            for command in ('run', 'smoke', 'preflight'):
                with self.subTest(server=mode, command=command):
                    document, failure = self.ask(mode, command)
                    self.assertEqual((failure['status'], failure['reason'], failure['exit_code']), ('BLOCKED', reason, 2))
                    self.assertTrue(failure['remedy'])
                    if command == 'preflight':
                        self.assertEqual(document['reason'], reason)
                        self.assertTrue(document['remedy'])
                        found = (document['reason'], document['remedy'])
                    else:
                        infrastructure, verdict = document['infrastructure'], document['verdict']
                        self.assertEqual((infrastructure['reason'], verdict['reason']), (reason, reason))
                        self.assertEqual((verdict['outcome'], verdict['attribution'], verdict['phase'], verdict['stage']),
                                         (outcome, attribution, 'preflight', 'preflight'))
                        self.assertTrue(infrastructure['remedy'])
                        found = (infrastructure['reason'], infrastructure['remedy'])
                    # REASON-CODES.md attributes the code as the verdict does.
                    self.assertEqual(reasons.attribution(reason), attribution)
                    if reason != 'endpoint-redirected':  # its message names the host that the server sent the client to
                        self.nothing_of_the_server(found, failure)
                    else:
                        self.nothing_of_the_server(found)

    def test_a_failure_of_the_chat_request_is_named_by_preflight(self):
        for mode, reason in self.CHAT.items():
            with self.subTest(server=mode):
                document, failure = self.ask(mode, 'preflight')
                self.assertEqual((document['reason'], failure['reason']), (reason, reason))
                self.assertEqual(reasons.attribution(reason), 'endpoint')
                self.nothing_of_the_server(document['reason'], document['remedy'], failure)

    def test_every_code_of_a_preflight_is_met_above(self):
        met = {reason for reason, _, _ in self.ANSWERS.values()} | set(self.CHAT.values())
        self.assertEqual(met, set(lab.PREFLIGHT_REASONS))

    def test_an_indexed_preflight_that_stops_before_its_container_prints_the_failure_object(self):
        done = self.line(['preflight', '--inference-env', 'absent', '--session', 'trial', '--format', 'json',
                          '--catalog-dir', str(self.root / 'catalog'), '--secrets-dir', str(self.root / 'secrets'),
                          '--results-dir', str(self.root / 'results'), '--lock-file', str(self.root / 'lease')])
        document, failure = json.loads(done.stdout), self.failure(done.stderr)
        self.assertEqual((done.returncode, failure['exit_code']), (2, 2))
        self.assertEqual((document['infrastructure']['reason'], failure['reason']),
                         ('environment-not-found', 'environment-not-found'))
        self.assertTrue(failure['remedy'])

    def test_the_text_format_of_preflight_prints_its_document_only(self):
        self.stub.mode = '500'
        words = [word for word in self.words('preflight', self.root / 'results') if word not in ('--format', 'json')]
        done = self.line(words)
        self.assertEqual((done.returncode, json.loads(done.stdout)['reason'], done.stderr), (2, 'endpoint-error', ''))

    def test_the_line_of_the_test_container_is_read_from_its_start(self):
        (self.root / 'preflight').mkdir()
        phrases = ('Cannot reach API from the Pi container: x', 'Exact model ID not present in /models: m',
                   'Chat endpoint returned no choices', 'Configured context 2 exceeds 1', 'HTTP 401 from /models: x')
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                (self.root / 'preflight' / 'stderr.log').write_text(f'PI_LAB_ERROR: Something else: {phrase}\n')
                error = lab.preflight_error(argparse.Namespace(), self.root, 'preflight', {}, 'message')
                self.assertEqual(error.reason, 'preflight-failed')

    def test_the_remedy_of_an_unreachable_server_keeps_the_hint_about_the_host_mapping(self):
        (self.root / 'preflight').mkdir()
        (self.root / 'preflight' / 'stderr.log').write_text('PI_LAB_ERROR: Cannot reach API from the Pi container: x\n')
        with mock.patch.object(lab.cli_defaults, 'mapping_hint', return_value=' The mapping is off.'):
            error = lab.preflight_error(argparse.Namespace(), self.root, 'preflight', {}, 'message')
        self.assertEqual((error.reason, error.remedy),
                         ('endpoint-unreachable', reasons.remedy('endpoint-unreachable') + ' The mapping is off.'))


class Session:
    """What an admitted indexed environment gives the run: its endpoint, limits and a token. `later` answers the second stage."""

    def __init__(self, endpoint, request_limits, later=None):
        self.original, self.later, self.token, self.redaction = endpoint, later, KEY, []
        self.binding = {'configuration': {'endpoint': endpoint, 'request_limits': request_limits}}
        self.bindings, self.contract, self.credentials = {'preflight': self.binding}, {}, {}

    def endpoint(self):
        return dict(self.original)

    def stage(self, name, args):
        return (self.later if name == 'second' and self.later else self.endpoint()), self.token

    def continuation(self, renew=False):
        return self.token

    def release_segment(self):
        pass

    def bind_native_stage(self, stage):
        pass


class Indexed(Runner):
    """The preflights of a named environment: the one of a health check, and the one before a later stage."""

    def setUp(self):
        super().setUp()
        self.catalog = inference_catalog.Catalog(lab.normalize_endpoint, self.root / 'catalog', self.root / 'store')
        value = config()
        value['credential'] = {'source': 'none'}
        self.catalog.register('alpha', value)
        self.catalog.confirm('alpha', 'fixture')
        self.limits = self.catalog.freeze('alpha', 'fixture')['configuration']['request_limits']

    def session(self, later=None):
        return Session(lab.load_endpoint(self.root / 'endpoint.json'), self.limits, later)

    def call(self, function):
        """Run the command line in this process, with the fake docker and the homes of this test."""
        out, err = io.StringIO(), io.StringIO()
        environment = {**self.environment, 'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.root / 'config'),
                       'XDG_STATE_HOME': str(self.root / 'state'), 'PI_LAB_LOCK_FILE': str(self.root / 'lease'),
                       'PI_LAB_RESULTS_DIR': str(self.root / 'results')}
        with mock.patch.dict(os.environ, environment), mock.patch.dict(lab.OUTPUT), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = function()
        return code, out.getvalue(), err.getvalue()

    def test_a_health_check_prints_no_failure_object_for_the_preflight_inside_it(self):
        self.stub.mode = '401'
        (self.root / 'resources.json').write_text(json.dumps(
            {'schema': 1, 'runtime': {'cpus': 1, 'memory': '128m', 'pids_limit': 64, 'jobs': 1}}))
        where = ['--catalog-dir', str(self.root / 'catalog'), '--secrets-dir', str(self.root / 'store'),
                 '--session', 'fixture', '--format', 'json']
        image = ['--image', 'sha256:' + 'a' * 64, '--resources', str(self.root / 'resources.json'),
                 '--platform', 'linux/arm64']
        checks = (['env', 'check', '--id', 'alpha', *where, *image],
                  ['doctor', '--inference-env', 'alpha', *where, *image])
        session = self.session()

        @contextlib.contextmanager
        def admitted(lab_, args, *unused, **options):
            args._indexed_session = session
            yield session

        def refused(*unused, **options):
            raise indexed_contract.IndexedError('selection-conflict')

        for admission in (admitted, refused):
            with mock.patch.object(indexed_execution, 'admission', admission):
                for words in checks:
                    with self.subTest(admission=admission.__name__, command=words[0]):
                        code, out, err = self.call(lambda: lab.cli(words))
                        self.assertEqual((code, json.loads(out)['state'], err), (2, 'blocked', ''))
                with self.subTest(admission=admission.__name__, command='preflight'):
                    code, out, err = self.call(lambda: lab.cli(['preflight', '--inference-env', 'alpha', *where]))
                    self.assertEqual((code, self.failure(err)['reason']),
                                     (2, 'endpoint-auth-failed' if admission is admitted else 'selection-conflict'))

    def test_the_preflight_before_a_later_stage_names_its_reason(self):
        (self.root / 'plan.json').write_text(json.dumps({
            'schema': 1, 'required_paths': ['SPEC.md'],
            'agents': [{'name': name, 'prompt': 'Read', 'require_tools': ['read']} for name in ('first', 'second')],
            'checks': [{'name': 'oracle', 'argv': ['true']}]}))
        cases = {'model-not-found': ('endpoint_error', {'model': 'another-model'}),
                 'endpoint-unreachable': ('endpoint_unreachable',
                                          {'base_url': lab.load_endpoint(self.root / 'down.json')['base_url']})}
        for reason, (outcome, change) in cases.items():
            with self.subTest(reason=reason):
                args = lab.parser().parse_args(self.words('run', self.root / reason))
                args._indexed_session = self.session({**self.session().endpoint(), **change})
                args._indexed_binding, args._explicit_options = args._indexed_session.binding, ()

                def run():
                    lab.OUTPUT.update(json=True, op='run')
                    return lab.run_suite(args)

                code, out, err = self.call(run)
                result = json.loads(out)
                verdict = result['verdict']
                self.assertEqual((code, result['status'], result['infrastructure']['reason']), (1, 'FAIL', reason))
                self.assertEqual(result['invocation'], {'status': 'invalid', 'attempted_stages': 1})
                self.assertTrue(result['agents'][0]['invocation_verified'])
                self.assertEqual((verdict['outcome'], verdict['attribution'], verdict['stage'], verdict['reason']),
                                 (outcome, 'endpoint', 'preflight-2', reason))


class Interrupt(Runner):
    """`steer --interrupt` on a running agent stage, through the real command line."""

    def interrupted(self, *extra, agent='working', exit_code=1, **environment):
        results = self.root / 'results'
        words = self.words('run', results, extra=extra)
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), *words], cwd=self.home, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**self.child_environment(), 'AGENT': agent, 'AGENT_EXIT': str(exit_code), **environment})
        try:
            deadline = time.monotonic() + 60
            while not (self.state / 'agent.pid').exists():
                self.assertIsNone(process.poll(), 'the run ended before its agent stage waited')
                self.assertLess(time.monotonic(), deadline, 'the agent stage did not start')
                time.sleep(.05)
            steer = self.line(['steer', '--run', os.readlink(results / 'latest'), '--results-dir', str(results),
                               '--message', 'Stop and report.', '--interrupt'])
            self.assertEqual(steer.returncode, 0, steer.stdout + steer.stderr)
            out, err = process.communicate(timeout=90)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        result = json.loads(out)
        self.assertTrue(result['agents'][0]['process']['segments'][0]['process']['interrupts_applied'], err)
        return process.returncode, result

    def child_environment(self):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(('PI_', 'XDG_', 'DOCKER_', 'FAKE_DOCKER_')) and key not in ('PATH', 'HOME')}
        environment.update(self.environment, HOME=str(self.home), PYTHONDONTWRITEBYTECODE='1')
        return environment

    def verdict(self, result):
        value = result['verdict']
        return value['outcome'], value['attribution'], value['phase'], value['stage'], value['reason']

    OPERATOR = ('cancelled', 'operator', 'agent', 'agent-1-dev', 'interrupted')

    def test_a_stopped_agent_without_a_session_to_continue_is_cancelled_by_the_operator(self):
        code, result = self.interrupted(NO_SESSION='1')
        self.assertEqual((code, result['status'], result['termination']['reason']), (1, 'FAIL', 'interrupted'))
        self.assertIn('recovery_error', result['agents'][0]['process'])
        self.assertEqual(self.verdict(result), self.OPERATOR)

    def test_a_stopped_agent_without_a_turn_left_is_cancelled_by_the_operator(self):
        code, result = self.interrupted('--max-turns', '1')
        self.assertEqual((code, result['status'], len(result['agents'][0]['process']['segments'])), (1, 'FAIL', 1))
        self.assertEqual(self.verdict(result), self.OPERATOR)

    def test_an_agent_that_pi_ends_with_status_zero_after_the_interrupt_is_cancelled_too(self):
        code, result = self.interrupted('--max-turns', '1', exit_code=0)
        self.assertEqual((code, result['termination']['reason']), (1, 'completed'))
        self.assertEqual(self.verdict(result), self.OPERATOR)

    def test_a_stopped_stage_that_continues_has_the_outcome_of_the_continuation(self):
        code, result = self.interrupted()
        self.assertEqual((code, result['status'], result['verdict']['outcome']), (1, 'RECOVERED', 'pass_recovered'))

    def test_a_record_sealed_with_the_earlier_verdict_is_read_as_sealed(self):
        _, result = self.interrupted(NO_SESSION='1')
        run = Path(result['run_dir'])
        earlier = {**result['verdict'], 'outcome': 'infrastructure_fault', 'attribution': 'infrastructure',
                   'reason': 'recovery_error'}
        sealed = {}
        for name in ('result.json', 'summary.json'):
            record = json.loads((run / name).read_text())
            record['verdict'] = earlier
            (run / name).chmod(0o600)
            (run / name).write_text(json.dumps(record))
            sealed[name] = (run / name).read_bytes()
        status = self.line(['status', '--run', str(run), '--format', 'json'])
        self.assertEqual(json.loads(status.stdout)['verdict'], earlier, status.stderr)
        report = self.line(['report', '--run', str(run)])
        self.assertIn('infrastructure_fault', report.stdout, report.stderr)
        self.assertNotIn('cancelled', report.stdout)
        self.assertEqual({name: (run / name).read_bytes() for name in sealed}, sealed)

    def late(self, exit_code, **environment):
        """The interrupt lands after the agent has ended and settled, while its container is still up."""
        code, result = self.interrupted(agent='ended', exit_code=exit_code, **environment)
        self.assertEqual(len(result['assistance']['intervention_ids']), 1)
        return (code, result['status'], result['verdict']['outcome'], result['verdict']['reason'],
                result['termination']['reason'])

    def test_a_late_interrupt_after_a_completed_agent_that_continues_is_an_assisted_pass(self):
        code, result = self.interrupted(agent='ended', exit_code=0)
        # The outcome alone is also that of an interrupt that nothing followed: the stage has a second segment.
        self.assertEqual(len(result['agents'][0]['process']['segments']), 2)
        self.assertEqual((code, result['status'], result['verdict']['outcome'], result['verdict']['reason'],
                          result['termination']['reason']), (1, 'ASSISTED', 'pass_assisted', 'completed', 'completed'))

    def test_a_late_interrupt_after_a_completed_agent_without_a_session_is_a_recovery_error(self):
        self.assertEqual(self.late(0, NO_SESSION='1'),
                         (1, 'FAIL', 'infrastructure_fault', 'recovery_error', 'completed'))

    def test_a_late_interrupt_after_a_failed_agent_that_continues_is_a_recovered_pass(self):
        self.assertEqual(self.late(1), (1, 'RECOVERED', 'pass_recovered', 'completed', 'completed'))

    def test_a_late_interrupt_after_a_failed_agent_without_a_session_is_a_recovery_error(self):
        self.assertEqual(self.late(1, NO_SESSION='1'),
                         (1, 'FAIL', 'infrastructure_fault', 'recovery_error', 'interrupted'))

    def test_an_interrupt_after_a_completed_agent_does_not_cancel_the_run(self):
        code, result = self.interrupted('--max-turns', '1', agent='ended', exit_code=0)
        self.assertEqual((code, result['status'], result['verdict']['outcome']), (1, 'ASSISTED', 'pass_assisted'))

    def test_an_interrupt_after_an_agent_that_had_failed_leaves_the_failure_to_the_model(self):
        code, result = self.interrupted('--max-turns', '1', agent='ended', exit_code=1)
        self.assertEqual((code, result['status'], result['termination']['reason']), (1, 'FAIL', 'interrupted'))
        self.assertEqual(self.verdict(result), ('agent_incomplete', 'model', 'agent', 'agent-1-dev', 'process_error'))


class StoppedAgent(unittest.TestCase):
    """Records that no run of the command line above produces."""

    def record(self, evidence, **process):
        record = outcomes.initial()
        record['infrastructure'].update(status='ready', phase='agents')
        record['invocation'].update(status='invalid', attempted_stages=1)
        record['termination'].update(reason='interrupted', process_exit_code=1)
        record['agents'] = [{'name': 'dev', 'logs': 'agent-1-dev', 'process': {
            'exit_code': 1, 'started': True, 'cleanup_confirmed': True, 'termination_reason': 'interrupted',
            'interrupts_applied': ['command'], 'evidence': {'completion_verified': False, **evidence}, **process}}]
        record['status'], record['exit_code'] = outcomes.status(record)
        return record

    def test_a_settlement_that_says_it_was_aborted_is_a_stop(self):
        aborted = {'events': {'agent_settled': 1}, 'policy_errors': ['Pi settled with aborted work; no clean completion']}
        message = {'events': {'agent_settled': 1}, 'unsuccessful_messages': ['aborted']}
        for evidence in (aborted, message, {'events': {}}):
            with self.subTest(evidence=evidence):
                verdict = outcomes.verdict(self.record(evidence))
                self.assertEqual((verdict['outcome'], verdict['attribution']), ('cancelled', 'operator'))

    def test_a_fault_of_the_runner_is_still_named_over_the_interrupt(self):
        for fault in ('observation_error', 'budget_error', 'capture_errors', 'native_tool_budget_error'):
            with self.subTest(fault=fault):
                verdict = outcomes.verdict(self.record({'events': {}}, **{fault: True}))
                self.assertEqual((verdict['outcome'], verdict['reason']), ('infrastructure_fault', fault))

    def test_a_later_preflight_that_fails_after_an_agent_has_run_is_an_endpoint_outcome(self):
        record = self.record({'events': {}})
        record['agents'][0]['process'].pop('interrupts_applied')
        record['infrastructure'].update(status='failed', reason='model-not-found')
        record['termination']['reason'] = 'process_error'
        record['usage_summary'] = {'schema': 1, 'stages': [{'stage': 'preflight-2', 'kind': 'preflight'}]}
        verdict = outcomes.verdict(record)
        self.assertEqual((verdict['outcome'], verdict['attribution'], verdict['stage'], verdict['reason']),
                         ('endpoint_error', 'endpoint', 'preflight-2', 'model-not-found'))


class WithoutSavedEnvironment(ExperimentFixture):
    """`validate-experiment` and `experiment-prepare` when nothing names an endpoint."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root / 'config'), 'HOME': str(self.root),
                                             'PI_LAB_CONFIG_DIR': str(self.root / 'config' / 'lab')})
        patch.start()
        self.addCleanup(patch.stop)

    def command(self, *words):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(lab.OUTPUT), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.cli([*words, '--definition', str(self.root / 'experiment.json')])
        return code, out.getvalue(), err.getvalue()

    def test_validate_experiment_says_that_no_environment_is_saved_in_text_and_json(self):
        code, out, err = self.command('validate-experiment')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('BLOCKED [environment-no-environment]', err)
        self.assertIn('Remedy: Pass --endpoint', err)
        code, out, err = self.command('validate-experiment', '--format', 'json')
        failure = json.loads(err)
        self.assertEqual((code, out, failure['reason'], failure['exit_code']), (2, '', 'environment-no-environment', 2))
        self.assertIn('--endpoint', failure['remedy'])

    DRIVER = '''
import signal, sys, time
signal.alarm(60)  # no handler: the default action ends a hung child
sys.path.insert(0, sys.argv[1])
import experiments, pi_lab, resources
def wait(*arguments, **options):
    with open(sys.argv[2], 'w') as marker:  # closed before the signal: one that arrives while Python closes a
        marker.write('ready')               # forgotten file is dropped
    time.sleep(50)
experiments.validate = wait
resources.install_interrupt_handlers()
sys.exit(pi_lab.cli(sys.argv[3:]))
'''

    def test_validate_experiment_prints_its_failure_on_stderr_only_also_when_a_signal_stops_it(self):
        usage = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), 'validate-experiment',
                                '--format', 'json', '--no-such-option'], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=40, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        self.assertEqual((usage.returncode, usage.stdout, json.loads(usage.stderr)['reason']), (2, '', 'invalid-arguments'))
        ready = self.root / 'ready'
        words = ['validate-experiment', '--format', 'json', '--definition', str(self.root / 'experiment.json')]
        child = subprocess.Popen([sys.executable, '-c', self.DRIVER, str(ROOT / 'scripts'), str(ready), *words],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        try:
            deadline = time.monotonic() + 40
            while not (ready.exists() and ready.read_text() == 'ready'):
                self.assertIsNone(child.poll(), 'the command ended before it waited')
                self.assertLess(time.monotonic(), deadline, 'the command did not start')
                time.sleep(.05)
            child.send_signal(signal.SIGINT)
            out, err = child.communicate(timeout=40)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
        failure = json.loads(err)
        self.assertEqual((child.returncode, out, failure['status'], failure['reason']), (130, '', 'INTERRUPTED', 'interrupted'))

    def test_experiment_prepare_says_the_same_and_writes_nothing(self):
        code, out, err = self.command('experiment-prepare', '--experiment-dir', str(self.root / 'prepared'))
        self.assertEqual((code, out), (2, ''))
        self.assertIn('BLOCKED [environment-no-environment]', err)
        self.assertFalse((self.root / 'prepared').exists())

    def test_validate_experiment_still_accepts_a_named_endpoint_and_a_saved_environment(self):
        expected = {'valid': True, 'planned': 4, 'profile': 'builtin-only'}
        code, out, err = self.command('validate-experiment', '--endpoint', str(self.root / 'endpoint.json'),
                                      '--format', 'json')
        self.assertEqual((code, json.loads(out), err), (0, expected, ''))
        saved = lab.lab_env.endpoint_path()
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps(self.endpoint))
        code, out, err = self.command('validate-experiment')
        self.assertEqual((code, json.loads(out), err), (0, expected, ''))
        saved.unlink()
        for variant in self.definition['variants']:
            variant['endpoint'] = 'endpoint.json'
        self.write('experiment.json', self.definition)
        code, out, err = self.command('validate-experiment')
        self.assertEqual((code, json.loads(out), err), (0, expected, ''))


if __name__ == '__main__':
    unittest.main()
