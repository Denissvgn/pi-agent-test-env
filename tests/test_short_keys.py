"""A key that is too short to be told from ordinary text is not removed from output, and the record says so.

Redaction replaces a value wherever it occurs. The dummy key `test` of a local server damaged the model id
`test-model` in the trace, and a correct run failed; the key `k` turned `docker` into another word, in reason
codes too. The rule is one function for the host and the containers, and every longer secret is still removed.
"""
import contextlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import fake_docker  # noqa: E402
from application_credentials import Redactor  # noqa: E402
import inference_gateway  # noqa: E402
import key_rules  # noqa: E402
import pi_lab as lab  # noqa: E402
import test_inference_broker  # noqa: E402
import worker  # noqa: E402
from numeric_server import NumericHTTPServer

LONG = 'fixture-key-0123456789abcdef'
APPLICATION = 'application-secret-0123456789'
MODEL = 'test-model'


class RuleTests(unittest.TestCase):
    def test_a_value_of_eight_characters_is_removed_and_a_shorter_one_is_not(self):
        for value, removed in (('k', False), ('1234567', False), ('\u00fc' * 7, False), ('12345678', True), (LONG, True)):
            with self.subTest(value=value):
                text = f'before {value} after'
                self.assertEqual(Redactor([value]).value(text), 'before <REDACTED> after' if removed else text)
                self.assertEqual(Redactor([value]).contains(text.encode()), removed)
                self.assertEqual(inference_gateway.Scrubber([value]).feed(text.encode(), True).decode(),
                                 'before [REDACTED] after' if removed else text)
                self.assertEqual(key_rules.skips_redaction(['', LONG, value]), not removed)
        self.assertFalse(key_rules.skips_redaction([]))
        self.assertFalse(key_rules.skips_redaction(['', None]))

    def test_the_other_secrets_beside_a_short_key_are_still_removed(self):
        self.assertEqual(Redactor(['test', APPLICATION]).value(f'{MODEL} {APPLICATION}'), f'{MODEL} <REDACTED>')
        scrubber = inference_gateway.Scrubber(['test', LONG])
        self.assertEqual(scrubber.feed(f'{MODEL} {LONG}'.encode(), True).decode(), f'{MODEL} [REDACTED]')

    def test_a_caller_that_promises_to_remove_its_values_gets_every_length(self):
        self.assertEqual(Redactor(['k'], short=True).value('a k b'), 'a <REDACTED> b')


class CommandLine(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home, self.project, self.store = self.root / 'home', self.root / 'project', self.root / 'secrets'
        self.home.mkdir()
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification of the test')
        _, self.state, self.environment = fake_docker.install(self.root)
        self.environment.update(PI_LAB_SECRETS_DIR=str(self.store), PI_LAB_CONFIG_DIR=str(self.root / 'config'))
        self.plan = {'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Read the test', 'require_tools': ['read']}],
                     'checks': [{'name': 'oracle', 'argv': ['true']}]}
        self.write('endpoint.json', {'base_url': 'http://example.invalid/v1', 'model': MODEL, 'context_window': 8192, 'max_tokens': 1024,
                                     'api_key_env': 'FIXTURE_API_KEY'})

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value))

    def command(self, *argv, input=None, **environment):
        return fake_docker.run_command_line(argv, home=self.home, environment={**self.environment, **environment}, timeout=60, input=input)

    def run_command(self, *extra, **environment):
        self.write('plan.json', self.plan)
        return self.command('run', '--project', self.project, '--plan', self.root / 'plan.json', '--endpoint', self.root / 'endpoint.json',
                            '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease', *extra, **environment)


class RunTests(CommandLine):
    def test_a_run_with_the_key_test_analyses_the_trace_unchanged_and_says_so(self):
        done = self.run_command(FIXTURE_API_KEY='test')
        result = json.loads(done.stdout)
        self.assertEqual((done.returncode, result['status']), (0, 'PASS'), done.stderr)
        self.assertEqual(result['redaction'], 'skipped_short_key')
        run = Path(result['run_dir'])
        self.assertEqual(json.loads((run / 'result.json').read_text())['redaction'], 'skipped_short_key')
        stage = result['agents'][0]
        self.assertTrue(stage['invocation_verified'])
        process = json.loads((run / stage['logs'] / 'process.json').read_text())
        self.assertEqual(process['segments'][-1]['process']['redaction'], 'skipped_short_key')
        trace = Path(process['segments'][-1]['logs']) / 'stdout.jsonl'
        self.assertIn(f'"{MODEL}"', trace.read_text())
        self.assertNotIn('REDACTED', trace.read_text())
        self.assertEqual(done.stderr.count('Warning: the key of the model endpoint'), 1)
        self.assertNotIn('test', done.stderr.split('Warning: ', 1)[1].splitlines()[0].replace('latest', ''))

    def test_a_long_key_is_removed_as_before_and_nothing_is_recorded(self):
        self.write('endpoint.json', {'base_url': 'http://example.invalid/v1', 'model': 'org/' + LONG, 'context_window': 8192, 'max_tokens': 1024,
                                     'api_key_env': 'FIXTURE_API_KEY'})
        done = self.run_command(FIXTURE_API_KEY=LONG)  # the trace of this model holds the key
        result = json.loads(done.stdout)
        self.assertNotIn('redaction', result)
        self.assertNotIn('Warning: the key', done.stderr)
        traces = [path.read_text() for path in Path(result['run_dir']).rglob('stdout.jsonl')]
        self.assertTrue(any('<REDACTED>' in text for text in traces))
        self.assertFalse(any(LONG in text for text in traces))

    def test_the_application_credential_of_the_same_run_is_still_removed(self):
        """The fake agent prints a trace that names the model; here the model id holds the credential."""
        lab.secret_store.write_secret('PERSONA', APPLICATION, self.store)
        self.plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'PERSONA'}
        self.write('endpoint.json', {'base_url': 'http://example.invalid/v1', 'model': f'{MODEL}-{APPLICATION}', 'context_window': 8192,
                                     'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'})
        done = self.run_command(FIXTURE_API_KEY='test')
        result = json.loads(done.stdout)
        self.assertEqual(result['redaction'], 'skipped_short_key')
        trace = '\n'.join(path.read_text() for path in Path(result['run_dir']).rglob('stdout.jsonl'))
        self.assertIn(f'{MODEL}-<REDACTED>', trace)
        self.assertNotIn(APPLICATION, trace)

    def test_a_one_character_key_leaves_reason_codes_and_messages_readable(self):
        self.environment['FAKE_DOCKER_ARCH'] = 'x86_64'
        self.environment['FAKE_DOCKER_IMAGE_ARCH'] = 'arm64'
        done = self.run_command('--format', 'json', FIXTURE_API_KEY='k')
        failure, document = json.loads(done.stderr), json.loads(done.stdout)  # one document each: no warning line among them
        self.assertEqual((failure['reason'], document['infrastructure']['reason']), ('image-platform-mismatch',) * 2)
        self.assertNotIn('REDACTED', done.stdout + done.stderr)
        self.assertEqual(document['redaction'], 'skipped_short_key')
        (Path(self.environment['PATH']) / 'docker').unlink()
        done = self.run_command('--format', 'json', FIXTURE_API_KEY='k')
        self.assertEqual(json.loads(done.stderr)['reason'], 'docker-cli-missing')
        self.assertEqual(json.loads(done.stdout)['infrastructure']['reason'], 'docker-cli-missing')

    def test_preflight_and_doctor_say_it_too(self):
        done = self.command('preflight', '--endpoint', self.root / 'endpoint.json', '--results-dir', self.root / 'results', '--lock-file',
                            self.root / 'lease', FIXTURE_API_KEY='test')
        self.assertEqual(json.loads(done.stdout)['redaction'], 'skipped_short_key')
        self.assertEqual(done.stderr.count('Warning: the key of the model endpoint'), 1)
        done = self.command('doctor', '--skip-network', '--endpoint', self.root / 'endpoint.json', '--lock-file', self.root / 'lease',
                            FIXTURE_API_KEY='test')
        row = next(row for row in json.loads(done.stdout)['checks'] if row['check'] == 'endpoint-key')
        self.assertEqual(row['status'], 'warn')
        self.assertIn('not removed from output', row['detail'])


class GatewayTests(unittest.TestCase):
    """Indexed and parallel runs: the workers hold tokens, the key stays with the gateway of the host."""

    def test_the_receipt_of_the_gateway_says_it_and_the_warning_is_asked_for_once(self):
        for where, key, skipped in (('upstream_key', 'test', True), ('routes', 'test', True), ('upstream_key', LONG, False)):
            with self.subTest(where=where, key=key):
                fixture = test_inference_broker.BrokerTests('test_unknown_remote_completion_quarantines_after_physical_cleanup')
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                fixture.lab.note_short_key = mock.Mock()
                fixture.payload['upstream_key'] = key if where == 'upstream_key' else LONG
                if where == 'routes':
                    fixture.payload['routes'] = {'builder': {'upstream_key': key}}
                with mock.patch.object(test_inference_broker.inference_broker, 'urlopen', fixture.health), fixture.owner():
                    pass
                receipt = json.loads((fixture.root / 'gateway-receipt.json').read_text())
                self.assertEqual(receipt.get('redaction'), 'skipped_short_key' if skipped else None)
                self.assertEqual(fixture.lab.note_short_key.call_count, int(skipped))


class StoreTests(CommandLine):
    def test_storing_a_short_key_needs_the_option(self):
        path = self.store / 'FIXTURE_API_KEY'
        for argv, text in ((('--stdin',), 'test'), (('--from-file', self.root / 'key.txt'), None)):
            (self.root / 'key.txt').write_text('test')
            with self.subTest(argv=argv[0]):
                done = self.command('secrets', 'set', 'FIXTURE_API_KEY', *argv, input=text)
                self.assertEqual(done.returncode, 2)
                self.assertIn('BLOCKED [invalid-secret]', done.stderr)
                self.assertIn('--allow-short-key', done.stderr)
                self.assertFalse(path.exists())
                done = self.command('secrets', 'set', 'FIXTURE_API_KEY', *argv, '--allow-short-key', input=text)
                self.assertEqual((done.returncode, path.read_text()), (0, 'test'), done.stderr)
                path.unlink()
        self.assertEqual(self.command('secrets', 'set', 'FIXTURE_API_KEY', '--stdin', input='12345678').returncode, 0)

    def save(self, *extra, **environment):
        return self.command('env', 'save', '--base-url', 'http://model-server:9/v1', '--model', MODEL, '--api-key-env', 'FIXTURE_API_KEY',
                            '--context-window', '8192', '--max-tokens', '1024', '--no-verify', *extra, **environment)

    def test_saving_an_environment_with_a_short_key_needs_the_option(self):
        saved = self.root / 'config' / 'endpoint.json'
        done = self.save(FIXTURE_API_KEY='test')
        self.assertEqual((done.returncode, json.loads(done.stdout)['reason']), (2, 'invalid-secret'))
        self.assertIn('--allow-short-key', done.stdout)
        self.assertFalse(saved.exists())
        self.assertEqual(self.save('--allow-short-key', FIXTURE_API_KEY='test').returncode, 0)
        self.assertTrue(saved.exists())
        saved.unlink()
        self.assertEqual(self.save('--no-auth').returncode, 0)  # the stored dummy value is long enough
        self.assertEqual(self.save().returncode, 0)


class Echo:
    """A server that lists the model, and that quotes the key when it answers with an error."""

    def __init__(self, status=200):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def do_GET(self):
                key = self.headers.get('Authorization', '').removeprefix('Bearer ')
                body = json.dumps({'data': [{'id': MODEL, 'context_window': 8192}]} if status == 200 else {'error': f'invalid key {key}'}).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = NumericHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}/v1'
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LiveTests(CommandLine):
    def server(self, status=200):
        server = Echo(status)
        self.addCleanup(server.close)
        return server

    def test_an_environment_saved_earlier_with_a_short_key_keeps_working_with_a_warning(self):
        (self.root / 'config').mkdir()
        self.write('config/endpoint.json', {'base_url': self.server().url, 'model': MODEL, 'context_window': 8192, 'max_tokens': 1024,
                                            'api_key_env': 'FIXTURE_API_KEY'})
        self.assertEqual(self.command('env', 'confirm', '--session', 's1').returncode, 0)
        done = self.command('env', 'status', '--session', 's1', FIXTURE_API_KEY='test')
        report = json.loads(done.stdout)
        self.assertEqual((report['state'], report['health']['redaction']), ('ready', 'skipped_short_key'), done.stdout)
        self.write('plan.json', self.plan)
        done = self.command('run', '--project', self.project, '--plan', self.root / 'plan.json', '--session', 's1', '--results-dir',
                            self.root / 'results', '--lock-file', self.root / 'lease', FIXTURE_API_KEY='test')
        self.assertEqual(json.loads(done.stdout)['status'], 'PASS', done.stderr)
        self.assertEqual(done.stderr.count('Warning: the key of the model endpoint'), 1)

    def test_an_error_text_that_quotes_a_short_key_is_withheld(self):
        endpoint = {'base_url': self.server(401).url, 'model': MODEL, 'context_window': 8192, 'max_tokens': 1024}
        for key, shown in (('test', 'is withheld'), (LONG, 'invalid key <REDACTED>')):
            with self.subTest(key=key), mock.patch.dict(os.environ, {'PI_LAB_API_KEY': key}), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(RuntimeError) as caught:
                    worker.preflight(endpoint)
                self.assertIn('HTTP 401 from /models', str(caught.exception))
                self.assertIn(shown, str(caught.exception))
                self.assertNotIn(f'key {key}', str(caught.exception))

    def test_a_key_that_no_header_can_carry_is_not_quoted(self):
        for key in ('a\nb', 'a\rb'):
            status, detail, _ = lab.host_endpoint_check({'base_url': 'http://127.0.0.1:9/v1', 'model': MODEL}, key)
            self.assertEqual(status, 'fail')
            self.assertIn('line break', detail)
            self.assertNotIn(repr(key)[1:-1], detail)


if __name__ == '__main__':
    unittest.main()
