"""Machine-readable output: status views, failure objects on stderr, documents on stdout, watch and terminal rules.

Child processes run pi_lab.py with an empty PATH (no Docker) and a private HOME; the stage functions of
the in-process checks are replaced with synthetic results. No container, model or real time beyond a second.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract_fixture
import pi_lab as lab
import reasons
import run_cleanup

# The field names of the documents in tag v4.11.0. Source of each list, checked once against the tag:
#   V411_RECEIPT_FIELDS:    git show v4.11.0:skill/scripts/pi_lab.py, image_info() and probe_image() keys,
#                           the release_contract assignment and the receipt.update() of ensure_image.
#   V411_DOCTOR_FIELDS:     git show v4.11.0:skill/scripts/pi_lab.py, the report of cmd_doctor.
#   V411_PREFLIGHT_FIELDS:  git show v4.11.0:skill/scripts/pi_lab.py, the report of preflight_only.
#   V411_RUN_RESULT_FIELDS: git show v4.11.0:skill/scripts/outcomes.py, the dictionary returned by initial().
# The new output must keep every one of them with the same meaning.
V411_RECEIPT_FIELDS = {'id', 'reference', 'platform', 'repo_digests', 'created', 'capabilities', 'release_contract',
                       'action', 'alias', 'host'}
V411_DOCTOR_FIELDS = {'status', 'checks', 'scope', 'next_steps'}
V411_PREFLIGHT_FIELDS = {'run_dir', 'host', 'image', 'endpoint', 'network', 'key_source', 'process'}
V411_RUN_RESULT_FIELDS = {'schema', 'document_type', 'run_id', 'attempt_id', 'experiment_id', 'trial_id',
                          'attempt_index', 'retry_of_attempt_id', 'status', 'started_at', 'run_dir', 'workspace',
                          'infrastructure', 'invocation', 'termination', 'scoring', 'task_result', 'assistance',
                          'protected_inputs', 'agents', 'checks', 'sealed'}
FAILURE_FIELDS = {'status', 'reason', 'phase', 'message', 'remedy', 'exit_code'}


def sealed_run(root, exit_code=1, status='FAIL', sealed=True):
    """A run directory with the summary a finished `run` leaves behind (status reads only this file)."""
    run = root / 'results' / 'run-fixture'
    run.mkdir(parents=True)
    summary = {'schema': 2, 'document_type': 'run_result', 'run_id': '11111111-2222-3333-4444-555555555555',
               'attempt_id': 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee', 'status': status, 'exit_code': exit_code,
               'sealed': sealed, 'started_at': '2026-12-19T10:00:00Z',
               'host': {'native_platform': 'linux/arm64', 'selected_platform': 'linux/arm64'},
               'image': {'reference': 'pi-agent:fixture'},
               'verdict': {'outcome': status, 'attribution': 'none', 'phase': 'none', 'stage': '-',
                           'reason': '-', 'exit_code': exit_code}}
    (run / 'summary.json').write_text(json.dumps(summary))
    (run / 'active_stage.json').write_text('{}')
    return run


class ChildEnvironment:
    """Runs pi_lab.py as a child process with no Docker on PATH and a private home and secret store."""

    def __init__(self, root):
        self.root = root
        self.home = root / 'home'
        self.home.mkdir(exist_ok=True)
        self.empty = root / 'no-tools'
        self.empty.mkdir(exist_ok=True)
        self.secrets = root / 'secrets'
        self.secrets.mkdir(exist_ok=True)

    def run(self, argv, *, stdin=None, timeout=30):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PI_APP_', 'PI_LAB_')) and k not in ('PI_API_KEY', 'DOCKER_HOST')}
        env.update(PYTHONPATH=str(ROOT / 'scripts'), PYTHONDONTWRITEBYTECODE='1', PATH=str(self.empty), HOME=str(self.home),
                   PI_LAB_SECRETS_DIR=str(self.secrets))
        out, err = self.root / 'child.stdout', self.root / 'child.stderr'
        with out.open('w') as o, err.open('w') as e:
            child = subprocess.Popen([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), *argv], env=env,
                                     stdin=stdin, stdout=o, stderr=e, text=True)
            try:
                code = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
        return code, out.read_text(), err.read_text()


class StatusViewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.child = ChildEnvironment(self.root)

    def test_status_json_is_one_object_with_every_value_of_the_text_view(self):
        run = sealed_run(self.root)
        code, text, err = self.child.run(['status', '--run', str(run)])
        self.assertEqual((code, err), (0, ''))
        code, raw, err = self.child.run(['status', '--run', str(run), '--format', 'json'])
        self.assertEqual((code, err), (0, ''))
        view = json.loads(raw)
        self.assertEqual(view['schema'], 1)
        # Each value the text view prints has its field in the JSON object.
        shown = dict(line.split(': ', 1) for line in text.splitlines() if line.startswith(('Overall Status', 'Image', 'Labelled')))
        self.assertEqual(view['status'], shown['Overall Status'].split(' (')[0])
        self.assertEqual(view['image'], shown['Image'])
        self.assertEqual(view['started_at'], '2026-12-19T10:00:00Z')
        self.assertEqual(view['run_id'], '11111111-2222-3333-4444-555555555555')
        self.assertEqual(view['run_dir'], str(run))
        self.assertEqual(view['verdict']['outcome'], 'FAIL')
        self.assertEqual(view['host'], {'native_platform': 'linux/arm64', 'selected_platform': 'linux/arm64'})
        self.assertEqual(view['image'], 'pi-agent:fixture')
        self.assertEqual(view['active_stage']['label'], 'unknown')
        self.assertEqual(shown['Labelled Docker Resources'], 'unknown (run identity unavailable)')
        self.assertEqual(view['labelled_resources'], {'state': 'unknown', 'detail': 'run identity unavailable'})
        self.assertEqual(view['sealed'], True)
        self.assertEqual(view['exit_code'], 1)

    def test_status_json_failure_is_one_object_on_stderr(self):
        code, out, err = self.child.run(['status', '--results-dir', str(self.root / 'none'), '--format', 'json'])
        self.assertEqual(code, 2)
        self.assertEqual(out, '')
        failure = json.loads(err)
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual(failure['reason'], 'run-not-found')
        self.assertEqual(failure['status'], 'BLOCKED')
        self.assertEqual(failure['exit_code'], 2)
        self.assertEqual(failure['remedy'], reasons.remedy('run-not-found'))


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def test_watch_ends_with_the_exit_code_of_the_run_sealed_during_the_watch(self):
        run = sealed_run(self.root, exit_code=1, status='FAIL', sealed=False)
        polls = []

        def seal_after_two_polls(seconds):
            polls.append(seconds)
            if len(polls) == 2:
                summary = json.loads((run / 'summary.json').read_text())
                summary['sealed'] = True
                (run / 'summary.json').write_text(json.dumps(summary))

        out = io.StringIO()
        args = lab.parser().parse_args(['status', '--run', str(run), '--watch', '--interval', '0.01'])
        with mock.patch.object(lab.time, 'sleep', side_effect=seal_after_two_polls), contextlib.redirect_stdout(out):
            self.assertEqual(lab.cmd_status(args), 1)
        self.assertEqual(polls, [0.01, 0.01])
        self.assertEqual(out.getvalue().count('=== PI RUN STATUS ==='), 3)

    def test_watch_json_ends_with_the_sealed_view(self):
        run = sealed_run(self.root, exit_code=0, status='PASS')
        out = io.StringIO()
        args = lab.parser().parse_args(['status', '--run', str(run), '--watch', '--format', 'json', '--interval', '0.01'])
        with mock.patch.object(lab.time, 'sleep'), contextlib.redirect_stdout(out):
            self.assertEqual(lab.cmd_status(args), 0)
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])['sealed'], True)

    def test_ctrl_c_during_watch_exits_130(self):
        run = sealed_run(self.root, sealed=False)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(lab.time, 'sleep', side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(lab.cli(['status', '--run', str(run), '--watch']), 130)

    def test_interval_must_be_positive(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                lab.parser().parse_args(['status', '--watch', '--interval', '0'])


class FailureObjectTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.child = ChildEnvironment(self.root)
        (self.root / 'project').mkdir()

    def run_args(self, *extra):
        return ['run', '--plan', str(self.root / 'missing-plan.json'), '--project', str(self.root / 'project'),
                '--endpoint', str(self.root / 'endpoint.json'), '--results-dir', str(self.root / 'results'),
                '--lock-file', str(self.root / 'lease'), *extra]

    def test_blocked_run_in_json_prints_one_document_and_one_failure_object(self):
        text_code, text_out, text_err = self.child.run(self.run_args())
        code, out, err = self.child.run(self.run_args('--format', 'json'))
        self.assertEqual(code, text_code)
        self.assertEqual(code, 2)
        # Stdout: exactly one run_result document, as in text mode.
        document = json.loads(out)
        self.assertEqual((document['schema'], document['document_type'], document['status']), (2, 'run_result', 'BLOCKED'))
        # Stderr: exactly one failure object with the six fields, and the text's code and remedy.
        failure = json.loads(err)
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual(failure['reason'], 'invalid-plan')
        self.assertEqual(failure['exit_code'], code)
        text_remedy = next(line for line in text_err.splitlines() if line.startswith('Remedy: ')).removeprefix('Remedy: ')
        self.assertEqual(failure['remedy'], text_remedy)
        self.assertIn('--plan', failure['remedy'])  # a plan file that is not there: its own remedy, not the table's sentence
        self.assertTrue(text_err.startswith('BLOCKED [invalid-plan]'))
        self.assertNotIn('Remedy:', err)

    def test_json_failure_reports_missing_secret_with_exit_3(self):
        endpoint = self.root / 'endpoint.json'
        endpoint.write_text(json.dumps({'base_url': 'http://127.0.0.1:9/v1', 'model': 'm', 'api_key_env': 'PI_API_KEY',
                                        'context_window': 8192, 'max_tokens': 1024}))
        args = ['preflight', '--endpoint', str(endpoint), '--results-dir', str(self.root / 'results'),
                '--lock-file', str(self.root / 'lease'), '--format', 'json']
        code, out, err = self.child.run(args, stdin=subprocess.PIPE, timeout=30)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(err)['reason'], 'missing-secret')
        self.assertEqual(json.loads(err)['exit_code'], 3)
        self.assertEqual(json.loads(out)['document_type'], 'preflight_report')

    def test_unexpected_exception_in_json_is_internal_with_its_code(self):
        with mock.patch.object(lab, 'status_view', side_effect=RuntimeError('first line\nsecond line')):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(lab.cli(['status', '--run', str(self.root), '--format', 'json']), 70)
        failure = json.loads(err.getvalue())
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual(failure['status'], 'INTERNAL')
        self.assertEqual(failure['reason'], reasons.INTERNAL_ERROR)
        self.assertEqual(failure['message'], 'RuntimeError: first line second line')
        self.assertEqual(failure['exit_code'], 70)

    def test_snapshot_and_include_lines_stay_off_stderr_in_json(self):
        report = {'classes': {'secret pattern': 1}, 'links_copied': 0, 'included': [], 'refused': [], 'matched': set()}
        with contextlib.redirect_stderr(io.StringIO()) as text:
            lab.report_copy({'copied': 0}, report, ['unmatched.env'])
        self.assertIn('Snapshot: skipped 1 path (1 secret pattern)', text.getvalue())
        self.assertIn("--include 'unmatched.env': no skipped path matches it", text.getvalue())
        lab.OUTPUT['format'] = 'json'
        try:
            with contextlib.redirect_stderr(io.StringIO()) as quiet:
                lab.report_copy({'copied': 0}, report, ['unmatched.env'])
        finally:
            lab.OUTPUT['format'] = 'text'
        self.assertEqual(quiet.getvalue(), '')


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.child = ChildEnvironment(self.root)

    def test_doctor_document_carries_schema_type_and_v411_fields(self):
        endpoint = self.root / 'endpoint.json'
        endpoint.write_text(json.dumps({'base_url': 'http://127.0.0.1:9/v1', 'model': 'm', 'api_key_env': 'PI_API_KEY',
                                        'context_window': 8192, 'max_tokens': 1024}))
        code, out, err = self.child.run(['doctor', '--skip-network', '--endpoint', str(endpoint),
                                         '--lock-file', str(self.root / 'lease')])
        document = json.loads(out)
        self.assertEqual((document['schema'], document['document_type']), (1, 'doctor_report'))
        self.assertTrue(V411_DOCTOR_FIELDS <= set(document))
        self.assertEqual(document['status'], 'BLOCKED')
        self.assertEqual(code, 2)

    def test_ensure_image_reuse_prints_receipt_document_on_stdout(self):
        receipt = {'id': 'sha256:unit', 'reference': 'pi-agent:fixture', 'platform': 'linux/arm64',
                   'repo_digests': [], 'created': '2026-12-19T00:00:00Z',
                   'capabilities': contract_fixture.capabilities(pi='0.87.1', package_list_sha256='abc')}
        args = lab.parser().parse_args(['ensure-image', '--image', 'pi-agent:fixture', '--platform', 'linux/arm64',
                                        '--policy', 'reuse', '--pi-version', '1.5.2'])
        out = io.StringIO()
        with mock.patch.object(lab, 'require_host', return_value={}), \
                mock.patch.object(lab, 'probe_image', return_value=dict(receipt)), \
                mock.patch.object(lab, 'admit_image', return_value={'release': '1.5.2'}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(lab.dispatch(args), 0)
        document = json.loads(out.getvalue())
        self.assertEqual((document['schema'], document['document_type']), (1, 'image_receipt'))
        self.assertTrue(V411_RECEIPT_FIELDS <= set(document))

    def test_failing_ensure_image_still_prints_one_document_on_stdout(self):
        code, out, err = self.child.run(['ensure-image', '--image', 'pi-agent:fixture', '--platform', 'linux/arm64',
                                         '--policy', 'reuse', '--format', 'json'])
        self.assertEqual(code, 2)
        document = json.loads(out)
        self.assertEqual((document['schema'], document['document_type'], document['status']), (1, 'image_receipt', 'BLOCKED'))
        self.assertEqual(document['reason'], 'docker-cli-missing')
        self.assertEqual(json.loads(err)['reason'], 'docker-cli-missing')

    def test_smoke_prints_one_run_result_with_v411_fields(self):
        from tests.test_results import fixture, mocked_suite
        import contextlib as cl
        with cl.ExitStack() as stack:
            args = fixture(self.root)
            args.secrets_dir = str(self.root / 'secrets')
            mocked_suite(stack)
            out = io.StringIO()
            stack.enter_context(mock.patch.object(lab, '_suite_admission', return_value=cl.nullcontext()))
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                lab.run_suite(args, smoke=False)
        document = json.loads(out.getvalue())
        self.assertEqual((document['schema'], document['document_type']), (2, 'run_result'))
        self.assertTrue(V411_RUN_RESULT_FIELDS <= set(document))


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.child = ChildEnvironment(self.root)

    def test_prompt_secret_without_standard_input_terminal_exits_3_and_reads_nothing(self):
        endpoint = self.root / 'endpoint.json'
        endpoint.write_text(json.dumps({'base_url': 'http://127.0.0.1:9/v1', 'model': 'm', 'api_key_env': 'PI_API_KEY',
                                        'context_window': 8192, 'max_tokens': 1024}))
        # The pipe is never written and never closed: a read or a prompt would wait until the timeout.
        code, out, err = self.child.run(['smoke', '--endpoint', str(endpoint), '--prompt-secret', '--format', 'json',
                                         '--results-dir', str(self.root / 'results'), '--lock-file', str(self.root / 'lease')],
                                        stdin=subprocess.PIPE, timeout=30)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(err)['reason'], 'missing-secret')

    def test_has_terminal_requires_a_terminal_on_standard_input(self):
        import secret_store
        with mock.patch.object(secret_store.sys, 'stdin') as stdin, \
                mock.patch('builtins.open', mock.mock_open()):
            stdin.isatty.return_value = False
            self.assertFalse(secret_store.has_terminal())


class OptionTests(unittest.TestCase):
    def test_format_option_is_accepted_by_each_command_that_prints_json(self):
        cases = [['run', '--plan', 'p.json'], ['smoke'], ['preflight'], ['doctor'], ['ensure-image'],
                 ['env', 'status'], ['status']]
        for argv in cases:
            with self.subTest(command=' '.join(argv)):
                args = lab.parser().parse_args([*argv, '--format', 'json'])
                self.assertEqual(args.format, 'json')
                self.assertEqual(lab.parser().parse_args(argv).format, 'text')

    def test_help_lists_the_exit_codes(self):
        text = lab.parser().format_help()
        for line in ('0 pass', '1 fail, assisted or recovered', '2 blocked or wrong usage', '3 missing key',
                     '10, 11 and 12 environment states', '70 internal error', '130 interrupted'):
            with self.subTest(line=line):
                self.assertIn(' '.join(line.split()), ' '.join(text.split()))



class UsageErrorTests(unittest.TestCase):
    """An argparse rejection with --format json is one failure object on stderr (no usage block)."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.child = ChildEnvironment(self.root)

    def test_json_usage_errors_are_one_object_on_stderr(self):
        cases = [
            (['status', '--format=json', '--no-such-option'], 'unrecognized'),
            (['status', '--format', 'json', '--watch', '--interval', 'soon'], 'invalid positive_seconds'),
            (['status', '--format', 'json', 'extra-positional'], 'unrecognized'),
            (['env', 'save', '--format', 'json', '--model', 'm'], 'required'),
        ]
        for argv, _ in cases:
            with self.subTest(argv=' '.join(argv)):
                code, out, err = self.child.run(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, '')
                failure = json.loads(err)
                self.assertEqual(set(failure), FAILURE_FIELDS)
                self.assertEqual((failure['reason'], failure['exit_code'], failure['phase']),
                                 ('invalid-arguments', 2, None))
                words = 'env save' if argv[0] == 'env' else argv[0]
                self.assertEqual(failure['remedy'], reasons.remedy('invalid-arguments', command=words))
                self.assertNotIn('usage:', err)
                self.assertNotIn('usage:', failure['message'])

    def test_json_usage_error_for_a_command_with_a_document_also_prints_the_document(self):
        code, out, err = self.child.run(['ensure-image', '--format', 'json', '--policy', 'bogus'])
        self.assertEqual(code, 2)
        document = json.loads(out)
        self.assertEqual((document['schema'], document['document_type'], document['reason']),
                         (1, 'image_receipt', 'invalid-arguments'))
        self.assertEqual(json.loads(err)['reason'], 'invalid-arguments')

    def test_text_usage_error_is_unchanged(self):
        code, out, err = self.child.run(['status', '--no-such-option'])
        self.assertEqual(code, 2)
        self.assertEqual(out, '')
        self.assertTrue(err.startswith('usage: pi_lab.py [-h]'), err)
        self.assertIn('error: unrecognized arguments', err)

    def test_help_and_version_are_not_changed_by_json(self):
        code, out, err = self.child.run(['run', '--format', 'json', '--help'])
        self.assertEqual((code, err), (0, ''))
        self.assertIn('usage:', out)
        code, out, err = self.child.run(['--version'])
        self.assertEqual((code, err), (0, ''))
        self.assertTrue(out.startswith('pi-agent-test-env '))


class RunFallbackTests(unittest.TestCase):
    """The evidence-destination and finalization fallbacks: one failure object in json, a text line in text."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def fallback(self, fmt, patch_target):
        from tests.test_results import fixture, mocked_suite
        root = Path(tempfile.mkdtemp(dir=self.root))
        with contextlib.ExitStack() as stack:
            args = fixture(root)
            args.secrets_dir = str(root / 'secrets')
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, '_suite_admission', return_value=contextlib.nullcontext()))
            stack.enter_context(patch_target)
            out, err = io.StringIO(), io.StringIO()
            lab.OUTPUT['format'] = fmt
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = lab.run_suite(args)
            finally:
                lab.OUTPUT['format'] = 'text'
        return code, out.getvalue(), err.getvalue()

    def test_evidence_destination_failure_json_has_one_object_and_one_document(self):
        code, out, err = self.fallback('json', mock.patch.object(lab.outcomes, 'Attempt', side_effect=PermissionError('no evidence')))
        self.assertEqual(code, 2)
        document = json.loads(out)
        self.assertEqual(document['document_type'], 'run_result')
        failure = json.loads(err)
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual((failure['reason'], failure['phase'], failure['exit_code']),
                         ('evidence_destination_unavailable', 'evidence_destination', 2))

    def test_evidence_destination_failure_text_names_the_reason_on_stderr(self):
        code, out, err = self.fallback('text', mock.patch.object(lab.outcomes, 'Attempt', side_effect=PermissionError('no evidence')))
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith('BLOCKED [evidence_destination_unavailable] phase=evidence_destination:'), err)
        self.assertIn('Remedy: ', err)
        self.assertEqual(json.loads(out)['document_type'], 'run_result')

    def test_finalization_failure_json_has_one_failure_object(self):
        code, out, err = self.fallback('json', mock.patch.object(lab.outcomes.Attempt, 'finalize', side_effect=OSError('disk full')))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)['document_type'], 'run_result')
        failure = json.loads(err)
        self.assertEqual((failure['reason'], failure['phase']), ('evidence_finalization_failed', 'finalization'))

    def test_finalization_failure_text_names_the_reason_on_stderr(self):
        code, out, err = self.fallback('text', mock.patch.object(lab.outcomes.Attempt, 'finalize', side_effect=OSError('disk full')))
        self.assertIn('BLOCKED [evidence_finalization_failed] phase=finalization: disk full', err)

    def test_progress_view_line_is_text_only(self):
        # Only the sealed summary's compatibility view fails; the run's result is already persisted.
        real = lab.outcomes.controls.atomic
        def atomic(path, value, *args, **kwargs):
            if Path(path).name == 'summary.json' and value.get('sealed') is True:
                raise OSError('summary view')
            return real(path, value, *args, **kwargs)
        code, out, err = self.fallback('json', mock.patch.object(lab.outcomes.controls, 'atomic', side_effect=atomic))
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        code, out, err = self.fallback('text', mock.patch.object(lab.outcomes.controls, 'atomic', side_effect=atomic))
        self.assertEqual(code, 0)
        self.assertIn('progress_view_unavailable', err)


class StatusFullViewTests(unittest.TestCase):
    """Criterion 1: a fixture with telemetry, parent and native budgets, budget commands and a stderr tail.

    Every text line is rebuilt from the JSON view; the rebuilt line must appear in the text output."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.run = self.root / 'run'
        self.run.mkdir()
        self.outbox = self.root / 'outbox'
        self.outbox.mkdir()
        (self.outbox / 'heartbeat.json').write_text('{}')
        self.logs = self.root / 'logs'
        self.logs.mkdir()
        (self.logs / 'stderr.log').write_text('\n'.join(f'line {n}' for n in range(7)) + '\n')
        self.budget_file = self.root / 'budget.json'
        self.budget_file.write_text('{}')
        (self.budget_file.parent / 'budget-updates').mkdir()
        (self.budget_file.parent / 'budget-updates' / 'u1.json').write_text('{}')
        self.control = self.root / 'control'
        self.control.mkdir()
        (self.control / 'task.json').write_text('{}')
        summary = {'schema': 2, 'document_type': 'run_result', 'run_id': 'run-x', 'status': 'RUNNING',
                   'started_at': '2026-12-19T10:00:00Z', 'sealed': False,
                   'host': {'native_platform': 'linux/arm64', 'selected_platform': 'linux/arm64'},
                   'image': {'reference': 'pi-agent:fixture'},
                   'verdict': {'outcome': 'RUNNING', 'attribution': 'none', 'phase': 'run', 'stage': 'dev',
                               'reason': None, 'exit_code': None}, 'reason': 'host-admission-busy',
                   'remedy': 'Wait for the lease.'}
        (self.run / 'summary.json').write_text(json.dumps(summary))
        (self.run / 'active_stage.json').write_text('{}')
        self.heartbeat = {'status': 'running', 'turn': 4, 'max_turns': 10, 'tokens': 900, 'max_total_tokens': 1000,
                          'elapsed_seconds': 30, 'timeout_seconds': 600,
                          'usage': {'categories': {'input': {'reported': 12}, 'output': {'reported': None}}},
                          'last_tool': 'read', 'recent_tools': ['read', 'bash'], 'container_arch': 'arm64',
                          'timestamp': time.time() - 5}
        self.budget = {'revision': 3, 'phase': 'running', 'effective_limits': {'turns': 10},
                       'original_limits': {'max_tool_calls': 50}, 'native_tool_budget': {'x': 1}}
        self.desc = {'label': 'dev', 'stage_id': 'stage-1', 'inbox': str(self.root / 'inbox'), 'outbox': str(self.outbox),
                     'control': str(self.control), 'logs': str(self.logs), 'kind': 'agent'}

    def patches(self, native=None):
        budget_path = self.budget_file
        def read(path):
            path = Path(path)
            if path == budget_path:
                return self.budget
            if path.name == 'task.json':
                return {'tools': ['read']}
            if path.name == 'u1.json':
                return {'id': 'cmd-1', 'status': 'applied'}
            raise AssertionError(f'unexpected read {path}')
        snapshot = native if native is not None else {
            'phase': 'running', 'counts': {'charged': 7, 'blocked': 1}, 'limits': {'max_tool_calls': 50},
            'remaining_admissible_calls': 43, 'accounting': 'complete',
            'per_tool': {'read': {'charged': 5}, 'bash': {'charged': 2}}}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(lab.controls, 'resolve', return_value=(self.desc, {'status': 'running'})))
        stack.enter_context(mock.patch.object(lab.controls, 'observations', return_value={'heartbeat': self.heartbeat}))
        stack.enter_context(mock.patch.object(lab.controls, 'budget_path', return_value=budget_path))
        stack.enter_context(mock.patch.object(lab.controls, 'read', side_effect=read))
        stack.enter_context(mock.patch.object(run_cleanup, 'run_identity', return_value='run-x'))
        stack.enter_context(mock.patch.object(run_cleanup, 'labelled', return_value=['c1']))
        if isinstance(snapshot, Exception):
            stack.enter_context(mock.patch('native_budget_controls.public_snapshot', side_effect=snapshot))
        else:
            stack.enter_context(mock.patch('native_budget_controls.public_snapshot', return_value=snapshot))
        return stack

    def view(self, *extra):
        args = lab.parser().parse_args(['status', '--run', str(self.run), *extra])
        return lab.status_view(args)

    def rebuilt_lines(self, view):
        """The text view rebuilt from the JSON view alone; a value missing from JSON breaks the rebuild."""
        lines = [f"Run Directory: {view['run_dir']}",
                 f"Overall Status: {view['status']} (Started: {view['started_at']})"]
        v = view['verdict']
        if v:
            dash = lambda key: v[key] if v[key] is not None else '-'
            lines.append('Verdict: {outcome} (attribution: {attribution}; phase: {phase}; stage: {stage}; reason: {reason}; exit {exit_code})'.format(
                **{k: dash(k) for k in ('outcome', 'attribution', 'phase', 'stage', 'reason', 'exit_code')}))
        if view['blocked']:
            lines += [f"Blocked Reason: {view['blocked']['reason']}", f"Remedy: {view['blocked']['remedy']}"]
        h = view['host']
        lines.append(f"Host Architecture: {h['native_platform']} (Selected: {h['selected_platform']})")
        lines.append(f"Image: {view['image']}")
        a = view['active_stage']
        lines.append(f"Active Stage: {a['label']} (Status: {a['status']}, Exit: {a['exit_code']})")
        r = view['labelled_resources']
        if r['state'] == 'unknown':
            lines.append(f"Labelled Docker Resources: unknown ({r['detail']})")
        else:
            lines.append(f"Labelled Docker Resources: {r['containers']} container(s), {r['networks']} network(s) still exist for run {r['run_id']}")
        b = view['parent_budget']
        if b:
            lines.append(f"Parent Budget: revision {b['revision']} ({b['phase']}), effective {b['effective_limits']}")
        n = view['native_tool_budget']
        if n:
            lines.append(f"Native Tool Budget (last parent observation): {n['phase']}; charged {n['charged']} / {n['max_tool_calls']}; remaining {n['remaining']}; blocked {n['blocked']}; accounting {n['accounting']}")
            lines.append('Native per-tool charged totals: ' + json.dumps(n['per_tool_charged'], sort_keys=True))
        elif view['native_tool_budget_error']:
            lines.append('Native Tool Budget: ' + view['native_tool_budget_error'])
        for c in view['budget_commands']:
            lines.append(f"Budget command {c['id']}: {c['status']} (host authoritative; worker observation untrusted)")
        t = view['telemetry']
        if t:
            lines += ['--- Live Telemetry (reported by the child; untrusted) ---',
                      f"Heartbeat Status: {t['status']}", f"Turns: {t['turns']} / {t['max_turns']}",
                      f"Tokens: {t['tokens']} / {t['max_total_tokens']}"]
            if t['reported_usage']:
                lines.append('Reported usage: ' + ', '.join(f'{k}={v if v is not None else "unknown"}' for k, v in t['reported_usage'].items()))
            lines += [f"Elapsed: {t['elapsed_seconds']}s / {t['timeout_seconds']}s",
                      f"Last Tool: {t['last_tool'] or 'none'}"]
            if t['recent_tools']:
                lines.append('Recent Tools: ' + ', '.join(t['recent_tools']))
            lines.append(f"Container Architecture: {t['container_arch']}")
            lines += t['warnings']
        if view['stderr_tail']:
            lines.append(f"--- Tail of {view['active_stage']['label']}/stderr.log (last 5 lines) ---")
            lines += view['stderr_tail']
        return lines

    def test_every_text_value_is_in_the_json_view(self):
        with self.patches():
            view, text_lines = self.view()
        self.assertEqual(view['schema'], 1)
        for line in self.rebuilt_lines(view):
            with self.subTest(line=line):
                self.assertIn(line, text_lines)
        self.assertEqual(view['telemetry']['warnings'][0][:9], 'WARNING: ')
        self.assertEqual(view['budget_commands'], [{'id': 'cmd-1', 'status': 'applied'}])
        self.assertEqual(len(view['stderr_tail']), 5)
        self.assertEqual(view['blocked'], {'reason': 'host-admission-busy', 'remedy': 'Wait for the lease.'})

    def test_unavailable_native_accounting_is_null_in_json_and_says_so_in_text(self):
        with self.patches(native=KeyError('per_tool')):
            view, text_lines = self.view()
        self.assertIsNone(view['native_tool_budget'])
        self.assertEqual(view['native_tool_budget_error'], 'accounting unavailable')
        self.assertIn('Native Tool Budget: accounting unavailable', text_lines)
        for line in self.rebuilt_lines(view):
            self.assertIn(line, text_lines)

    def test_docker_is_asked_once_and_the_text_line_is_built_from_the_view(self):
        with self.patches():
            with mock.patch.object(run_cleanup, 'labelled', return_value=['c1']) as labelled:
                view, text_lines = self.view()
        self.assertEqual(labelled.call_count, 2)  # one container count and one network count, asked once
        self.assertIn(f"Labelled Docker Resources: {view['labelled_resources']['containers']} container(s), "
                      f"{view['labelled_resources']['networks']} network(s) still exist for run run-x", text_lines)

    def test_heartbeat_age_is_observed_and_never_negative(self):
        with self.patches():
            view, _ = self.view()
            age = view['telemetry']['heartbeat_age_seconds']
            self.assertTrue(4 <= age <= 60, age)
            self.heartbeat['timestamp'] = time.time() + 3600
            view, _ = self.view()
            self.assertIsNone(view['telemetry']['heartbeat_age_seconds'])
            self.heartbeat['timestamp'] = 'soon'
            view, _ = self.view()
            self.assertIsNone(view['telemetry']['heartbeat_age_seconds'])


class PreflightDocumentTests(unittest.TestCase):
    """Criterion 4 for preflight: success and failed-process paths against the v4.11.0 field list.

    Source of the list: `git show v4.11.0:skill/scripts/pi_lab.py`, the dictionary built in preflight_only
    (run_dir, host, image, endpoint, network, key_source, process) plus stderr_tail, reason and remedy
    on a failed process. The list was checked once against that tag when this test was written."""

    V411 = {'run_dir', 'host', 'image', 'endpoint', 'network', 'key_source', 'process'}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.endpoint = {'base_url': 'http://127.0.0.1:9/v1', 'model': 'm', 'api_key_env': 'PI_API_KEY',
                         'context_window': 8192, 'max_tokens': 1024}

    def run_preflight(self, exit_code, stderr_text=''):
        import egress
        def stage(args_, image_id, runroot, workspace, label, operation, **kwargs):
            (runroot / label).mkdir(parents=True, exist_ok=True)
            (runroot / label / 'stderr.log').write_text(stderr_text)
            return {'exit_code': exit_code, 'cleanup_confirmed': True}
        args = lab.parser().parse_args(['preflight', '--endpoint', str(self.root / 'endpoint.json'),
                                        '--results-dir', str(self.root / 'results'), '--lock-file', str(self.root / 'lease')])
        out = io.StringIO()
        with mock.patch.object(lab, 'resolve_endpoint_path', return_value=self.root / 'endpoint.json'), \
                mock.patch.object(lab, 'load_endpoint', return_value=self.endpoint), \
                mock.patch.object(lab, 'endpoint_secret', return_value='synthetic-key'), \
                mock.patch.object(lab, 'require_host', return_value={'native_platform': 'linux/arm64'}), \
                mock.patch.object(egress, 'admit', return_value={'mode': 'bridge'}), \
                mock.patch.object(egress, 'begin', return_value=None), mock.patch.object(egress, 'finish', return_value=None), \
                mock.patch.object(lab, 'probe_image', return_value={'id': 'sha256:unit', 'reference': 'pi-agent:fixture', 'capabilities': {'pi': '0.87.1'}}), \
                mock.patch.object(lab, 'admit_image', return_value={'release': '0.87.1'}), \
                mock.patch.object(lab.pi_contract, 'model_configuration', return_value={}), \
                mock.patch.object(lab, 'run_stage', side_effect=stage), contextlib.redirect_stdout(out):
            code = lab.dispatch(args)
        return code, json.loads(out.getvalue())

    def test_success_path_has_the_v411_fields_and_schema(self):
        code, document = self.run_preflight(0)
        self.assertEqual(code, 0)
        self.assertEqual((document['schema'], document['document_type']), (1, 'preflight_report'))
        self.assertTrue(self.V411 <= set(document), set(document))

    def test_failed_process_path_keeps_the_v411_fields_and_adds_reason(self):
        code, document = self.run_preflight(1, 'PI_LAB_ERROR: HTTP 401 from /models: unauthorized\n')
        self.assertEqual(code, 2)
        self.assertEqual((document['schema'], document['document_type']), (1, 'preflight_report'))
        self.assertTrue(self.V411 <= set(document), set(document))
        self.assertEqual(document['reason'], 'endpoint-auth-failed')
        self.assertIn('HTTP 401', document['stderr_tail'])


class DoctorInferenceEnvTests(unittest.TestCase):
    def test_indexed_doctor_prints_schema_and_type_and_keeps_its_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            child = ChildEnvironment(root)
            code, out, err = child.run(['doctor', '--inference-env', 'nope', '--catalog-dir', str(root / 'catalog'),
                                        '--secrets-dir', str(root / 'secrets')])
            document = json.loads(out)
            self.assertEqual((document['schema'], document['document_type']), (1, 'doctor_report'))
            self.assertEqual((document['id'], document['state'], document['offline']), ('nope', 'blocked', True))
            self.assertIn('guidance', document)
            self.assertEqual(code, 2)


class IntervalFiniteTests(unittest.TestCase):
    def test_non_finite_and_non_positive_intervals_are_rejected(self):
        for value in ('inf', 'nan', '-inf', '0', '-1'):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    lab.parser().parse_args(['status', '--watch', '--interval', value])
        self.assertEqual(lab.parser().parse_args(['status', '--interval', '0.5']).interval, 0.5)



class WatchRunPathTests(unittest.TestCase):
    """A watch on a path that is not a run directory fails as run-not-found; a directory without a summary is still watched.

    time.sleep is mocked; a watch that never ends stops after five polls with an AssertionError."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def polls(self, on_poll=None):
        count = {'n': 0}
        def sleep(seconds):
            count['n'] += 1
            if count['n'] > 5:
                raise AssertionError('the watch never ended')
            if on_poll:
                on_poll(count['n'])
        return mock.patch.object(lab.time, 'sleep', side_effect=sleep), count

    def test_watch_on_a_missing_path_fails_at_the_first_poll(self):
        args = lab.parser().parse_args(['status', '--run', str(self.root / 'missing'), '--watch', '--interval', '0.01'])
        patch, count = self.polls()
        with patch, self.assertRaises(lab.LabError) as caught:
            lab.cmd_status(args)
        self.assertEqual(caught.exception.reason, 'run-not-found')
        self.assertEqual(count['n'], 0)

    def test_json_watch_on_a_missing_path_is_one_failure_object(self):
        patch, count = self.polls()
        out, err = io.StringIO(), io.StringIO()
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.cli(['status', '--run', str(self.root / 'missing'), '--watch', '--format', 'json', '--interval', '0.01'])
        self.assertEqual((code, out.getvalue(), count['n']), (2, '', 0))
        failure = json.loads(err.getvalue())
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual((failure['reason'], failure['exit_code']), ('run-not-found', 2))

    def test_directory_removed_while_watched_fails_with_run_not_found(self):
        run = sealed_run(self.root, sealed=False)
        patch, count = self.polls(on_poll=lambda n: shutil.rmtree(run, ignore_errors=True))
        args = lab.parser().parse_args(['status', '--run', str(run), '--watch', '--interval', '0.01'])
        with patch, contextlib.redirect_stdout(io.StringIO()), self.assertRaises(lab.LabError) as caught:
            lab.cmd_status(args)
        self.assertEqual(caught.exception.reason, 'run-not-found')
        self.assertEqual(count['n'], 1)

    def test_existing_directory_without_a_summary_is_still_watched(self):
        run = self.root / 'starting'
        run.mkdir()
        def seal(n):
            if n == 2:
                (run / 'summary.json').write_text(json.dumps({'status': 'PASS', 'sealed': True, 'exit_code': 0}))
        patch, count = self.polls(on_poll=seal)
        args = lab.parser().parse_args(['status', '--run', str(run), '--watch', '--interval', '0.01'])
        with patch, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(lab.cmd_status(args), 0)
        self.assertEqual(count['n'], 2)

    def test_plain_status_on_a_missing_path_is_blocked_with_exit_code_2(self):
        # It used to print UNKNOWN and exit 0, which a program cannot tell from a run it has not seen yet.
        args = lab.parser().parse_args(['status', '--run', str(self.root / 'missing')])
        with mock.patch.object(lab.time, 'sleep', side_effect=AssertionError('no polling without --watch')), \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(lab.LabError) as caught:
            lab.cmd_status(args)
        self.assertEqual((caught.exception.reason, out.getvalue()), ('run-not-found', ''))
        for argv, fmt in ((['status', '--run', str(self.root / 'missing')], 'text'),
                          (['status', '--run', str(self.root / 'missing'), '--format', 'json'], 'json')):
            with self.subTest(format=fmt):
                err = io.StringIO()
                with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(err):
                    self.assertEqual(lab.cli(argv), 2)
                self.assertEqual(out.getvalue(), '')
                if fmt == 'json':
                    self.assertEqual((json.loads(err.getvalue())['reason'], json.loads(err.getvalue())['exit_code']),
                                     ('run-not-found', 2))
                else:
                    self.assertIn('BLOCKED [run-not-found]', err.getvalue())

    def test_a_directory_that_has_no_summary_yet_is_still_shown(self):
        run = self.root / 'starting'
        run.mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(lab.cmd_status(lab.parser().parse_args(['status', '--run', str(run)])), 0)
        self.assertIn('Overall Status: UNKNOWN', out.getvalue())


if __name__ == '__main__':
    unittest.main()
