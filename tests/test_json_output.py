"""Machine-readable output: status views, failure objects on stderr, documents on stdout, watch and terminal rules.

Child processes run pi_lab.py with an empty PATH (no Docker) and a private HOME; the stage functions of
the in-process checks are replaced with synthetic results. No container, model or real time beyond a second.
"""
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

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab
import reasons

# The field names of the documents in tag v4.11.0 (skill/scripts/pi_lab.py at that tag). The new
# output must keep every one of them with the same meaning.
V411_RECEIPT_FIELDS = {'id', 'reference', 'platform', 'repo_digests', 'created', 'capabilities', 'release_contract',
                       'action', 'alias', 'host', 'package_list_sha256'}
V411_DOCTOR_FIELDS = {'status', 'checks', 'scope', 'next_steps'}
V411_PREFLIGHT_FIELDS = {'run_dir', 'host', 'image', 'endpoint', 'network', 'key_source', 'process'}
V411_RUN_RESULT_FIELDS = {'schema', 'document_type', 'run_id', 'attempt_id', 'experiment_id', 'trial_id',
                          'attempt_index', 'retry_of_attempt_id', 'status', 'started_at', 'run_dir', 'workspace',
                          'infrastructure', 'invocation', 'termination', 'scoring', 'task_result', 'assistance',
                          'protected_inputs', 'changes', 'agents', 'checks', 'sealed'}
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
        self.assertEqual(failure['remedy'], reasons.remedy('invalid-plan'))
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
                self.assertEqual(lab.cli(['status', '--format', 'json']), 70)
        failure = json.loads(err.getvalue())
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual(failure['status'], 'INTERNAL')
        self.assertEqual(failure['reason'], reasons.INTERNAL_ERROR)
        self.assertEqual(failure['message'], 'RuntimeError: first line second line')
        self.assertEqual(failure['exit_code'], 70)

    def test_snapshot_and_include_lines_stay_off_stderr_in_json(self):
        report = {'classes': {}, 'links_copied': 0, 'included': [], 'refused': [], 'matched': set()}
        with contextlib.redirect_stderr(io.StringIO()) as text:
            lab.report_copy({'copied': 0}, report, ['unmatched.env'])
        self.assertIn('Snapshot: skipped 0 paths', text.getvalue())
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
                   'capabilities': {'pi': '0.87.1', 'package_list_sha256': 'abc'}}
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


if __name__ == '__main__':
    unittest.main()
