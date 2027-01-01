"""`env save` refuses the mistakes that used to surface at the preflight, and needs fewer values.

The tests run the real command line with a fake `docker` first on PATH (tests/fake_docker.py) and a stub model
server on 127.0.0.1. tests/fixtures/saved-environment-4.11.0 was written by the code of the tag v4.11.0: each
directory holds the command, the two files of the saved environment and the confirmation of session `s1`.
"""
import argparse
import contextlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import container_route  # noqa: E402
import experiments  # noqa: E402
import fake_docker  # noqa: E402
import lab_env  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import release_contracts  # noqa: E402
import test_application_dispatch  # noqa: E402
import worker  # noqa: E402
from numeric_server import NumericHTTPServer

KEY = 'fixture-key-0123456789abcdef'
MODEL = 'org/model'
HINT = ('Inside Docker this address is the container. In --base-url write host.docker.internal in place of its host name, and '
        'keep this address as --host-base-url.')
MAPPING = ['--add-host', 'host.docker.internal:host-gateway']
SAVED_BY_4_11_0 = TESTS / 'fixtures' / 'saved-environment-4.11.0'
LIMITS = ('--context-window', '8192', '--max-tokens', '1024')


class StubServer:
    """Lists one model, answers a chat and records every request. `entry` is what it says about the model."""

    def __init__(self, entry=None, chat_status=200, api_path='/v1'):
        outer, self.requests, self.entry, self.chat_status = self, [], entry or {}, chat_status

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def answer(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.requests.append((self.path, None))
                if self.path == api_path + '/models':
                    self.answer(200, {'data': [{'id': MODEL, **outer.entry}]})
                else:
                    self.answer(200, {})  # /props, which says nothing about the context

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.requests.append((self.path, body))
                strict = 400 if 'tools' in body and not body['tools'] else outer.chat_status  # as strict servers do
                self.answer(strict, {'id': 'r', 'choices': [{'message': {'content': 'OK'}}]} if strict == 200 else {'error': 'no'})

        self.server = NumericHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_port
        self.url = f'http://127.0.0.1:{self.port}{api_path}'
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class CommandLine(unittest.TestCase):
    options = {}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home, self.project, self.config = self.root / 'home', self.root / 'project', self.root / 'config'
        self.home.mkdir()
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        _, self.state, self.environment = fake_docker.install(self.root, **self.options)
        self.environment.update(PI_API_KEY=KEY, PI_LAB_CONFIG_DIR=str(self.config), PI_LAB_STATE_DIR=str(self.root / 'state'),
                                PI_LAB_SECRETS_DIR=str(self.root / 'secrets'))
        (self.root / 'plan.json').write_text(json.dumps({
            'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
            'checks': [{'name': 'oracle', 'argv': ['true']}]}))

    def server(self, **options):
        server = StubServer(**options)
        self.addCleanup(server.close)
        return server

    def command(self, *argv, **environment):
        return fake_docker.run_command_line(argv, home=self.home, environment={**self.environment, **environment}, timeout=60)

    def save(self, *argv, limits=LIMITS, **environment):
        return self.command('env', 'save', '--model', MODEL, '--session', 's1', *limits, *argv, **environment)

    def stored(self, name='endpoint'):
        return json.loads((self.config / f'{name}.json').read_text())

    def assertSaved(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def assertRefused(self, done, reason, code=2):
        report = json.loads(done.stdout)
        self.assertEqual((done.returncode, report.get('reason')), (code, reason), done.stdout)
        self.assertEqual([path for path in self.config.rglob('*') if path.is_file()] if self.config.exists() else [], [])
        return report

    def runtime(self, command, *extra):
        inputs = ('--project', self.project, '--plan', self.root / 'plan.json') if command == 'run' else ()
        return self.command(command, *inputs, '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease', *extra)

    def launches(self):
        """The (operation, arguments) of every container since the last call."""
        path = self.state / 'launches.jsonl'
        found = [(item['operation'][0], item['argv']) for item in fake_docker.read_lines(path)]
        path.unlink(missing_ok=True)
        return found


def mapped(argv):
    return [argv[index:index + 2] for index, item in enumerate(argv) if item == '--add-host'] == [MAPPING]


class RouteTests(CommandLine):
    SPELLINGS = ('localhost', 'LocalHost', 'localhost.', 'ip6-localhost', 'ip6-loopback', '127.0.0.1', '127.0.0.0', '127.255.255.254',
                 '0.0.0.0', '127.1', '0177.0.0.1', '0x7f000001', '2130706433', '0', '[::1]', '[0:0:0:0:0:0:0:1]', '[::]',
                 '[::ffff:127.0.0.1]', '[::ffff:7f00:1]', '[::ffff:0.0.0.0]')
    OTHERS = ('host.docker.internal', 'model-server', 'localhost.example.com', 'model.localhost', 'notlocalhost', '126.255.255.255',
              '128.0.0.1', '10.0.0.1', '192.0.2.10', '[::2]', '[2001:db8::1]', '[::ffff:10.0.0.1]', '127.0.0.1.example.com', '127.0.0.256',
              '\uff11\uff12\uff17.0.0.1', '127\u30020\u30020\u30021')

    def test_every_spelling_of_loopback_is_recognized(self):
        for host in self.SPELLINGS + self.OTHERS:
            with self.subTest(host=host):
                self.assertIs(container_route.loops_back(f'http://{host}:8000/v1'), host in self.SPELLINGS)
        with self.assertRaises(ValueError):
            container_route.loops_back('ftp://localhost/')

    def test_a_loopback_container_route_is_refused_with_the_hint_before_anything_is_asked_or_stored(self):
        server = self.server()
        for argv, environment in ((('--base-url', server.url), {}),
                                  (('--base-url', server.url, '--host-base-url', server.url, '--no-verify'), {}),
                                  (('--base-url', f'http://[::ffff:127.0.0.1]:{server.port}/v1'), {}),
                                  (('--base-url', f'http://${{PI_SERVER_HOST}}:{server.port}/v1'), {'PI_SERVER_HOST': 'localhost'})):
            with self.subTest(argv=argv):
                report = self.assertRefused(self.save(*argv, **environment), 'base-url-loopback')
                self.assertEqual(report['next'], HINT)
        self.assertEqual(server.requests, [])

    def test_the_host_route_of_a_server_on_this_host_is_derived(self):
        server = self.server()
        done = self.save('--base-url', f'http://host.docker.internal:{server.port}/v1')
        report = self.assertSaved(done)
        for view in (report['environment'], self.stored()):
            self.assertEqual((view['base_url'], view['host_base_url']), (f'http://host.docker.internal:{server.port}/v1', server.url))
        self.assertIn(f'--host-base-url is not given: {server.url}', done.stderr)
        self.assertIn('/v1/chat/completions', [path for path, _ in server.requests])

    def test_a_host_route_that_is_given_is_kept_and_may_be_loopback(self):
        server = self.server()
        for container in ('http://host.docker.internal:1/v1', 'http://model-server:8080/v1', 'http://192.0.2.10:8000/v1'):
            with self.subTest(container=container):
                done = self.save('--base-url', container, '--host-base-url', server.url)
                self.assertNotIn('defaults', self.assertSaved(done))
                self.assertEqual((self.stored()['base_url'], self.stored()['host_base_url']), (container, server.url))
        self.assertSaved(self.save('--base-url', 'http://192.0.2.10:8000/v1', '--no-verify'))
        self.assertEqual(self.stored()['host_base_url'], 'http://192.0.2.10:8000/v1')

    def test_an_unreachable_endpoint_names_the_docker_route(self):
        remedy = reasons.remedy('endpoint-unreachable')
        for part in ('Inside Docker', '127.0.0.1', 'host.docker.internal', '--host-gateway'):
            self.assertIn(part, remedy)


class DoctorEndpointRoutes(CommandLine):
    child_url = 'http://host.docker.internal:18437/models/fixture/v1'

    def endpoint_file(self, **routes):
        path = self.root / 'endpoint.json'
        path.write_text(json.dumps({'base_url': self.child_url, 'model': MODEL, 'context_window': 8192,
                                    'max_tokens': 1024, 'api_key_env': 'PI_API_KEY', **routes}))
        return path

    def doctor(self, *args, prelude='', **env):
        # Pin the routing decision so the same fixtures exercise the macOS branch on Linux CI.
        macos = "import pi_lab, sys, types\npi_lab.sys = types.SimpleNamespace(**(vars(sys) | {'platform': 'darwin'}))\n"
        done = fake_docker.run_command_line(('doctor', '--lock-file', self.root / 'lease', *args),
                                           home=self.home, environment={**self.environment, **env}, prelude=macos + prelude)
        return done, {row['check']: row for row in json.loads(done.stdout)['checks']}

    def test_only_the_implicit_macos_docker_host_route_is_rewritten(self):
        other = self.child_url.replace('host.docker.internal', 'model.example')
        override = 'http://127.0.0.1:18438/override/v1'
        for system, routes, expected in (
            ('darwin', {}, self.child_url.replace('host.docker.internal', '127.0.0.1')),
            ('darwin', {'base_url': 'https://gateway.docker.internal:18437/models/fixture/v1'},
             'https://127.0.0.1:18437/models/fixture/v1'),
            ('darwin', {'host_base_url': override}, override),
            ('darwin', {'host_base_url': self.child_url}, self.child_url),
            ('darwin', {'base_url': other}, other),
            ('linux', {}, self.child_url),
        ):
            with self.subTest(system=system, routes=routes):
                path = self.endpoint_file(**routes)
                endpoint = lab.load_endpoint(path, for_host_probe=True)
                opened = mock.Mock()
                opened.open.return_value = io.BytesIO(json.dumps({'data': [{'id': MODEL}]}).encode())
                with mock.patch.object(sys, 'platform', system), mock.patch.object(lab.no_redirects, 'opener', return_value=opened):
                    self.assertEqual(lab.host_endpoint_check(endpoint, KEY)[0], 'ok')
                opened.open.assert_called_once()
                self.assertEqual(opened.open.call_args.args[0].full_url, expected + '/models')

    def test_explicit_run_keeps_the_child_url_with_either_gateway_setting(self):
        endpoint = self.endpoint_file()
        for flags, gateway in (((), False), (('--host-gateway',), True)):
            with self.subTest(flags=flags):
                run = self.runtime('run', '--endpoint', endpoint, *flags)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                result = json.loads(run.stdout)
                self.assertEqual(result['endpoint']['routes']['base_url']['url'], self.child_url)
                self.assertEqual({mapped(argv) for _, argv in self.launches()}, {gateway})

    def test_doctor_and_run_use_the_host_and_child_addresses_respectively(self):
        server = self.server(api_path='/models/fixture/v1')
        child = server.url.replace('127.0.0.1', 'host.docker.internal')
        endpoint = self.endpoint_file(base_url=child)
        before = endpoint.read_bytes()
        self.assertSaved(self.save('--base-url', child, '--host-gateway'))
        saved = self.config / 'endpoint.json'
        saved_before = saved.read_bytes()
        self.assertEqual(self.stored()['host_base_url'], server.url)
        for inputs, gateway in ((('--endpoint', endpoint), False), (('--session', 's1'), True)):
            with self.subTest(inputs=inputs):
                server.requests.clear()
                done, checks = self.doctor(*inputs)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(checks['endpoint-host-reachability']['status'], 'ok')
                self.assertIn(f'host {server.url}; child {child}', checks['endpoint-file']['detail'])
                self.assertEqual(server.requests, [('/models/fixture/v1/models', None)])
                run = self.runtime('run', *inputs)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                result = json.loads(run.stdout)
                self.assertEqual(result['endpoint']['routes']['base_url']['url'], child)
                self.assertEqual({mapped(argv) for _, argv in self.launches()}, {gateway})
        self.assertEqual(endpoint.read_bytes(), before)
        self.assertEqual(saved.read_bytes(), saved_before)

    def test_failed_skipped_and_missing_key_probes_stay_distinct(self):
        endpoint = self.endpoint_file()
        fail = """from urllib.error import URLError
def unavailable(request, **options):
    assert request.full_url == 'http://127.0.0.1:18437/models/fixture/v1/models'
    raise URLError(request.full_url + ' ' + request.get_header('Authorization'))
def unexpected_request(*args, **kwargs):
    raise AssertionError('The host probe should have been skipped')
from types import SimpleNamespace
pi_lab.no_redirects.opener = lambda *args: SimpleNamespace(open=unavailable)
"""
        done, checks = self.doctor('--endpoint', endpoint, prelude=fail)
        row = checks['endpoint-host-reachability']
        self.assertEqual((done.returncode, row['status'], row['reason']), (2, 'fail', 'endpoint-unreachable'))
        self.assertIn('<REDACTED>', row['detail'])
        self.assertNotIn('http://', row['detail'])
        self.assertNotIn(KEY, done.stdout + done.stderr)
        skip = fail + 'pi_lab.no_redirects.opener = unexpected_request\n'
        done, checks = self.doctor('--endpoint', endpoint, '--skip-network', prelude=skip)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(checks['endpoint-key']['status'], 'ok')
        self.assertNotIn('endpoint-host-reachability', checks)
        done, checks = self.doctor('--endpoint', endpoint, prelude=skip, PI_API_KEY='')
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(checks['endpoint-key']['reason'], 'missing-secret')
        self.assertEqual(checks['endpoint-host-reachability']['status'], 'skip')


class EarlierEnvironmentTests(CommandLine):
    def restore(self, name):
        source = SAVED_BY_4_11_0 / name
        self.config.mkdir(exist_ok=True)
        for part in ('endpoint', 'environment'):
            shutil.copyfile(source / f'{part}.json', self.config / f'{part}.json')
        (self.root / 'state' / 'sessions').mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / 'session.json', self.root / 'state' / 'sessions' / 's1.json')
        return json.loads((source / 'command.json').read_text()), self.stored('environment')['fingerprint']

    def test_an_environment_saved_by_4_11_0_keeps_its_fingerprint_and_its_confirmation(self):
        for name in ('one-route', 'two-routes', 'refused-today'):
            with self.subTest(name=name):
                _, fingerprint = self.restore(name)
                done = self.command('env', 'status', '--session', 's1', '--no-check')
                report = json.loads(done.stdout)
                self.assertEqual((done.returncode, report['state'], report['fingerprint']), (0, 'ready', fingerprint))
                self.assertIs(report['host_gateway'], False)

    def test_the_command_of_4_11_0_saves_the_same_endpoint_with_or_without_the_host_mapping(self):
        for name in ('one-route', 'two-routes'):
            argv, fingerprint = self.restore(name)
            before = self.stored()
            for extra in ((), ('--host-gateway',)):
                with self.subTest(name=name, extra=extra):
                    self.assertEqual(self.assertSaved(self.command(*argv, *extra))['fingerprint'], fingerprint)
                    self.assertEqual(self.stored(), before)
                    self.assertEqual(self.stored('environment').get('host_gateway'), True if extra else None)

    def test_a_reasoning_budget_is_refused_when_saved_and_one_saved_earlier_is_refused_by_the_run(self):
        server = self.server()
        for value in ('2048', '0'):
            report = self.assertRefused(self.save('--base-url', 'http://model-server:8080/v1', '--host-base-url', server.url,
                                                  '--reasoning-budget', value), 'unsupported-pi-settings')
            self.assertIn('No reviewed Pi release accepts', report['detail'])
        self.assertEqual(server.requests, [])
        self.restore('refused-today')
        endpoint = {**self.stored(), 'host_base_url': server.url}
        (self.config / 'endpoint.json').write_text(json.dumps(endpoint))
        self.assertEqual(self.command('env', 'confirm', '--session', 's1').returncode, 0)
        self.assertEqual(self.command('env', 'status', '--session', 's1').returncode, 0)
        done = self.runtime('run', '--session', 's1')
        self.assertEqual(done.returncode, 2)
        self.assertIn('BLOCKED [unsupported-pi-settings]', done.stderr)
        self.assertEqual([operation for operation, _ in self.launches()], ['probe'])


class HostMappingTests(CommandLine):
    def setUp(self):
        super().setUp()
        self.model_server = self.server()
        self.url = f'http://host.docker.internal:{self.model_server.port}/v1'

    def test_the_saved_mapping_reaches_every_container_without_the_flag(self):
        for saved, extra, expected in ((('--host-gateway',), (), True), ((), (), False), ((), ('--host-gateway',), True)):
            self.assertEqual(self.assertSaved(self.save('--base-url', self.url, *saved))['host_gateway'], bool(saved))
            for command, agents in (('preflight', 0), ('smoke', 1), ('run', 1)):
                with self.subTest(saved=saved, extra=extra, command=command):
                    self.runtime(command, '--session', 's1', *extra)
                    launches = self.launches()
                    operations = [operation for operation, _ in launches]
                    self.assertIn('preflight', operations)
                    self.assertEqual(operations.count('agent'), agents)
                    self.assertEqual({mapped(argv) for _, argv in launches}, {expected}, operations)

    def test_the_dry_run_shows_the_saved_mapping_of_the_launches(self):
        for saved in (('--host-gateway',), ()):
            with self.subTest(saved=saved):
                self.assertSaved(self.save('--base-url', self.url, *saved))
                asked = len(self.model_server.requests)
                dry = self.runtime('run', '--session', 's1', '--dry-run')
                self.assertEqual((dry.returncode, self.launches(), len(self.model_server.requests)), (0, [], asked), dry.stderr)
                document = json.loads(dry.stdout)
                self.assertEqual(document['endpoint']['host_gateway'], bool(saved))
                self.assertEqual(self.runtime('run', '--session', 's1').returncode, 0)
                self.assertEqual([(stage['operation'][0], mapped(stage['docker_arguments'])) for stage in document['stages']],
                                 [(operation, mapped(argv)) for operation, argv in self.launches()])
                self.assertEqual({mapped(stage['docker_arguments']) for stage in document['stages']}, {bool(saved)})

    def test_the_mapping_belongs_to_the_saved_environment_only(self):
        self.assertSaved(self.save('--base-url', self.url, '--host-gateway'))
        (self.root / 'endpoint.json').write_text(json.dumps(self.stored()))
        for extra in ((), ('--dry-run',)):
            done = self.runtime('run', '--endpoint', self.root / 'endpoint.json', *extra)
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual({mapped(argv) for _, argv in self.launches()}, {False})
        self.assertNotIn('host.docker.internal:host-gateway', done.stdout)

    def test_docker_is_not_given_a_mapping_beside_the_network_of_another_container(self):
        self.assertSaved(self.save('--base-url', self.url, '--host-gateway'))
        self.runtime('preflight', '--session', 's1', '--network', 'container:model', '--allow-host-network')
        launches = self.launches()
        self.assertIn('preflight', [operation for operation, _ in launches])
        self.assertEqual({mapped(argv) for _, argv in launches}, {False})

    def test_changing_only_the_mapping_keeps_the_confirmation_and_is_shown(self):
        self.assertSaved(self.save('--base-url', self.url))
        self.assertEqual(self.command('env', 'confirm', '--session', 'other').returncode, 0)
        self.assertSaved(self.save('--base-url', self.url, '--host-gateway'))
        for session in ('s1', 'other'):
            report = json.loads(self.command('env', 'status', '--session', session).stdout)
            self.assertEqual((report['state'], report['host_gateway']), ('ready', True))

    def test_only_true_in_the_file_turns_the_mapping_on_and_a_damaged_file_is_left_to_the_gate(self):
        with mock.patch.dict(os.environ, {'PI_LAB_CONFIG_DIR': str(self.config)}):
            for written, expected in (('{"host_gateway": true}', True), ('{"host_gateway": "yes"}', False), ('{"host_gateway": 1}', False),
                                      ('{}', False), ('[]', False), ('{', False)):
                with self.subTest(written=written):
                    self.config.mkdir(exist_ok=True)
                    (self.config / 'endpoint.json').write_text('{}')
                    (self.config / 'environment.json').write_text(written)
                    args = argparse.Namespace(network='bridge', host_gateway=False)
                    lab_env.use_saved_host_gateway(args)
                    self.assertIs(args.host_gateway, expected)

    def test_the_trials_of_an_experiment_on_the_saved_environment_use_the_mapping(self):
        self.assertSaved(self.save('--base-url', self.url, '--host-gateway'))
        metadata = {'schema': 1, 'execution': {'image': 'sha256:' + 'a' * 64, 'platform': 'linux/arm64', 'network': 'bridge'}}
        cell = {'source': 's', 'plan': 'p', 'endpoint': 'e', 'agent_profile': 'a'}
        with mock.patch.dict(os.environ, {'PI_LAB_CONFIG_DIR': str(self.config), 'HOME': str(self.home)}):
            for origin in ('saved_environment', 'explicit'):
                args = experiments.trial_args(self.root, metadata, {**cell, 'endpoint_origin': origin}, lab, 's1')
                self.assertIs(args.host_gateway, origin == 'saved_environment')


    def test_a_compiled_application_run_uses_the_mapping_of_the_environment_it_was_compiled_for(self):
        for meta in ({'host_gateway': True}, {}):
            with self.subTest(meta=meta):
                fixture = test_application_dispatch.DispatchTests(methodName='runTest')
                fixture.setUp()
                try:
                    args, attempt = fixture.attempt()
                    lab_env.load_saved.side_effect = lambda: (lab.normalize_endpoint(fixture.fixture.endpoint), meta)
                    test_application_dispatch.dispatch.prepare(args, attempt, lab)
                    self.assertIs(args.host_gateway, bool(meta))
                finally:
                    fixture.doCleanups()


class DefaultLimitTests(CommandLine):
    CONTAINER = ('--base-url', 'http://model-server:8080/v1')

    def test_defaults_follow_the_reported_or_declared_context(self):
        cases = (
            (65536, (), 65536, 10240, 'default for a context window of at least 32768 tokens'),
            (8192, (), 8192, 1024, 'one eighth of the context window'),
            (65536, ('--max-tokens', '512'), 65536, 512, None),
            (65536, ('--context-window', '16384'), 16384, 2048, 'one eighth of the context window'),
        )
        for reported, limits, context, cap, cap_source in cases:
            with self.subTest(reported=reported, limits=limits):
                server = self.server(entry={'max_model_len': reported})
                done = self.save(*self.CONTAINER, '--host-base-url', server.url, limits=limits)
                report = self.assertSaved(done)
                self.assertEqual((self.stored()['context_window'], self.stored()['max_tokens']), (context, cap))
                for option, field, value, source in (('--context-window', 'context_window', context, 'max_model_len'),
                                                     ('--max-tokens', 'max_tokens', cap, cap_source)):
                    chosen = option not in limits
                    self.assertEqual(field in report['defaults'], chosen)
                    self.assertEqual(f'{option} is not given: {value} (' in done.stderr, chosen)
                    if chosen:
                        self.assertEqual(report['defaults'][field]['value'], value)
                        self.assertIn(source, report['defaults'][field]['source'])
                        self.assertIn(source, done.stderr)

    def test_an_unknown_context_is_refused_with_recovery_advice(self):
        silent = self.server(entry={'meta': {'n_ctx_train': 131072}})  # what a model was trained for is not what is loaded
        telling = self.server(entry={'max_model_len': 65536})
        for server, extra, key in ((silent, (), KEY), (silent, ('--max-tokens', '512'), KEY), (silent, ('--no-auth',), ''),
                                   (telling, ('--no-verify',), KEY)):
            with self.subTest(extra=extra):
                done = self.save(*self.CONTAINER, '--host-base-url', server.url, *extra, limits=(), PI_API_KEY=key)
                report = self.assertRefused(done, 'context-unknown')
                why = 'it is not asked with --no-verify' if '--no-verify' in extra else 'the server does not report it'
                self.assertIn(why, report['detail'])
                self.assertIn('--context-window', report['next'])
                self.assertIn('Use --max-tokens to set the reply cap explicitly.', report['next'])
                self.assertFalse((self.root / 'secrets').exists())
        self.assertEqual(telling.requests, [])  # --no-verify sends no request

    def test_the_chosen_limits_are_printed_before_anything_is_saved(self):
        server = self.server(entry={'context_length': 32768}, chat_status=500)
        done = self.save(*self.CONTAINER, '--host-base-url', server.url, limits=())
        self.assertRefused(done, 'chat-failed', 12)
        self.assertIn('--context-window is not given: 32768 (reported by the server as context_length)', done.stderr)
        self.assertIn('--max-tokens is not given: 10240 (default for a context window of at least 32768 tokens)', done.stderr)

    def test_a_json_caller_finds_the_chosen_limits_in_the_document_only(self):
        server = self.server(entry={'max_model_len': 8192})
        done = self.save(*self.CONTAINER, '--host-base-url', server.url, '--format', 'json', limits=())
        self.assertEqual(self.assertSaved(done)['defaults']['max_tokens']['value'], 1024)
        self.assertEqual(done.stderr, '')

    def test_a_mistake_elsewhere_is_refused_before_the_server_is_asked(self):
        server = self.server(entry={'max_model_len': 8192})
        for extra in (('--sampling', '{"speed": 1}'), ('--api-key-env', 'OTHER_KEY')):
            self.assertRefused(self.save(*self.CONTAINER, '--host-base-url', server.url, *extra, limits=()), 'invalid-endpoint')
        self.assertEqual(server.requests, [])
        self.assertRefused(self.save(*self.CONTAINER, '--host-base-url', server.url, '--max-tokens', '9000', limits=()), 'invalid-endpoint')

    def test_a_model_that_is_not_listed_is_not_given_the_context_of_another(self):
        server = self.server(entry={'id': 'other', 'max_model_len': 8192})
        self.assertRefused(self.save(*self.CONTAINER, '--host-base-url', server.url, limits=()), 'model-not-found', 12)


class TransientRetryTests(CommandLine):
    options = {'release': release_contracts.RELEASES[-1]}

    def setUp(self):
        super().setUp()
        self.url = self.server().url
        self.routes = ('--base-url', 'http://model-server:8080/v1', '--host-base-url', self.url)

    def test_the_newest_reviewed_release_runs_with_the_saved_retries(self):
        report = self.assertSaved(self.save(*self.routes, '--transient-retries', '2'))
        self.assertEqual((report['environment']['transient_retries'], self.stored()['transient_retries']), (2, 2))
        done = self.runtime('run', '--session', 's1')
        result = json.loads(done.stdout)
        self.assertEqual((done.returncode, result['status']), (0, 'PASS'), done.stderr)
        self.assertEqual(result['release_contract']['release'], release_contracts.RELEASES[-1])
        self.assertEqual(result['reasoning']['transient_retries']['pi_configuration']['maxRetries'], 2)

    def test_a_release_without_reviewed_retries_refuses_them_clearly(self):
        self.assertSaved(self.save(*self.routes, '--transient-retries', '2'))
        self.environment['FAKE_DOCKER_RELEASE'] = '0.87.1'
        done = self.runtime('run', '--session', 's1')
        self.assertEqual(done.returncode, 2)
        self.assertIn('BLOCKED [unsupported-pi-settings]', done.stderr)
        # The reviewed releases that carry transient retries, read from the registry: a new release changes the text, not this test.
        reviewed = ', '.join(r for r in release_contracts.RELEASES if release_contracts.entry(r)['transient_retries'])
        self.assertIn(f'transient_retries is reviewed for Pi {reviewed} only', done.stderr)
        self.assertEqual([operation for operation, _ in self.launches()], ['probe'])

    def test_the_field_is_written_only_when_it_is_asked_for_and_only_from_0_to_3(self):
        for extra, expected in (((), None), (('--transient-retries', '0'), 0), (('--transient-retries', '3'), 3)):
            self.assertSaved(self.save(*self.routes, *extra))
            self.assertEqual(self.stored().get('transient_retries'), expected)
        for value in ('4', '-1', 'two'):
            done = self.save(*self.routes, '--transient-retries', value)
            self.assertEqual((done.returncode, done.stdout), (2, ''))
            self.assertIn('--transient-retries', done.stderr)


class PreflightRequestTests(unittest.TestCase):
    def test_the_chat_request_has_no_tools_field(self):
        server = StubServer()
        self.addCleanup(server.close)
        endpoint = {'base_url': server.url, 'model': MODEL, 'context_window': 8192, 'max_tokens': 1024}
        with mock.patch.dict(os.environ, {'PI_LAB_API_KEY': KEY}), contextlib.redirect_stdout(io.StringIO()) as output:
            worker.preflight(endpoint, chat=True)
        self.assertTrue(json.loads(output.getvalue())['http_chat_ok'])
        body, = [body for path, body in server.requests if path == '/v1/chat/completions']
        self.assertEqual(set(body), {'model', 'messages', 'max_tokens', 'stream'})


if __name__ == '__main__':
    unittest.main()
