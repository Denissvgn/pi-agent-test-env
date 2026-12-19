"""A blocked or failed run records a code from reasons.py in result.json, never a class name or raw text."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tests.test_verdict import arguments, sealed, suite

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import diagnostics  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402

REAL_PROBE_IMAGE = lab.probe_image
SENTINEL = 'sentinel-raw-text-0451'


def failing_stage(stream, label, error):
    """Make the supervisor of one stage raise `error`; every other stage keeps its synthetic receipt."""
    synthetic = stream.side_effect

    def fake(argv, logdir, timeout, name, *args, **kw):
        stage = kw.get('stage')
        if (stage[1]['label'] if stage else logdir.name) == label:
            raise error
        return synthetic(argv, logdir, timeout, name, *args, **kw)
    stream.side_effect = fake


class PhaseTests(unittest.TestCase):
    """One failure in each phase, run through the real run_suite; only Docker and the endpoint are synthetic."""

    def run_blocked(self, prepare, expected_code, expected_status=2, **plan):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            a = arguments(top, **plan)
            stream = suite(stack, receipts=prepare.get('receipts') if prepare else None)
            if prepare and 'setup' in prepare:
                prepare['setup'](stack, a, top, stream)
            self.assertEqual(lab.run_suite(a), expected_status)
            root, result = sealed(top) if (top / 'results/latest').exists() else (None, None)
            if result is None:
                latest = sorted((top / 'results').glob('*'))[0]
                result = lab.controls.read(latest / 'result.json')
            self.assertTrue(result['sealed'])
            infrastructure = result['infrastructure']
            code = infrastructure['reason'] if infrastructure['reason'] else result['verdict']['reason']
            self.assertEqual(code, expected_code)
            self.assertIn(code, reasons.CODES)
            self.assertNotIn(code, ('LabError', 'RuntimeError', 'ValueError'))
            if infrastructure['reason']:
                self.assertEqual(infrastructure['remedy'], reasons.remedy(code))
            return result

    def test_validation_phase(self):
        result = self.run_blocked(None, 'invalid-plan', agents=[{'name': 5, 'prompt': 'Synthetic task', 'require_tools': []}])
        self.assertEqual((result['status'], result['infrastructure']['status']), ('BLOCKED', 'failed'))
        self.assertEqual({k: result['verdict'][k] for k in ('outcome', 'attribution', 'reason')},
                         {'outcome': 'blocked', 'attribution': 'configuration', 'reason': 'invalid-plan'})

    def test_admission_phase(self):
        def inside_project(stack, a, top, stream):
            a.lock_file = str(top / 'project' / 'lease')
        result = self.run_blocked({'setup': inside_project}, 'path-inside-project')
        self.assertEqual(result['infrastructure']['phase'], 'admission')
        self.assertEqual(result['verdict']['outcome'], 'blocked')

    def test_admission_phase_with_a_busy_lock_keeps_its_published_code(self):
        def busy(stack, a, top, stream):
            stack.enter_context(mock.patch.object(lab, '_suite_admission', side_effect=lab.AdmissionError('host-admission-busy')))
        result = self.run_blocked({'setup': busy}, 'host-admission-busy')
        self.assertEqual(result['verdict']['attribution'], 'infrastructure')

    def test_image_phase(self):
        def wrong_platform(stack, a, top, stream):
            inspected = json.dumps([{'Id': 'sha256:fixture', 'Os': 'linux', 'Architecture': 'amd64', 'Config': {}}])
            stack.enter_context(mock.patch.object(lab, 'probe_image', REAL_PROBE_IMAGE))
            stack.enter_context(mock.patch.object(lab, 'command', return_value=mock.Mock(stdout=inspected, returncode=0)))
        result = self.run_blocked({'setup': wrong_platform}, 'image-platform-mismatch')
        self.assertEqual(result['infrastructure']['phase'], 'image')

    def test_preflight_phase(self):
        result = self.run_blocked({'receipts': lambda label, stage: {'exit_code': 1, 'termination_reason': 'process_error'}
                                   if label == 'preflight' else {}}, 'preflight-failed')
        self.assertEqual(result['infrastructure']['phase'], 'preflight')

    def test_setup_phase(self):
        result = self.run_blocked({'receipts': lambda label, stage: {'exit_code': 1, 'termination_reason': 'process_error'}
                                   if label.startswith('setup') else {}}, 'setup-failed',
                                  setup=[{'name': 'prepare', 'argv': ['false']}])
        self.assertEqual(result['infrastructure']['phase'], 'setup')
        self.assertEqual(result['verdict']['outcome'], 'setup_failed')

    def test_agent_phase(self):
        def runtime_changed(stack, a, top, stream):
            failing_stage(stream, 'agent-1-dev', lab.LabError(f'Runtime snapshot changed {SENTINEL}', 'runtime-modified'))
        result = self.run_blocked({'setup': runtime_changed}, 'runtime-modified', expected_status=1)
        self.assertEqual(result['infrastructure']['phase'], 'agents')
        self.assertEqual((result['verdict']['outcome'], result['verdict']['phase'], result['verdict']['reason']),
                         ('infrastructure_fault', 'agent', 'runtime-modified'))
        self.assertNotIn(SENTINEL, json.dumps(result))

    def test_check_phase(self):
        def never_started(stack, a, top, stream):
            failing_stage(stream, 'check-1-oracle', lab.LabError(f'Docker refused {SENTINEL}', 'docker-error'))
        result = self.run_blocked({'setup': never_started}, 'check_not_started', expected_status=1)
        self.assertEqual((result['verdict']['outcome'], result['verdict']['phase']), ('infrastructure_fault', 'check'))
        self.assertNotIn(SENTINEL, json.dumps(result))


class AttemptFailTests(unittest.TestCase):
    def recorded(self, error):
        with tempfile.TemporaryDirectory() as td:
            attempt = outcomes.Attempt(arguments(Path(td)))
            attempt.fail(error)
            return attempt.finalize()

    def test_a_labError_never_records_its_class_name(self):
        for code in sorted(reasons.CODES):
            with self.subTest(code=code):
                result = self.recorded(lab.LabError(f'message {SENTINEL}', code))
                infrastructure = result['infrastructure']
                self.assertEqual(infrastructure['reason'], code)
                self.assertEqual(infrastructure['remedy'], diagnostics.default_remedy(code))
                self.assertNotIn('LabError', json.dumps(result))
                self.assertNotIn(SENTINEL, json.dumps(result))
        for error in (lab.LabError('no code'), lab.LabError('empty code', ''), lab.LabError('not a string', 7)):
            with self.subTest(error=str(error)):
                infrastructure = self.recorded(error)['infrastructure']
                self.assertEqual(infrastructure['reason'], reasons.INTERNAL_ERROR)
                self.assertEqual(infrastructure['remedy'], diagnostics.default_remedy(reasons.INTERNAL_ERROR))
                self.assertNotEqual(infrastructure['reason'], 'LabError')

    def test_a_remedy_of_the_raise_site_replaces_the_default(self):
        infrastructure = self.recorded(lab.LabError('m', 'missing-secret', 'Set KEY_X.'))['infrastructure']
        self.assertEqual((infrastructure['reason'], infrastructure['remedy']), ('missing-secret', 'Set KEY_X.'))

    def test_the_printed_failure_carries_the_code_and_the_default_remedy(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = lab.emit_failure(lab.LabError('Plan must be a JSON object', 'invalid-plan'))
            uncoded = lab.emit_failure(lab.LabError('Something'))
        self.assertEqual((code, uncoded), (2, 2))
        self.assertEqual(errors.getvalue().splitlines(),
                         ['BLOCKED [invalid-plan]: Plan must be a JSON object',
                          'Remedy: ' + reasons.remedy('invalid-plan'),
                          'BLOCKED [internal-error]: Something',
                          'Remedy: ' + reasons.remedy('internal-error')])

    def test_other_classes_are_mapped_and_keep_their_name_apart(self):
        infrastructure = self.recorded(RuntimeError('x'))['infrastructure']
        self.assertEqual((infrastructure['reason'], infrastructure['error_class']), ('internal-error', 'RuntimeError'))
        self.assertEqual(infrastructure['remedy'], reasons.remedy('internal-error'))

    def test_placeholders_of_a_default_remedy_show_as_names(self):
        self.assertIn('<name>', self.recorded(lab.LabError('m', 'missing-secret'))['infrastructure']['remedy'])
        self.assertNotIn('{', self.recorded(lab.LabError('m', 'unsupported-pi-release'))['infrastructure']['remedy'])


if __name__ == '__main__':
    unittest.main()
