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
                        raise lab.LabError(detail)
                    return {'exit_code': 0, 'cleanup_confirmed': True}
                stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
                self.assertEqual(lab.run_suite(args), 2)
                output = errors.getvalue()
                self.assert_redacted(output, result, ['BLOCKED [LabError] phase=setup: Lost <REDACTED> and <REDACTED> at <REDACTED>'])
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
                self.assertEqual(json.loads(result.read_text())['infrastructure']['reason'], 'RuntimeError')


class CommandFailureRedactionTests(unittest.TestCase):
    def run_preflight(self, root, failure, debug, source):
        endpoint = root / 'endpoint.json'
        endpoint.write_text(json.dumps({'base_url': ENDPOINT_URL.replace('/private/path', '/v1'),
                                        'model': 'fixture-model', 'context_window': 8192, 'max_tokens': 1024,
                                        'api_key_env': 'FIXTURE_INFERENCE_KEY'}))
        environment = {'PI_LAB_DEBUG': debug, 'PI_LAB_SECRETS_DIR': str(root / 'secrets')}
        if source == 'env':
            environment['FIXTURE_INFERENCE_KEY'] = INFERENCE_KEY
        else:
            lab.secret_store.write_secret('FIXTURE_INFERENCE_KEY', INFERENCE_KEY, root / 'secrets')
        errors = io.StringIO()
        with mock.patch.dict(os.environ, environment), mock.patch.object(lab, 'require_host', side_effect=failure), \
                contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            code = lab.cli(['preflight', '--endpoint', str(endpoint), '--results-dir', str(root / 'results'),
                            '--lock-file', str(root / 'lease')])
        return code, errors.getvalue()

    def test_resolved_inference_key_is_redacted_when_a_command_fails_outside_a_run(self):
        detail = f'Lost {INFERENCE_KEY} at {ENDPOINT_URL}'
        cases = (('blocked', 2, lab.LabError(detail, remedy=f'Replace {INFERENCE_KEY}'), 'BLOCKED [LabError]'),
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


class ReportedFailureRedactionTests(unittest.TestCase):
    """Commands that print their failure as a JSON report rather than through the failure printer."""
    BASE_URL = 'https://leak.invalid/v1'

    def run_command(self, root, argv, source, listing_error=None, docker_error=None):
        endpoint = {'base_url': self.BASE_URL, 'model': 'fixture-model', 'context_window': 8192,
                    'max_tokens': 1024, 'api_key_env': 'FIXTURE_INFERENCE_KEY'}
        path = root / 'endpoint.json'
        path.write_text(json.dumps(endpoint))
        environment = {'PI_LAB_SECRETS_DIR': str(root / 'secrets'), 'PI_LAB_DEBUG': '0'}
        if source == 'env':
            environment['FIXTURE_INFERENCE_KEY'] = INFERENCE_KEY
        else:
            lab.secret_store.write_secret('FIXTURE_INFERENCE_KEY', INFERENCE_KEY, root / 'secrets')
        out, err = io.StringIO(), io.StringIO()
        echo = f'echo {INFERENCE_KEY} from {self.BASE_URL}'
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, environment))
            stack.enter_context(mock.patch.object(lab.lab_env, 'load_saved', return_value=(endpoint, {})))
            stack.enter_context(mock.patch.object(lab.lab_env, 'read_session', return_value={
                'confirmed_fingerprint': lab.lab_env.fingerprint_of(endpoint)}))
            stack.enter_context(mock.patch.object(lab.lab_env, 'http_json', side_effect=ValueError(echo)))
            stack.enter_context(mock.patch('urllib.request.build_opener', side_effect=OSError(echo)))
            stack.enter_context(mock.patch.object(lab, 'docker_info', side_effect=lab.LabError(echo)))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = lab.cli([*argv.replace('ENDPOINT', str(path)).split()])
        return code, out.getvalue(), err.getvalue()

    def test_environment_reports_hide_the_resolved_key_and_endpoint_url(self):
        cases = (('check', 'env check --no-chat', 12, ('state', 'reason', 'detail')),
                 ('status', 'env status --session fixture', 12, None),
                 ('discover', f'env discover --base-url {self.BASE_URL} --api-key-env FIXTURE_INFERENCE_KEY', 12,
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
                # The Docker check runs before the key is resolved, so only its URL is known to hide.
                for name in ('docker', 'endpoint-host-reachability'):
                    self.assertEqual(checks[name]['status'], 'fail')
                    self.assertIn('<REDACTED>', checks[name]['detail'])
                    self.assertNotIn('leak.invalid', checks[name]['detail'])
                self.assertNotIn(INFERENCE_KEY, checks['endpoint-host-reachability']['detail'])
                self.assertNotIn(INFERENCE_KEY, err)


if __name__ == '__main__':
    unittest.main()
