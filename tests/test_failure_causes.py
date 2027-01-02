"""No exception class, however it is raised, can put its class name into a reason of the run record."""
import importlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_verdict import arguments, record as verdict_record

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import resources  # noqa: E402

SENTINEL = 'sentinel-raw-text-0451'

# The classes that need arguments a probe message cannot supply.
FACTORIES = {
    'AdmissionError': lambda cls: cls('host-admission-busy'),
    'ContainerStartError': lambda cls: cls(
        {'started': False, 'launch_failure': 'docker-error', 'cleanup_confirmed': True, 'docker_exit_code': 125},
        'preflight', 'boundary'),
    'IndexedError': lambda cls: cls('catalog-invalid'),
    'RegistryError': lambda cls: cls(SENTINEL),
}

BUILTINS = (ValueError, OSError, FileNotFoundError, PermissionError, KeyError, TypeError, RuntimeError, OverflowError,
            ZeroDivisionError, UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte'),
            json.JSONDecodeError('Expecting value', '', 0), subprocess.TimeoutExpired(['x'], 1))


def runner_classes():
    """Every exception class that a module of skill/scripts defines."""
    found = {}
    for path in sorted((ROOT / 'scripts').glob('*.py')):
        module = importlib.import_module(path.stem)
        for name, value in vars(module).items():
            if isinstance(value, type) and issubclass(value, Exception) and value.__module__ == path.stem:
                found[(path.stem, name)] = value
    return found


def instance(kind):
    if isinstance(kind, BaseException):
        return kind
    if kind.__name__ in FACTORIES:
        return FACTORIES[kind.__name__](kind)
    try:
        return kind(SENTINEL)
    except Exception:  # noqa: BLE001 - a class with another constructor is built without one
        return kind.__new__(kind)


class EveryClassTests(unittest.TestCase):
    def recorded(self, error):
        with tempfile.TemporaryDirectory() as directory:
            attempt = outcomes.Attempt(arguments(Path(directory)))
            attempt.fail(error)
            return attempt.finalize()

    def test_the_sweep_finds_the_classes_the_runner_defines(self):
        names = {name for _, name in runner_classes()}
        for expected in ('LabError', 'EnvError', 'SecretError', 'ControlError', 'LockBusy', 'CredentialError',
                         'ScorerError', 'ProfileError', 'PatchError', 'AdmissionError', 'IndexedError', 'RegistryError',
                         'ContractError', 'ParallelError', 'CleanupError', 'EndpointResponseError'):
            self.assertIn(expected, names)
        self.assertGreater(len(names), 30)

    def test_no_class_name_reaches_a_reason_of_the_record_or_the_verdict(self):
        classes = runner_classes()
        every_name = {kind.__name__ for kind in classes.values()} | {
            kind.__name__ if isinstance(kind, type) else type(kind).__name__ for kind in BUILTINS}
        for kind in [*classes.values(), *BUILTINS]:
            error = instance(kind)
            label = kind.__name__ if isinstance(kind, type) else type(kind).__name__
            with self.subTest(error=label):
                result = self.recorded(error)
                for reason in (result['infrastructure']['reason'], result['verdict']['reason']):
                    self.assertIn(reason, reasons.CODES)
                    self.assertNotIn(reason, every_name)
                self.assertNotIn(SENTINEL, json.dumps(result))
                self.assertEqual(outcomes.failure_fields(error, resources.admission_diagnostic(error))['reason'] in reasons.CODES, True)

    def test_each_cause_has_the_code_that_says_what_is_wrong(self):
        classes = {name: kind for (_, name), kind in runner_classes().items()}
        expected = {
            'ScorerError': 'invalid-plan', 'ProfileError': 'unsupported-agent-profile', 'ContractError': 'invalid-plan',
            'NativeBudgetControlError': 'invalid-plan', 'PreparationError': 'invalid-plan', 'VariantError': 'invalid-experiment',
            'ApplicationExecutionError': 'accounting-unavailable', 'ExperimentError': 'invalid-experiment',
            'ApplicationExperimentError': 'invalid-experiment',
            'ExperimentBusy': 'experiment-busy', 'ExperimentStateError': 'experiment-state-unsafe',
            'BuildError': 'image-build-failed', 'BrowserPolicySelectionError': 'browser-policy-invalid',
            'BrowserPolicyFileError': 'runtime-modified', 'DeclaredOutputError': 'invalid-plan',
            'PatchError': 'unsafe-workspace-patch', 'CredentialError': 'application-credentials',
            'EndpointResponseError': 'endpoint-error', 'SecretError': 'secret-store-insecure',
            'ControlError': 'internal-error', 'LockBusy': 'control_lock_busy', 'EnvError': 'environment-broken',
            'ParallelError': 'internal-error', 'CleanupError': 'internal-error', 'ClientError': 'internal-error',
            'EvidenceError': 'internal-error', 'ReadError': 'internal-error', 'NativeExecutionError': 'internal-error',
            'CompletionReportingError': 'internal-error', 'NativeBudgetReportingError': 'internal-error',
            'LabError': 'internal-error', 'ContainerStartError': 'docker-error',
        }
        for name, code in expected.items():
            with self.subTest(name=name):
                self.assertEqual(outcomes.reason_of(instance(classes[name])), code)
        # A budget error names its own cause: the plan's document, or the runner's accounting.
        budget = classes['BudgetError']
        for error, code in ((budget('contract_invalid'), 'invalid-plan'), (budget('request_invalid'), 'invalid-plan'),
                            (budget(), 'accounting-unavailable'), (budget(poison=True), 'accounting-unavailable'),
                            (budget('tool_budget_exhausted'), 'internal-error'), (budget(SENTINEL), 'internal-error')):
            self.assertEqual(outcomes.reason_of(error), code, error.reason)
        for error, code in ((UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'x'), 'internal-error'), (OSError('x'), 'internal-error'),
                            (RuntimeError('x'), 'internal-error'), (ValueError('x'), 'internal-error')):
            self.assertEqual(outcomes.reason_of(error), code)

    def test_a_runner_error_with_its_own_reason_keeps_it_when_the_reason_is_listed(self):
        secret = lab.secret_store.SecretError('m', 'invalid-secret')
        control = lab.controls.ControlError('m', 'invalid-stage-control')
        self.assertEqual((outcomes.reason_of(secret), outcomes.reason_of(control)), ('invalid-secret', 'invalid-stage-control'))
        for error in (lab.secret_store.SecretError('m', 'not-a-code'), lab.controls.ControlError('m', 'not-a-code'),
                      lab.secret_store.SecretError('m', ['list'])):
            self.assertEqual(outcomes.reason_of(error), 'internal-error')
        # An unknown class does not get to pick its code through an attribute.
        spoof = RuntimeError('m')
        spoof.reason = 'missing-secret'
        self.assertEqual(outcomes.reason_of(spoof), 'internal-error')
        # A state of a saved environment without a reason of its own maps to its state's code.
        self.assertEqual(outcomes.reason_of(lab.lab_env.EnvError('m', 'no-environment')), 'environment-no-environment')
        self.assertEqual(outcomes.reason_of(lab.lab_env.EnvError('m', 'broken', 'chat-failed')), 'chat-failed')


class ErrorClassFieldTests(unittest.TestCase):
    def recorded(self, error):
        with tempfile.TemporaryDirectory() as directory:
            attempt = outcomes.Attempt(arguments(Path(directory)))
            attempt.fail(error)
            return attempt.finalize()

    def test_an_unexpected_error_keeps_its_class_name_and_nothing_else(self):
        for kind in (RuntimeError, KeyError, ValueError, OSError):
            with self.subTest(kind=kind.__name__):
                infrastructure = self.recorded(kind(SENTINEL))['infrastructure']
                self.assertEqual(infrastructure['reason'], 'internal-error')
                self.assertEqual(infrastructure['error_class'], kind.__name__)
                self.assertEqual(set(infrastructure) - {'status', 'phase', 'reason', 'remedy', 'error_digest', 'error_class'}, set())
                self.assertNotIn(SENTINEL, json.dumps(infrastructure))

    def test_a_labError_never_carries_a_class_field(self):
        for error in (lab.LabError(SENTINEL), lab.LabError(SENTINEL, 'internal-error')):
            infrastructure = self.recorded(error)['infrastructure']
            self.assertEqual(infrastructure['reason'], 'internal-error')
            self.assertNotIn('error_class', infrastructure)

    def test_a_named_cause_has_no_class_field_and_a_malformed_name_is_dropped(self):
        for error in (lab.LabError(SENTINEL, 'invalid-plan'), lab.secret_store.SecretError(SENTINEL),
                      lab.lab_env.EnvError(SENTINEL, 'broken', 'chat-failed'), resources.AdmissionError('host-admission-busy')):
            with self.subTest(error=type(error).__name__):
                self.assertNotIn('error_class', self.recorded(error)['infrastructure'])
        odd = type('Not a name\n' + SENTINEL, (RuntimeError,), {})
        infrastructure = self.recorded(odd('m'))['infrastructure']
        self.assertEqual(infrastructure['reason'], 'internal-error')
        self.assertNotIn('error_class', infrastructure)
        self.assertNotIn(SENTINEL, json.dumps(infrastructure))

    def test_a_second_failure_replaces_the_field(self):
        with tempfile.TemporaryDirectory() as directory:
            attempt = outcomes.Attempt(arguments(Path(directory)))
            attempt.fail(RuntimeError('a'))
            attempt.fail(lab.LabError('b', 'invalid-plan'))
            self.assertNotIn('error_class', attempt.record['infrastructure'])

    def test_the_contract_page_documents_the_field(self):
        text = (ROOT / 'references/EVALUATION-CONTRACT.md').read_text()
        self.assertIn('`infrastructure.error_class`', text)
        self.assertIn('error_class', (ROOT / 'references/REASON-CODES.md').read_text())


class RecordsOfEarlierReleasesTests(unittest.TestCase):
    def test_the_verdict_still_reads_a_class_name_it_finds_in_an_old_record(self):
        for name, attribution in (('LabError', 'configuration'), ('ScorerError', 'configuration'),
                                  ('JSONDecodeError', 'configuration'), ('ValueError', 'infrastructure'),
                                  ('SecretError', 'infrastructure'), ('RuntimeError', 'infrastructure')):
            with self.subTest(name=name):
                value = verdict_record(infrastructure={'status': 'failed', 'phase': 'secret', 'reason': name},
                                       invocation={'status': 'not_started', 'attempted_stages': 0},
                                       termination={'reason': 'not_started'}, agents=[], checks=[],
                                       scoring={'status': 'not_started'}, task_result={'status': 'unknown'})
                value.update(status='BLOCKED', exit_code=2)
                verdict = outcomes.verdict(value)
                self.assertEqual((verdict['outcome'], verdict['attribution'], verdict['reason']), ('blocked', attribution, name))


class InputFileTests(unittest.TestCase):
    def test_an_unreadable_or_undecodable_input_gets_the_code_of_that_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'binary').write_bytes(b'\xff')
            (root / 'text').write_text('not json')
            for loader, code in ((lab.load_plan, 'invalid-plan'), (lab.load_endpoint, 'invalid-endpoint'),
                                 (lab.load_environment, 'invalid-environment-file')):
                for name in ('binary', 'text', 'missing'):
                    with self.subTest(code=code, file=name), self.assertRaises(lab.LabError) as caught:
                        lab.read_input(loader, code, root / name)
                    self.assertEqual(caught.exception.reason, code)
                    self.assertIsInstance(caught.exception.__cause__, (OSError, ValueError))

    def test_a_plan_that_is_not_json_is_an_invalid_plan_in_both_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            plan.write_text('{')
            for command in (['validate-plan', '--plan', str(plan)],):
                result = subprocess.run([sys.executable, str(ROOT / 'scripts/pi_lab.py'), *command], capture_output=True,
                                        text=True, timeout=60)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertRegex(result.stderr.splitlines()[0], r'^BLOCKED \[invalid-plan\]: ')

    def test_the_stage_control_and_secret_errors_carry_the_cause(self):
        controls, store = lab.controls, lab.secret_store
        self.assertEqual(controls.LockBusy('x').reason, 'control_lock_busy')
        self.assertEqual(controls.ControlError('x').reason, 'internal-error')
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(store.SecretError) as caught:
            store.write_secret('not a name', 'value', directory)
        self.assertEqual(caught.exception.reason, 'invalid-secret')
        with self.assertRaises(store.SecretError) as caught:
            store.write_secret('GOOD_NAME', 'two words', tempfile.gettempdir())
        self.assertEqual(caught.exception.reason, 'invalid-secret')


if __name__ == '__main__':
    unittest.main()
