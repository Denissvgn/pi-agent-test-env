"""Failures that a caller or the host causes get the code of their cause, never internal-error.

Each case runs the real command with Docker and the endpoint replaced, and reads the code and the
attribution from the sealed record, or from the printed line of a command."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.test_verdict import arguments, sealed, suite

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import application_dispatch  # noqa: E402
import browser_security  # noqa: E402
import builder  # noqa: E402
import experiments  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import scoring  # noqa: E402
import stage_control as controls  # noqa: E402
import tool_budgets  # noqa: E402
import application_execution  # noqa: E402

REAL_PROBE_IMAGE = lab.probe_image
SENTINEL = 'sentinel-raw-text-0451'
SCORER = {'schema': 1, 'id': 'fixture', 'version': '1', 'assets': [{'source': 'missing-scorer.py', 'target': 'score.py'}],
          'score_domain': {'min': 0, 'max': 1, 'direction': 'higher', 'pass_threshold': 1},
          'required_assertions': ['a'], 'zero_test_policy': 'fail', 'all_skipped_policy': 'fail'}


def inspect_answer(stderr='', returncode=1):
    return mock.Mock(stdout='', stderr=stderr, returncode=returncode)


class RunCases(unittest.TestCase):
    """The code and the attribution that result.json holds for one failure."""

    def blocked(self, expected_code, attribution, setup=None, extra=(), expected_status=2, **plan):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            a = arguments(top, *extra, **plan)
            suite(stack)
            if setup:
                setup(stack, a, top)
            self.assertEqual(lab.run_suite(a), expected_status)
            root, result = sealed(top)
            infrastructure = result['infrastructure']
            self.assertEqual(infrastructure['reason'], expected_code)
            self.assertEqual(result['verdict']['attribution'], attribution)
            self.assertEqual(reasons.attribution(expected_code), attribution)
            self.assertNotIn(SENTINEL, json.dumps(result))
            return result

    def test_a_missing_or_undecodable_prompt_file_is_the_plans_fault(self):
        for name, write in (('missing', None), ('binary', b'\xff\xfe')):
            with self.subTest(prompt_file=name):
                def prepare(stack, a, top):
                    if write is not None:
                        (top / 'prompt.md').write_bytes(write)
                self.blocked('invalid-plan', 'configuration', prepare,
                             agents=[{'name': 'dev', 'prompt_file': 'prompt.md', 'require_tools': []}])

    def test_a_missing_scorer_asset_is_the_plans_fault(self):
        self.blocked('invalid-plan', 'configuration',
                     checks=[{'name': 'oracle', 'argv': ['true'], 'scorer': SCORER}])

    def test_a_missing_or_malformed_agent_profile_is_the_callers_input(self):
        def malformed(top):
            (top / 'profile.json').write_text('{not json')
        for name, prepare in (('missing', None), ('malformed', malformed)):
            with self.subTest(profile=name):
                self.profile_case(prepare)

    def profile_case(self, prepare):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            a = arguments(top, '--agent-profile', str(top / 'profile.json'))
            suite(stack)
            if prepare:
                prepare(top)
            self.assertEqual(lab.run_suite(a), 2)
            root, result = sealed(top)
            self.assertEqual((result['infrastructure']['reason'], result['verdict']['attribution']),
                             ('invalid-agent-profile', 'configuration'))

    def test_a_browser_policy_that_the_profile_cannot_use_is_a_policy_error(self):
        def native(stack, args, top):  # the daemon could offer the policy, so the profile is the cause
            args.native_platform = 'linux/arm64'
        self.blocked('browser-policy-invalid', 'configuration', native, extra=['--browser-sandbox-policy', 'chromium-userns'])

    def test_a_missing_image_is_image_missing_and_a_docker_fault_is_classified(self):
        for stderr, code, attribution in (
                ('Error response from daemon: No such image: pi-agent-tests:core', 'image-missing', 'configuration'),
                ('Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?',
                 'docker-daemon-unavailable', 'infrastructure'),
                ('permission denied while trying to connect to the Docker daemon socket', 'docker-permission-denied', 'infrastructure'),
                ('something unexpected', 'docker-error', 'infrastructure')):
            with self.subTest(stderr=stderr[:30]):
                def inspect(stack, a, top):
                    stack.enter_context(mock.patch.object(lab, 'probe_image', REAL_PROBE_IMAGE))
                    stack.enter_context(mock.patch.object(lab, 'command', return_value=inspect_answer(stderr)))
                result = self.blocked(code, attribution, inspect)
                self.assertEqual(result['infrastructure']['phase'], 'image')

    def test_a_missing_image_names_the_image_in_its_remedy(self):
        with mock.patch.object(lab, 'command', return_value=inspect_answer('Error: No such image: x')):
            with self.assertRaises(lab.LabError) as caught:
                lab.image_info('my-image:tag', 'linux/arm64')
        self.assertEqual(caught.exception.reason, 'image-missing')
        self.assertIn('my-image:tag', caught.exception.remedy)
        self.assertNotIn('{image}', caught.exception.remedy)

    def test_the_doctor_and_browser_check_say_image_missing_for_a_missing_image(self):
        missing = inspect_answer('Error response from daemon: No such image: fixture')
        info = {'ServerVersion': '27.0.0', 'OSType': 'linux', 'Architecture': 'aarch64'}

        def docker(argv, **named):
            if argv[:3] == ['docker', 'context', 'inspect']:
                return mock.Mock(returncode=0, stdout=json.dumps([{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}]))
            if argv[:3] == ['docker', 'image', 'inspect']:
                return missing
            return mock.Mock(returncode=0, stdout='arm64\n')
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            (root / 'endpoint.json').write_text(json.dumps({'base_url': 'http://example.invalid/v1', 'model': 'fixture-model',
                                                           'context_window': 8192, 'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'}))
            (root / 'project').mkdir()
            stack.enter_context(mock.patch.dict(os.environ, {'PI_LAB_SECRETS_DIR': str(root / 'secrets'), 'FIXTURE_API_KEY': 'k' * 20}))
            stack.enter_context(mock.patch.object(lab, 'docker_info', return_value=info))
            stack.enter_context(mock.patch.object(lab, 'command', side_effect=docker))
            stack.enter_context(mock.patch.object(lab, 'require_host', return_value={}))
            out = io.StringIO()
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            lab.cli(['doctor', '--endpoint', str(root / 'endpoint.json'), '--skip-network', '--lock-file', str(root / 'lease'),
                     '--secrets-dir', str(root / 'secrets'), '--project', str(root / 'project'), '--probe-image'])
            rows = {row['check']: row for row in json.loads(out.getvalue())['checks']}
        self.assertEqual((rows['image']['status'], rows['image']['reason']), ('fail', 'image-missing'))
        self.assertEqual((rows['image-probe']['status'], rows['image-probe']['reason']), ('fail', 'image-missing'))
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            args = lab.parser().parse_args(['browser-check', '--platform', 'linux/arm64', '--results-dir', td + '/r',
                                            '--lock-file', td + '/lease', '--image', 'fixture'])
            args.native_platform = 'linux/arm64'
            stack.enter_context(mock.patch.object(lab, 'require_host', return_value={'daemon_architecture': 'arm64'}))
            stack.enter_context(mock.patch.object(lab, 'command', return_value=missing))
            out = io.StringIO()
            stack.enter_context(contextlib.redirect_stdout(out))
            self.assertEqual(lab.browser_check(args), 2)
            self.assertEqual(json.loads(out.getvalue())['reason'], 'image-missing')


class ClassCauses(unittest.TestCase):
    """The class of an error that is not a LabError says whose fault it is."""

    def recorded(self, error):
        with tempfile.TemporaryDirectory() as td:
            attempt = outcomes.Attempt(arguments(Path(td)))
            attempt.fail(error)
            result = attempt.finalize()
        return result['infrastructure']['reason'], result['verdict']['attribution']

    def test_an_error_about_ownership_or_accounting_is_infrastructure(self):
        self.assertEqual(self.recorded(application_execution.ApplicationExecutionError()), ('accounting-unavailable', 'infrastructure'))
        self.assertEqual(self.recorded(tool_budgets.BudgetError()), ('accounting-unavailable', 'infrastructure'))
        self.assertEqual(self.recorded(tool_budgets.BudgetError(poison=True)), ('accounting-unavailable', 'infrastructure'))

    def test_a_budget_document_that_is_not_valid_is_the_plans_fault(self):
        for reason in ('contract_invalid', 'request_invalid'):
            self.assertEqual(self.recorded(tool_budgets.BudgetError(reason)), ('invalid-plan', 'configuration'), reason)
        for reason in ('tool_budget_exhausted', 'operation_not_granted', 'something'):
            self.assertEqual(self.recorded(tool_budgets.BudgetError(reason)), ('internal-error', 'infrastructure'), reason)

    def test_an_experiment_error_names_its_cause_at_the_raise_site(self):
        self.assertEqual(self.recorded(experiments.ExperimentError('Invalid runtime profile')), ('invalid-experiment', 'configuration'))
        self.assertEqual(self.recorded(experiments.ExperimentBusy('Another controller owns this experiment')),
                         ('experiment-busy', 'infrastructure'))
        self.assertEqual(self.recorded(experiments.ExperimentStateError('Sealed attempt result changed')),
                         ('experiment-state-unsafe', 'infrastructure'))

    def test_a_busy_experiment_comes_from_the_real_raise_site(self):
        with tempfile.TemporaryDirectory() as td:
            with experiments.controller_lock(Path(td)):
                with self.assertRaises(experiments.ExperimentBusy) as caught:
                    with experiments.controller_lock(Path(td)):
                        pass
        self.assertEqual(self.recorded(caught.exception), ('experiment-busy', 'infrastructure'))

    def test_a_sealed_result_that_is_missing_comes_from_the_real_raise_site(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(experiments.ExperimentStateError):
                experiments.sealed_result(td, {'run_id': 'run', 'result_sha256': '0' * 64})
            self.assertIsNone(experiments.sealed_result(td, {'run_id': 'run'}))

    def test_a_failed_or_timed_out_build_and_a_refused_one_are_the_builds_fault(self):
        for error in (builder.BuildError('Image build failed (1); no unrestricted build fallback'),
                      builder.BuildError('Image build exceeded its wall-time budget; bounded builder is being removed')):
            self.assertEqual(self.recorded(error), ('image-build-failed', 'infrastructure'))

    def test_a_declared_output_that_exists_is_the_plans_fault(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            (workspace / 'out').mkdir()
            (workspace / 'out' / 'report.md').write_text('x')
            plan = {'stages': [{'completion': {'report_path': 'out/report.md', 'artifacts': []}}]}
            with self.assertRaises(application_dispatch.DeclaredOutputError) as caught:
                application_dispatch._reserved_outputs(workspace, plan)
        self.assertEqual(self.recorded(caught.exception), ('invalid-plan', 'configuration'))

    def test_the_browser_policy_errors_split_a_wrong_choice_from_a_damaged_install(self):
        self.assertEqual(self.recorded(browser_security.BrowserPolicySelectionError('x')), ('browser-policy-invalid', 'configuration'))
        self.assertEqual(self.recorded(browser_security.BrowserPolicyFileError('x')), ('runtime-modified', 'infrastructure'))
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(browser_security.BrowserPolicyFileError):
                browser_security.verify(Path(td) / 'missing.json')
        with self.assertRaises(browser_security.BrowserPolicySelectionError):
            browser_security.selection('core', 'chromium-userns', 'linux/arm64')

    def test_a_scorer_asset_that_cannot_be_read_is_a_scorer_error(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(scoring.ScorerError):
                scoring.freeze({'assets': [{'source': str(Path(td) / 'missing.py'), 'target': 'score.py'}]}, Path(td) / 'frozen')
        self.assertEqual(self.recorded(scoring.ScorerError('x')), ('invalid-plan', 'configuration'))

    def test_a_controller_fault_is_not_a_command_the_user_got_wrong(self):
        for code, attribution in (('accounting-unavailable', 'infrastructure'), ('internal-error', 'infrastructure'),
                                  ('invalid-stage-control', 'configuration')):
            self.assertEqual(self.recorded(controls.ControlError('x', code)), (code, attribution))
        self.assertEqual(self.recorded(controls.ControlError('x')), ('internal-error', 'infrastructure'))


class TerminalLine(unittest.TestCase):
    def line(self, error, **named):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = lab.emit_failure(error, **named)
        return code, errors.getvalue().splitlines()[0]

    def test_an_error_the_runner_does_not_map_keeps_its_class_on_the_terminal(self):
        self.assertEqual(self.line(ValueError('plain failure')), (2, 'BLOCKED [internal-error] (ValueError): plain failure'))
        self.assertEqual(self.line(OSError('disk gone')), (2, 'BLOCKED [internal-error] (OSError): disk gone'))
        self.assertEqual(self.line(FileNotFoundError('x'), phase='image'), (2, 'BLOCKED [internal-error] phase=image (FileNotFoundError): x'))
        self.assertEqual(self.line(RuntimeError('boom')), (70, 'INTERNAL [RuntimeError]: boom'))

    def test_an_error_that_names_its_code_shows_no_class(self):
        self.assertEqual(self.line(lab.LabError('Plan must be a JSON object', 'invalid-plan')),
                         (2, 'BLOCKED [invalid-plan]: Plan must be a JSON object'))
        self.assertEqual(self.line(lab.LabError('Runner state', 'internal-error')), (2, 'BLOCKED [internal-error]: Runner state'))
        self.assertEqual(self.line(scoring.ScorerError('bad asset')), (2, 'BLOCKED [invalid-plan]: bad asset'))
        self.assertEqual(self.line(builder.BuildError('Image build failed (1)')), (2, 'BLOCKED [image-build-failed]: Image build failed (1)'))

    def test_a_command_prints_the_class_of_an_unmapped_error_outside_a_run(self):
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / 'plan.json'
            plan.write_text('{}')
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors), mock.patch.object(lab, 'validate_plan', side_effect=KeyError('field')):
                self.assertEqual(lab.cli(['validate-plan', '--plan', str(plan)]), 70)
        self.assertTrue(errors.getvalue().startswith("INTERNAL [KeyError]"))


if __name__ == '__main__':
    unittest.main()
