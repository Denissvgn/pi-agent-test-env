"""No opener of this package follows a redirect, so the key of the endpoint stays with the endpoint.

Two servers on 127.0.0.1: one answers every request with a redirect, the other is the target and writes down
what reaches it. Nothing else is contacted.
"""
import argparse
import ast
import contextlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import fake_docker  # noqa: E402
import inference_broker  # noqa: E402
import lab_env  # noqa: E402
import no_redirects  # noqa: E402
import pi_lab as lab  # noqa: E402
import worker  # noqa: E402
from numeric_server import NumericHTTPServer

KEY = 'fixture-key-0123456789abcdef'
PATH_SECRET = 'path-and-query-of-the-target'
STATUSES = (301, 302, 303, 307, 308)
MODELS = {'object': 'list', 'data': [{'id': 'fixture-model', 'context_window': 8192}]}


class Server:
    """Answers with `status` and `headers`, or with the model list, and keeps every request it gets."""

    def __init__(self):
        self.requests = []
        self.status, self.location, self.body, self.redirected = 200, None, json.dumps(MODELS).encode(), lambda path: True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def answer(self):
                size = int(self.headers.get('Content-Length', '0'))
                self.rfile.read(size)
                outer.requests.append((self.command, self.path, self.headers.get('Authorization')))
                redirect = outer.location is not None and outer.redirected(self.path)
                self.send_response(outer.status if redirect or outer.location is None else 200)
                if redirect:
                    self.send_header('Location', outer.location)
                self.send_header('Content-Length', str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)
            do_GET = do_POST = answer
        self.server = NumericHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_port
        self.url = f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TwoServers(unittest.TestCase):
    def setUp(self):
        self.first, self.target = Server(), Server()
        self.addCleanup(self.first.close)
        self.addCleanup(self.target.close)
        self.endpoint = {'base_url': self.first.url + '/v1', 'model': 'fixture-model', 'context_window': 8192, 'max_tokens': 1024,
                         'api_key_env': 'FIXTURE_API_KEY'}

    def redirect(self, status=302, location=None):
        self.first.requests.clear()
        self.first.status = status
        self.first.location = f'{self.target.url}/v1/models?{PATH_SECRET}' if location is None else location

    def assertOneRequestAndNoKeyElsewhere(self):
        self.assertEqual(len(self.first.requests), 1, self.first.requests)
        self.assertEqual(self.target.requests, [])

    def assertNamesTheHostOnly(self, text):
        self.assertIn('host 127.0.0.1', text)
        self.assertNotIn(PATH_SECRET, text)
        self.assertNotIn(str(self.target.port), text)
        self.assertNotIn(KEY, text)


class OpenerTests(TwoServers):
    def call(self, name):
        """Each opener with the key, and the reason it reports: None where it has no reason code."""
        if name == 'env discover':
            with mock.patch.dict(os.environ, {'FIXTURE_API_KEY': KEY}), self.assertRaises(lab_env.EnvError) as caught:
                lab_env.discover(self.endpoint['base_url'], 'FIXTURE_API_KEY')
            return caught.exception.reason, str(caught.exception).split(': ', 1)[1]
        if name == 'env check':
            with mock.patch.dict(os.environ, {'FIXTURE_API_KEY': KEY}), self.assertRaises(lab_env.EnvError) as caught:
                lab_env.health_check(self.endpoint)
            return caught.exception.reason, str(caught.exception).split(': ', 1)[1]
        if name == 'doctor':
            status, detail, reason = lab.host_endpoint_check(self.endpoint, KEY)
            self.assertEqual(status, 'fail')
            return reason, detail
        if name == 'worker':
            with mock.patch.dict(os.environ, {'PI_LAB_API_KEY': KEY}), self.assertRaises(RuntimeError) as caught:
                worker.preflight(self.endpoint)
            self.assertTrue(str(caught.exception).startswith(no_redirects.MARK))
            return 'endpoint-redirected', str(caught.exception)
        with self.assertRaises(OSError) as caught:
            inference_broker.urlopen(self.first.url + '/health', timeout=5)
        return 'endpoint-redirected', str(caught.exception.reason)

    def test_every_opener_stops_at_every_redirect(self):
        for name in ('env discover', 'env check', 'doctor', 'worker', 'broker health'):
            for status in STATUSES:
                with self.subTest(opener=name, status=status):
                    self.redirect(status)
                    reason, text = self.call(name)
                    self.assertEqual(reason, 'endpoint-redirected')
                    self.assertIn(f'HTTP {status}', text)
                    self.assertNamesTheHostOnly(text)
                    self.assertOneRequestAndNoKeyElsewhere()

    def test_a_redirect_to_the_same_host_is_refused_too(self):
        for location in (self.first.url + '/elsewhere', '/elsewhere', 'elsewhere'):
            for name in ('env discover', 'env check', 'doctor', 'worker'):
                with self.subTest(location=location, opener=name):
                    self.redirect(307, location)
                    reason, text = self.call(name)
                    self.assertEqual(reason, 'endpoint-redirected')
                    self.assertNotIn('elsewhere', text)
                    self.assertOneRequestAndNoKeyElsewhere()

    def test_a_chat_request_is_not_repeated_at_the_target_either(self):
        self.redirect(307)
        self.first.redirected = lambda path: path.endswith('/chat/completions')
        with mock.patch.dict(os.environ, {'FIXTURE_API_KEY': KEY, 'PI_LAB_API_KEY': KEY}):
            with self.assertRaises(lab_env.EnvError) as caught:
                lab_env.health_check(self.endpoint)
            self.assertEqual(caught.exception.reason, 'endpoint-redirected')
            with self.assertRaisesRegex(RuntimeError, no_redirects.MARK):
                worker.preflight(self.endpoint, chat=True)
        self.assertEqual(self.target.requests, [])

    def test_a_server_that_redirects_only_the_optional_properties_stays_usable(self):
        """Servers with a web interface send unknown paths to it; /props is a hint that may be absent."""
        self.redirect(302)
        self.first.redirected = lambda path: path.endswith('/props')
        with mock.patch.dict(os.environ, {'FIXTURE_API_KEY': KEY, 'PI_LAB_API_KEY': KEY}):
            self.assertEqual(lab_env.discover(self.endpoint['base_url'], 'FIXTURE_API_KEY')['models'][0]['id'], 'fixture-model')
            self.assertEqual(lab_env.health_check(self.endpoint, chat=False)['models_listed'], 1)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                worker.preflight(self.endpoint)
        self.assertIn('"model_found": true', output.getvalue())
        self.assertEqual(self.target.requests, [])

    def test_without_a_redirect_the_openers_work_as_before(self):
        with mock.patch.dict(os.environ, {'FIXTURE_API_KEY': KEY}):
            self.assertEqual(lab_env.discover(self.endpoint['base_url'], 'FIXTURE_API_KEY')['auth'], 'key')
        self.assertEqual(lab.host_endpoint_check(self.endpoint, KEY)[0], 'ok')
        self.assertEqual({key for _, _, key in self.first.requests}, {'Bearer ' + KEY})
        with inference_broker.urlopen(self.first.url + '/health', timeout=5) as reply:
            self.assertEqual(reply.status, 200)


class MessageTests(unittest.TestCase):
    def test_the_target_is_named_by_its_host_on_one_printable_line(self):
        for location, shown in (('http://user:pass@target.invalid:81/secret?key=1#f', 'host target.invalid'),
                                ('//other.invalid/x', 'host other.invalid'), ('/x', 'host base.invalid'),
                                ('http://a\x1b7b\x85.invalid/', 'host a\\x1b7b\\x85.invalid'),
                                ('http://a\r\nBLOCKED.invalid/', 'host ablocked.invalid'),
                                ('http://a\u202eb.invalid/', 'host a\\u202eb.invalid'),
                                ('javascript:alert(1)', 'an address without a host'), ('http://[broken', 'an address without a host'),
                                ('', 'an address without a host'), ('http://' + 'a' * 5000 + '/', 'host ' + 'a' * 253)):
            with self.subTest(location=location[:40]):
                self.assertEqual(no_redirects.target_host(location, 'http://base.invalid/v1/models'), shown)

    def test_no_module_of_the_package_builds_another_opener(self):
        """urlopen and build_opener follow redirects; only no_redirects.py may touch them."""
        found = []
        for path in sorted([*(ROOT / 'scripts').rglob('*.py'), *(ROOT / 'runtime').rglob('*.py')]):
            for node in ast.walk(ast.parse(path.read_text())):
                names = [alias.name for alias in node.names] if isinstance(node, ast.ImportFrom) and node.module == 'urllib.request' else \
                    [node.attr] if isinstance(node, ast.Attribute) else []
                found += [path.name for name in names if name in ('build_opener', 'urlopen', 'HTTPRedirectHandler', 'install_opener', 'urlretrieve')]
        self.assertEqual(set(found), {'no_redirects.py'})


class RunTests(unittest.TestCase):
    """What the parent makes of the line that a preflight container wrote."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / 'preflight').mkdir()

    def stderr(self, text):
        (self.root / 'preflight' / 'stderr.log').write_text(text)

    def failure(self):
        return lab.preflight_error(argparse.Namespace(endpoint='named'), self.root, 'preflight', {}, 'message')

    def test_the_run_is_blocked_with_the_reason_and_the_host(self):
        self.stderr('warning\nPI_LAB_ERROR: ' + no_redirects.MARK + '/models: ' + str(
            no_redirects.EndpointRedirected(302, 'http://target.invalid/' + PATH_SECRET, 'http://base.invalid').reason) + '\n')
        error = self.failure()
        self.assertEqual(error.reason, 'endpoint-redirected')
        self.assertIn('host target.invalid', str(error))
        self.assertNotIn(PATH_SECRET, str(error))

    def test_text_that_a_server_sent_is_not_taken_for_a_redirect(self):
        for text in ('', 'PI_LAB_ERROR: HTTP 500 from /models: ' + no_redirects.MARK + 'x\n',
                     'PI_LAB_ERROR: HTTP 500 from /models: text\nPI_LAB_ERROR: ' + no_redirects.MARK + 'x\n'):
            self.stderr(text)
            self.assertNotEqual(self.failure().reason, 'endpoint-redirected', text)
        (self.root / 'preflight' / 'stderr.log').unlink()
        self.assertEqual(self.failure().reason, 'preflight-failed')

    def test_run_and_preflight_report_the_redirect_of_a_stage_container(self):
        """The real command line; the fake docker hands the preflight stage to the real worker code."""
        first, target = Server(), Server()
        self.addCleanup(first.close)
        self.addCleanup(target.close)
        first.status, first.location = 302, f'{target.url}/v1/models?{PATH_SECRET}'
        home, project = self.root / 'home', self.root / 'project'
        home.mkdir()
        project.mkdir()
        _, state, environment = fake_docker.install(self.root)
        docker = Path(environment['PATH']) / 'docker'
        hand_over = (f"    elif operation[:1] == ['preflight']:\n"
                     f"        import worker\n"
                     f"        mount = next(item for item in args if ',dst=/opt/pi-control,' in item)\n"
                     f"        control = Path(mount.split('src=', 1)[1].split(',', 1)[0])\n"
                     f"        try: worker.preflight(json.loads((control / 'endpoint.json').read_text()))\n"
                     f"        except Exception as exc:\n"
                     f"            print(f'PI_LAB_ERROR: {{exc}}', file=sys.stderr)\n"
                     f"            sys.exit(2)\n")
        script = docker.read_text()
        self.assertEqual(script.count("    elif operation[:1] == ['agent']:\n"), 1)
        docker.write_text(script.replace("    elif operation[:1] == ['agent']:\n", hand_over + "    elif operation[:1] == ['agent']:\n"))
        environment['FIXTURE_API_KEY'] = KEY
        (self.root / 'plan.json').write_text(json.dumps({
            'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Read', 'require_tools': ['read']}], 'checks': [{'name': 'oracle', 'argv': ['true']}]}))
        (self.root / 'endpoint.json').write_text(json.dumps({'base_url': first.url + '/v1', 'model': 'fixture-model', 'context_window': 8192,
                                                             'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'}))
        common = ('--endpoint', self.root / 'endpoint.json', '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease')
        for argv in (('run', '--project', project, '--plan', self.root / 'plan.json', *common), ('preflight', *common)):
            with self.subTest(command=argv[0]):
                first.requests.clear()
                done = fake_docker.run_command_line(argv, home=home, environment=environment, timeout=60)
                document = json.loads(done.stdout)
                reason = document['infrastructure']['reason'] if argv[0] == 'run' else document['reason']
                self.assertEqual((done.returncode, reason), (2, 'endpoint-redirected'), done.stderr)
                self.assertEqual([path for _, path, _ in first.requests], ['/v1/models'])
                self.assertEqual(target.requests, [])
                self.assertNotIn(PATH_SECRET, done.stdout + done.stderr)
                if argv[0] == 'run':
                    self.assertIn('BLOCKED [endpoint-redirected]', done.stderr)
                    self.assertIn('host 127.0.0.1', done.stderr)
                    self.assertEqual(document['verdict']['attribution'], 'endpoint')


class ServiceTests(TwoServers):
    def test_a_readiness_address_that_redirects_is_not_ready_and_the_message_says_why(self):
        self.redirect(302)
        start = json.dumps([sys.executable, '-c', 'import time; time.sleep(30)'])

        def run(url, timeout):
            return subprocess.run([sys.executable, str(ROOT / 'runtime' / 'with-service.py'), '--start-json', start, '--ready-url', url,
                                   '--ready-timeout', timeout, '--', sys.executable, '-c', 'print("tests ran")'],
                                  capture_output=True, text=True, timeout=60)
        done = run(self.first.url + '/', '1')
        self.assertEqual(done.returncode, 2)
        self.assertIn('did not become ready', done.stderr)
        self.assertIn('--ready-url', done.stderr)
        self.assertNamesTheHostOnly(done.stderr)
        self.assertEqual(self.target.requests, [])
        done = run(self.target.url + '/', '20')
        self.assertEqual((done.returncode, done.stdout.strip()), (0, 'tests ran'), done.stderr)


if __name__ == '__main__':
    unittest.main()
