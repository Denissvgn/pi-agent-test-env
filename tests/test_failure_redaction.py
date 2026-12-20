"""Redaction of resolved keys on every path that prints an exception message."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.test_results import fixture, lab, mocked_suite


REAL_DOCKER_INFO = lab.docker_info
INFERENCE_KEY = 'synthetic-key'  # returned by the mocked endpoint_secret
APPLICATION_KEY = 'synthetic-application-secret'
ENDPOINT_URL = 'https://leak.invalid/private/path'


class SuiteFailureRedactionTests(unittest.TestCase):
    def suite(self, root, stack, debug):
        args = fixture(root)
        args.secrets_dir = str(root / 'secrets')
        mocked_suite(stack)
        record = lab.outcomes.initial()
        evidence = root / 'attempt'
        evidence.mkdir()
        lab.save(evidence / 'identity.json', {key: record[key] for key in ('run_id', 'attempt_id')})
        attempt = lab.outcomes.Attempt.attach_unsealed(evidence, record)
        stack.enter_context(mock.patch.object(lab.outcomes, 'Attempt', return_value=attempt))
        stack.enter_context(mock.patch.object(lab, '_suite_admission', return_value=contextlib.nullcontext()))
        stack.enter_context(mock.patch.dict(os.environ, {'PI_LAB_DEBUG': debug}))
        lab.secret_store.write_secret('APP_FIXTURE', APPLICATION_KEY, args.secrets_dir)
        plan = json.loads(Path(args.plan).read_text())
        plan['agents'][0]['application_secrets'] = {'PI_APP_FIXTURE': 'APP_FIXTURE'}
        lab.save(Path(args.plan), plan)
        return args, plan, evidence / 'result.json', stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def assert_redacted(self, output, result, expected_lines):
        for line in expected_lines:
            self.assertIn(line, output.splitlines())
        for value in (INFERENCE_KEY, APPLICATION_KEY, 'leak.invalid'):
            self.assertNotIn(value, output)
            self.assertNotIn(value, result.read_text())

    def test_setup_failure_message_is_redacted_with_and_without_debug(self):
        # A plan cannot spell a key literally (admission refuses it), so the key reaches the
        # message through the failing stage itself.
        detail = f'Lost {INFERENCE_KEY} and {APPLICATION_KEY} at {ENDPOINT_URL}'
        for debug in ('0', '1'):
            with self.subTest(debug=debug), tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                args, plan, result, errors = self.suite(Path(directory), stack, debug)
                plan['setup'] = [{'name': 'install', 'argv': ['false']}]
                lab.save(Path(args.plan), plan)

                def stage(*args, **kwargs):
                    if args[4].startswith('setup'):
                        raise lab.LabError(detail, 'setup-failed')
                    return {'exit_code': 0, 'cleanup_confirmed': True}
                stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
                self.assertEqual(lab.run_suite(args), 2)
                output = errors.getvalue()
                self.assert_redacted(output, result, ['BLOCKED [setup-failed] phase=setup: Lost <REDACTED> and <REDACTED> at <REDACTED>'])
                self.assertEqual('Traceback (most recent call last):' in output, debug == '1')

    def test_internal_failure_message_is_redacted_with_and_without_debug(self):
        detail = f'Lost {INFERENCE_KEY} and {APPLICATION_KEY} at {ENDPOINT_URL}'
        for debug in ('0', '1'):
            with self.subTest(debug=debug), tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                args, plan, result, errors = self.suite(Path(directory), stack, debug)
                stack.enter_context(mock.patch.object(lab, 'require_host', side_effect=RuntimeError(detail)))
                self.assertEqual(lab.run_suite(args), 70)
                output = errors.getvalue()
                self.assert_redacted(output, result, ['INTERNAL [RuntimeError]: Lost <REDACTED> and <REDACTED> at <REDACTED>'])
                self.assertEqual('Traceback (most recent call last):' in output, debug == '1')
                infrastructure = json.loads(result.read_text())['infrastructure']
                self.assertEqual((infrastructure['reason'], infrastructure['error_class']), ('internal-error', 'RuntimeError'))


class CommandFailureRedactionTests(unittest.TestCase):
    def run_preflight(self, root, failure, debug, source):
        endpoint = root / 'endpoint.json'
        endpoint.write_text(json.dumps({'base_url': ENDPOINT_URL.replace('/private/path', '/v1'),
                                        'model': 'fixture-model', 'context_window': 8192, 'max_tokens': 1024,
                                        'api_key_env': 'FIXTURE_INFERENCE_API_KEY'}))
        environment = {'PI_LAB_DEBUG': debug, 'PI_LAB_SECRETS_DIR': str(root / 'secrets')}
        if source == 'env':
            environment['FIXTURE_INFERENCE_API_KEY'] = INFERENCE_KEY
        else:
            lab.secret_store.write_secret('FIXTURE_INFERENCE_API_KEY', INFERENCE_KEY, root / 'secrets')
        errors = io.StringIO()
        with mock.patch.dict(os.environ, environment), mock.patch.object(lab, 'require_host', side_effect=failure), \
                contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            code = lab.cli(['preflight', '--endpoint', str(endpoint), '--results-dir', str(root / 'results'),
                            '--lock-file', str(root / 'lease')])
        return code, errors.getvalue()

    def test_resolved_inference_key_is_redacted_when_a_command_fails_outside_a_run(self):
        detail = f'Lost {INFERENCE_KEY} at {ENDPOINT_URL}'
        cases = (('blocked', 2, lab.LabError(detail, 'docker-error', remedy=f'Replace {INFERENCE_KEY}'), 'BLOCKED [docker-error]'),
                 ('internal', 70, RuntimeError(detail), 'INTERNAL [RuntimeError]'))
        for debug, source in (('0', 'env'), ('1', 'env'), ('0', 'store'), ('1', 'store')):
            for name, expected, failure, label in cases:
                with self.subTest(debug=debug, source=source, failure=name), \
                        tempfile.TemporaryDirectory() as directory:
                    code, output = self.run_preflight(Path(directory), failure, debug, source)
                    self.assertEqual(code, expected)
                    self.assertIn(f'{label}: Lost <REDACTED> at <REDACTED>', output.splitlines())
                    self.assertNotIn(INFERENCE_KEY, output)
                    self.assertNotIn('leak.invalid', output)
                    self.assertEqual('Traceback (most recent call last):' in output, debug == '1')


class DockerFailureMessageTests(unittest.TestCase):
    PREFIX = 'Docker daemon is not usable: '

    def failure(self, text):
        failing = mock.Mock(returncode=1, stdout='', stderr=text)
        with mock.patch.object(lab.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(lab, 'command', return_value=failing), self.assertRaises(lab.LabError) as caught:
            lab.docker_info()
        return caught.exception

    def test_the_message_keeps_its_length_for_every_caller(self):
        error = self.failure('x' * 500)
        self.assertEqual(str(error), self.PREFIX + 'x' * 300)
        self.assertEqual(error.uncut, (self.PREFIX.rstrip(': ').rstrip(), 'x' * 500))

    def test_a_key_known_before_the_failure_is_hidden_before_the_cut(self):
        key = 'madeup-0123456789abcdef'
        with lab.secret_store.diagnostic_scope():
            lab.secret_store.remember_secrets([key])
            error = self.failure('x' * (300 - 6) + key)
        self.assertNotIn(key[:6], str(error))
        self.assertLessEqual(len(str(error)), len(self.PREFIX) + 300)


class ReportedFailureRedactionTests(unittest.TestCase):
    """Commands that print their failure as a JSON report rather than through the failure printer."""
    BASE_URL = 'https://leak.invalid/v1'

    def run_command(self, root, argv, source, listing_error=None, docker_error=None):
        endpoint = {'base_url': self.BASE_URL, 'model': 'fixture-model', 'context_window': 8192,
                    'max_tokens': 1024, 'api_key_env': 'FIXTURE_INFERENCE_API_KEY'}
        path = root / 'endpoint.json'
        path.write_text(json.dumps(endpoint))
        environment = {'PI_LAB_SECRETS_DIR': str(root / 'secrets'), 'PI_LAB_DEBUG': '0'}
        if source == 'env':
            environment['FIXTURE_INFERENCE_API_KEY'] = INFERENCE_KEY
        else:
            lab.secret_store.write_secret('FIXTURE_INFERENCE_API_KEY', INFERENCE_KEY, root / 'secrets')
        out, err = io.StringIO(), io.StringIO()
        echo = f'echo {INFERENCE_KEY} from {self.BASE_URL}'
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, environment))
            stack.enter_context(mock.patch.object(lab.lab_env, 'load_saved', return_value=(endpoint, {})))
            stack.enter_context(mock.patch.object(lab.lab_env, 'read_session', return_value={
                'confirmed_fingerprint': lab.lab_env.fingerprint_of(endpoint)}))
            stack.enter_context(mock.patch.object(lab.lab_env, 'http_json', side_effect=ValueError(echo)))
            stack.enter_context(mock.patch('no_redirects.build_opener', side_effect=OSError(echo)))
            stack.enter_context(mock.patch.object(lab, 'docker_info', side_effect=lab.LabError(echo)))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = lab.cli([*argv.replace('ENDPOINT', str(path)).split()])
        return code, out.getvalue(), err.getvalue()

    def test_environment_reports_hide_the_resolved_key_and_endpoint_url(self):
        cases = (('check', 'env check --no-chat', 12, ('state', 'reason', 'detail')),
                 ('status', 'env status --session fixture', 12, None),
                 ('discover', f'env discover --base-url {self.BASE_URL} --api-key-env FIXTURE_INFERENCE_API_KEY', 12,
                  ('state', 'reason', 'detail')))
        for source in ('env', 'store'):
            for name, argv, expected, keys in cases:
                with self.subTest(command=name, source=source), tempfile.TemporaryDirectory() as directory:
                    code, out, err = self.run_command(Path(directory), argv, source)
                    self.assertEqual(code, expected, err)
                    report = json.loads(out)
                    # The status report also lists the saved environment, whose URL is not an error message.
                    shown = report['detail'] if name == 'status' else out
                    for value in (INFERENCE_KEY, 'leak.invalid'):
                        self.assertNotIn(value, shown)
                        self.assertNotIn(value, err)
                    self.assertEqual(report['state'], 'broken')
                    self.assertIn('<REDACTED>', report['detail'])
                    if keys:
                        self.assertEqual(tuple(report), keys)

    def test_doctor_failure_details_hide_the_resolved_key_and_endpoint_url(self):
        for source in ('env', 'store'):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                code, out, err = self.run_command(Path(directory), 'doctor --endpoint ENDPOINT', source)
                self.assertEqual(code, 2, err)
                checks = {item['check']: item for item in json.loads(out)['checks']}
                # The Docker error is printed after the key was resolved, so it hides the key too.
                for name in ('docker', 'endpoint-host-reachability'):
                    self.assertEqual(checks[name]['status'], 'fail')
                    self.assertIn('<REDACTED>', checks[name]['detail'])
                    self.assertNotIn('leak.invalid', checks[name]['detail'])
                for stream in (out, err):
                    self.assertNotIn(INFERENCE_KEY, stream)

    def run_doctor(self, root, key, argv, patches, project_files=()):
        """doctor with a made-up key in the environment; returns its exit code, stdout and stderr."""
        endpoint = {'base_url': self.BASE_URL, 'model': 'fixture-model', 'context_window': 8192,
                    'max_tokens': 1024, 'api_key_env': 'FIXTURE_INFERENCE_API_KEY'}
        (root / 'endpoint.json').write_text(json.dumps(endpoint))
        project = root / 'project'
        project.mkdir()
        for name in project_files:
            (project / name).write_text('synthetic')
        environment = {'PI_LAB_SECRETS_DIR': str(root / 'secrets'), 'PI_LAB_DEBUG': '0', 'FIXTURE_INFERENCE_API_KEY': key}
        info = {'ServerVersion': '27.0.0', 'OSType': 'linux', 'Architecture': 'aarch64'}

        def docker(command, **named):
            if command[:3] == ['docker', 'context', 'inspect']:
                return mock.Mock(returncode=0, stdout=json.dumps([{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}]))
            return mock.Mock(returncode=0, stdout='arm64\n')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, environment))
            stack.enter_context(mock.patch.object(lab, 'docker_info', return_value=info))
            stack.enter_context(mock.patch.object(lab, 'command', side_effect=docker))
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = lab.cli(['doctor', '--endpoint', str(root / 'endpoint.json'), '--skip-network',
                            '--lock-file', str(root / 'lease'), '--secrets-dir', str(root / 'secrets'),
                            '--project', str(project), *argv])
        return code, out.getvalue(), err.getvalue(), {item['check']: item for item in json.loads(out.getvalue())['checks']}

    def test_the_whole_doctor_report_hides_a_key_in_every_failing_and_warning_row(self):
        key = 'madeup-0123456789abcdef'
        across_the_cut = 'x' * (1000 - 6) + key  # the first six characters of the key sit before the 1000 character cut
        failure = mock.patch.object(lab, 'require_host', side_effect=lab.LabError(across_the_cut + ' at ' + self.BASE_URL))
        tmp_row = {'check': 'tmp-writable', 'status': 'fail', 'detail': 'not writable', 'reason': 'tmp-not-writable',
                   'remedy': 'Use an image without a VOLUME on /tmp.',
                   'observed': {'error': f'mount said {key}', 'lines': ['mounted', f'denied for {key}']}}
        docker_at_the_cut = [
            mock.patch.object(lab, 'docker_info', new=REAL_DOCKER_INFO),
            mock.patch.object(lab.shutil, 'which', return_value='/usr/bin/docker'),
            mock.patch.object(lab, 'command', return_value=mock.Mock(returncode=1, stdout='', stderr='x' * (300 - 6) + key + ' tail'))]
        probe = mock.patch.object(lab, 'probe_image', return_value={'id': 'fixture', 'capabilities': {'pi': '0.87.1'}})
        admit = mock.patch.object(lab, 'admit_image', return_value={'id': 'fixture-release'})
        scenarios = (
            ('docker row', [], [], [mock.patch.object(lab, 'docker_info', side_effect=lab.LabError('daemon said ' + key))],
             {'docker': 'fail'}),
            ('docker row, key across the 300 character cut', [], [], docker_at_the_cut, {'docker': 'fail'}),
            ('image-probe and egress rows', ['--probe-image', '--egress-proof'], [], [failure],
             {'image-probe': 'fail', 'egress-containment': 'fail'}),
            ('warning row', [], [key + '.pem'], [], {'project-secrets': 'warn'}),
            ('nested text of a row', ['--probe-image'], [],
             [mock.patch.object(lab, 'require_host', return_value={}), probe, admit,
              mock.patch.object(lab, '_tmp_check', return_value=tmp_row)], {'tmp-writable': 'fail'}),
        )
        for name, argv, files, patches, expected in scenarios:
            with self.subTest(scenario=name), tempfile.TemporaryDirectory() as directory:
                code, out, err, checks = self.run_doctor(Path(directory), key, argv, patches, files)
                if name.startswith('docker row, key'):
                    docker_row = checks['docker']
                self.assertEqual(code, 0 if set(expected.values()) == {'warn'} else 2, err)
                for check, status in expected.items():
                    self.assertEqual(checks[check]['status'], status, check)
                    # A marker cut by the 1000 character limit still starts like the marker.
                    self.assertIn('<REDAC', json.dumps(checks[check]))
                for stream in (out, err):
                    self.assertNotIn(key, stream)
                    self.assertNotIn(key[:6], stream)
                    self.assertNotIn('leak.invalid/v1/models', stream)
        # The cut after the final pass keeps the Docker detail bounded.
        self.assertLessEqual(len(docker_row['detail']), len('Docker daemon is not usable: ') + 300)
        # The row keeps its fields; only the texts in it change.
        self.assertEqual(checks['tmp-writable']['remedy'], tmp_row['remedy'])
        self.assertEqual(checks['tmp-writable']['reason'], 'tmp-not-writable')

    def test_an_unreadable_saved_environment_and_a_secret_store_error_hide_a_resolved_key(self):
        echo = f'echo {INFERENCE_KEY} from {self.BASE_URL}'

        def unreadable(*args, **named):
            lab.secret_store.resolve_secret('FIXTURE_INFERENCE_API_KEY')  # an earlier step of the command resolved the key
            raise lab.lab_env.EnvError('Saved environment is unreadable: ' + echo, 'broken', 'environment-corrupt')

        def refused(*args, **named):
            raise lab.secret_store.SecretError(echo)
        cases = (('status', 'env status --session fixture', mock.patch.object(lab.lab_env, 'load_saved', side_effect=unreadable)),
                 ('check', 'env check --no-chat', mock.patch.object(lab.lab_env, 'health_check', side_effect=refused)))
        for name, argv, patch in cases:
            with self.subTest(command=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                endpoint = {'base_url': self.BASE_URL, 'model': 'fixture-model', 'context_window': 8192,
                            'max_tokens': 1024, 'api_key_env': 'FIXTURE_INFERENCE_API_KEY'}
                out, err = io.StringIO(), io.StringIO()
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.dict(os.environ, {'FIXTURE_INFERENCE_API_KEY': INFERENCE_KEY,
                                                                     'PI_LAB_SECRETS_DIR': str(root / 'secrets')}))
                    if name == 'check':
                        stack.enter_context(mock.patch.object(lab.lab_env, 'load_saved', return_value=(endpoint, {})))
                        lab.secret_store.remember_secrets([])
                    stack.enter_context(patch)
                    stack.enter_context(contextlib.redirect_stdout(out))
                    stack.enter_context(contextlib.redirect_stderr(err))
                    code = lab.cli(argv.split())
                self.assertEqual(code, 12, err.getvalue())
                report = json.loads(out.getvalue())
                self.assertEqual(report['state'], 'broken')
                self.assertEqual(report['detail'].count('<REDACTED>'), 2 if name == 'status' else 1, report['detail'])
                for stream in (out.getvalue(), err.getvalue()):
                    self.assertNotIn('leak.invalid', stream)


if __name__ == '__main__':
    unittest.main()
