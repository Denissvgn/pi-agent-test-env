"""`delegate`: one command line from task to checked change, report and patch.

The suite runs for real, with synthetic stages (no Docker, model or network): `run_suite` is the real one wrapped in
the stubs of test_results, and the agent stage writes the change that a model would. HOME, XDG and PI_LAB_* point into
a temporary directory in every test."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pi_lab as lab
import run_changes
from runs_fixture import isolate
from test_results import mocked_suite

FIELDS = ['schema', 'outcome', 'exit_code', 'run', 'report', 'patch', 'changed_paths', 'checks']
READY = {'state': 'ready'}


def tree(root):
    """Kind, mode, content and modification time of everything below root, no link followed."""
    rows = {}
    for base, dirs, files in os.walk(root):
        for path in [Path(base), *(Path(base) / name for name in dirs + files)]:
            info = path.lstat()
            body = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
            rows[str(path)] = (info.st_mode, body, info.st_mtime_ns)
    return rows


def edit(workspace):
    (workspace / 'code.py').write_text('print("changed")\n')
    (workspace / 'new.txt').write_text('added\n')


class Base(unittest.TestCase):
    def setUp(self):
        self.top = isolate(self)
        self.project = self.top / 'project'
        (self.project / 'tests').mkdir(parents=True)
        (self.project / 'code.py').write_text('print("original")\n')
        (self.project / 'tests/test_code.py').write_text('pass\n')
        self.results = self.top / 'results'
        self.runs = []

    def environment(self, state=READY, stack=None, **patches):
        """The saved environment, the image and the run stages as a host without a model would have them."""
        if stack is None:
            stack = contextlib.ExitStack()
            self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(lab.lab_env, 'evaluate', return_value=state))
        stack.enter_context(mock.patch.object(lab, 'inspect_image', return_value=None))
        stack.enter_context(mock.patch.object(lab, 'resolve_endpoint_path', return_value=self.top / 'endpoint.json'))
        real = lab.run_suite
        check_exit = patches.get('check_exit', 0)
        change = patches.get('change', edit)

        def stage(args, image, run, workspace, label, operation, **kw):
            (run / label).mkdir()
            if label.startswith('agent'):
                change(workspace)
            result = {'exit_code': check_exit if label.startswith('check') else 0, 'cleanup_confirmed': True}
            if label == 'agent-2-reviewer' and 'reviewer_evidence' in patches:
                result['evidence'] = patches['reviewer_evidence']
            return result

        def suite(args, **options):
            self.runs.append(args)
            with contextlib.ExitStack() as inner:
                mocked_suite(inner)
                inner.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
                if patches.get('blocked'):
                    inner.enter_context(mock.patch.object(lab, 'require_host',
                                                          side_effect=lab.LabError('synthetic', 'docker-unavailable')))
                inner.enter_context(contextlib.redirect_stderr(io.StringIO()))
                return real(args, **options)
        self.suite = stack.enter_context(mock.patch.object(lab, 'run_suite', side_effect=suite))

    def cli(self, *argv, project=None, task=('--task', 'Change code.py.'), results=True):
        out, err = io.StringIO(), io.StringIO()
        command = ['delegate', '--project', str(project or self.project), *task]
        if results:
            command += ['--results-dir', str(self.results)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(lab.OUTPUT):
            try:
                code = lab.cli([*command, *argv])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def document(self, *argv, **options):
        code, out, err = self.cli('--format', 'json', *argv, **options)
        return code, json.loads(out), err


class RunTests(Base):
    def test_a_passing_run_prints_the_document_and_leaves_report_and_patch(self):
        self.environment()
        before = tree(self.project)
        code, document, err = self.document('--check', 'python3 -c pass')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(list(document), FIELDS)
        run = Path(document['run'])
        self.assertEqual(run.parent, self.results.resolve())
        self.assertEqual((document['schema'], document['outcome'], document['exit_code']), (1, 'PASS', 0))
        self.assertEqual((document['report'], document['patch']), (str(run / 'report.md'), str(run / 'changes.patch')))
        self.assertEqual(document['changed_paths'], ['code.py', 'new.txt'])
        self.assertEqual(document['checks'], [{'name': 'acceptance', 'result': 'pass', 'exit_code': 0}])
        self.assertIn('# Run report: `PASS`', (run / 'report.md').read_text())
        patch = (run / 'changes.patch').read_text()
        self.assertIn('+print("changed")', patch)
        self.assertIn('new file mode', patch)
        # Without --apply the project is exactly as it was.
        self.assertEqual(tree(self.project), before)
        self.suite.assert_called_once()

    def test_the_report_leaves_the_text_of_the_agents_out(self):
        self.environment()
        _, document, _ = self.document('--check', 'python3 -c pass')
        self.assertIn('left out of this report', Path(document['report']).read_text())

    def test_a_cut_reviewer_is_visible_with_a_passing_check(self):
        self.environment(reviewer_evidence={
            'agent_invocation_verified': False, 'completion_verified': False, 'errors': [],
            'unsuccessful_messages': ['length'], 'requested_reply_cap': 1024, 'length_stop_output_tokens': [1024],
            'final_text': 'synthetic partial reply',
        })
        code, document, err = self.document('--check', 'python3 -c pass')
        self.assertEqual((code, document['outcome'], err), (1, 'FAIL', ''))
        self.assertEqual(document['checks'], [{'name': 'acceptance', 'result': 'pass', 'exit_code': 0}])
        row, = document['reply_diagnostics']
        self.assertEqual(row['stage'], 'agent-2-reviewer')
        self.assertIn('env save --max-tokens', row['remedy'])
        report = Path(document['report']).read_text()
        self.assertIn('The provider cut a reply', report)
        self.assertNotIn('synthetic partial reply', report)

    def test_a_failing_run_exits_1_and_apply_writes_nothing(self):
        self.environment(check_exit=1)
        before = tree(self.project)
        code, document, err = self.document('--check', 'python3 -c pass', '--apply')
        self.assertEqual((code, document['outcome'], document['exit_code']), (1, 'FAIL', 1))
        self.assertEqual(document['checks'], [{'name': 'acceptance', 'result': 'fail', 'exit_code': 1}])
        self.assertTrue(Path(document['report']).is_file())
        self.assertTrue(Path(document['patch']).is_file())
        self.assertEqual(tree(self.project), before)
        self.assertFalse((Path(document['run']) / 'apply.json').exists())

    def test_apply_after_a_pass_changes_the_project_through_apply(self):
        self.environment()
        with mock.patch.object(run_changes, 'apply_run', wraps=run_changes.apply_run) as apply_run:
            code, document, err = self.document('--check', 'python3 -c pass', '--apply')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual((self.project / 'code.py').read_text(), 'print("changed")\n')
        self.assertEqual((self.project / 'new.txt').read_text(), 'added\n')
        record = json.loads((Path(document['run']) / 'apply.json').read_text())
        self.assertEqual(record['status'], 'APPLIED')
        apply_run.assert_called_once()
        self.assertIs(apply_run.call_args.args[1].allow_failed, False)

    def test_a_refusal_of_apply_holds(self):
        self.environment()
        refusal = lab.LabError('synthetic refusal', 'project-changed')
        with mock.patch.object(run_changes, 'apply_run', side_effect=refusal):
            code, document, err = self.document('--check', 'python3 -c pass', '--apply')
        self.assertEqual((code, document['outcome'], document['exit_code']), (2, 'PASS', 2))
        self.assertEqual(list(document), FIELDS)
        self.assertEqual(json.loads(err)['reason'], 'project-changed')
        self.assertEqual((self.project / 'code.py').read_text(), 'print("original")\n')

    def test_the_real_refusal_of_a_project_that_changed_stops_before_anything_is_written(self):
        def change_both(workspace):
            edit(workspace)
            (self.project / 'code.py').write_text('print("someone else")\n')
        self.environment(change=change_both)
        code, document, err = self.document('--check', 'python3 -c pass', '--apply')
        self.assertEqual((code, json.loads(err)['reason']), (2, 'project-changed'))
        self.assertEqual((self.project / 'code.py').read_text(), 'print("someone else")\n')
        self.assertFalse((self.project / 'new.txt').exists())
        self.assertEqual(list(document), FIELDS)

    def changed_during_the_run(self, workspace):
        edit(workspace)
        (self.project / 'code.py').write_text('print("someone else")\n')

    def test_a_project_that_changed_during_the_run_keeps_the_exit_code_of_the_run(self):
        for check_exit, outcome in ((0, 'PASS'), (1, 'FAIL')):
            with self.subTest(outcome=outcome), contextlib.ExitStack() as stack:
                self.environment(stack=stack, change=self.changed_during_the_run, check_exit=check_exit)
                shutil.rmtree(self.results, ignore_errors=True)
                (self.project / 'code.py').write_text('print("original")\n')
                code, document, err = self.document('--check', 'python3 -c pass')
                self.assertEqual((code, document['outcome'], document['exit_code']), (check_exit, outcome, check_exit))
                self.assertEqual((document['patch'], document['changed_paths']), (None, []))
                self.assertTrue(Path(document['report']).is_file())
                self.assertFalse((Path(document['run']) / 'changes.patch').exists())
                failure = json.loads(err)
                self.assertEqual(failure['reason'], 'project-changed')
                self.assertTrue(failure['remedy'])
                # The object says what the process does: the status and the exit code of the run.
                self.assertEqual((failure['status'], failure['exit_code']), (outcome, check_exit))
                self.assertEqual((self.project / 'code.py').read_text(), 'print("someone else")\n')
                self.assertFalse((self.project / 'new.txt').exists())

    def test_a_run_that_was_blocked_has_a_report_and_no_patch(self):
        self.environment(blocked=True)
        code, document, _ = self.document('--check', 'python3 -c pass', '--apply')
        self.assertEqual((code, document['outcome'], document['exit_code']), (2, 'BLOCKED', 2))
        self.assertIsNone(document['patch'])
        self.assertEqual(document['changed_paths'], [])
        self.assertTrue(Path(document['report']).is_file())

    def test_text_output_names_the_outcome_and_the_files(self):
        self.environment()
        code, out, err = self.cli('--check', 'python3 -c pass')
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], 'Outcome: PASS (exit code 0)')
        self.assertEqual([line.split(':')[0] for line in lines], ['Outcome', 'Run', 'Report', 'Patch', 'Changed paths'])
        self.assertEqual(lines[-1], 'Changed paths: 2')

    def test_no_reviewer_leaves_one_agent(self):
        self.environment()
        _, document, _ = self.document('--check', 'python3 -c pass', '--no-reviewer')
        plan = json.loads((Path(document['run']) / 'plan.json').read_text())
        self.assertEqual([agent['name'] for agent in plan['agents']], ['implementer'])

    def test_the_defaults_of_the_environment_reach_the_run(self):
        self.environment()
        with mock.patch.dict(os.environ, {'PI_LAB_NETWORK': 'none', 'PI_LAB_IMAGE': 'example:one'}):
            code, document, _ = self.document('--check', 'python3 -c pass')
        self.assertEqual(code, 0)
        (run_args,) = self.runs
        self.assertEqual((run_args.network, run_args.image), ('none', 'example:one'))
        self.assertEqual(run_args._cli_defaults['command'], 'delegate')
        lab.inspect_image.assert_called_once_with('example:one')

    def test_a_refused_default_keeps_the_document(self):
        self.environment()
        with mock.patch.dict(os.environ, {'PI_LAB_PLATFORM': 'plan9/mips'}):
            code, out, err = self.cli('--format', 'json', '--check', 'python3 -c pass')
        self.assertEqual(code, 2)
        document = json.loads(out)
        self.assertEqual((list(document), document['exit_code']), (FIELDS, 2))
        self.assertEqual(json.loads(err)['reason'], 'invalid-defaults')
        self.suite.assert_not_called()


class UsageTests(Base):
    """A usage error under --format json prints the delegate document, as every failure of the command does."""

    def real(self, *argv):
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
        return subprocess.run([sys.executable, str(ROOT / 'scripts/pi_lab.py'), *argv], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=60)

    def test_each_usage_error_prints_one_document_and_the_reason_on_stderr(self):
        project = ['--project', str(self.project)]
        cases = {'no task': project, 'two tasks': [*project, '--task', 'a', '--task-file', 'b'],
                 'unknown option': [*project, '--task', 'a', '--bogus'], 'bad choice': [*project, '--task', 'a', '--profile', 'nope']}
        for name, argv in cases.items():
            with self.subTest(name):
                done = self.real('delegate', '--format', 'json', *argv)
                self.assertEqual(done.returncode, 2, done.stderr)
                document = json.loads(done.stdout)
                self.assertEqual((list(document), document['outcome'], document['exit_code']), (FIELDS, 'BLOCKED', 2))
                self.assertEqual((document['run'], document['report'], document['patch'], document['changed_paths'],
                                  document['checks']), (None, None, None, [], []))
                failure = json.loads(done.stderr)
                self.assertEqual((failure['reason'], failure['exit_code']), ('invalid-arguments', 2))

    def test_the_text_format_keeps_the_usage_text_and_prints_nothing_on_stdout(self):
        done = self.real('delegate', '--project', str(self.project))
        self.assertEqual((done.returncode, done.stdout), (2, ''))
        self.assertIn('usage:', done.stderr)

    def test_other_commands_keep_their_usage_errors(self):
        done = self.real('run', '--format', 'json', '--bogus')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(json.loads(done.stdout)['document_type'], 'run_result')
        done = self.real('diff', '--format', 'json', '--bogus')
        self.assertEqual((done.returncode, done.stdout), (2, ''))
        self.assertEqual(json.loads(done.stderr)['reason'], 'invalid-arguments')


class RefusalTests(Base):
    """Each refusal comes before a run directory exists."""

    def nothing_made(self):
        self.assertFalse(self.results.exists())
        self.suite.assert_not_called()

    def test_without_a_ready_environment_it_exits_with_the_code_of_env_status(self):
        for state, code in (('no-environment', 10), ('needs-confirmation', 11), ('broken', 12)):
            with self.subTest(state=state), contextlib.ExitStack() as stack:
                self.environment({'state': state, 'next': 'Set it up.', 'reason': 'x-reason'}, stack=stack)
                got, document, err = self.document('--check', 'python3 -c pass')
                self.assertEqual((got, document['exit_code'], document['outcome']), (code, code, 'BLOCKED'))
                self.assertEqual(list(document), FIELDS)
                self.assertEqual(json.loads(err)['status'], 'BLOCKED')
                self.nothing_made()

    def test_the_exit_code_is_the_one_that_env_status_returns(self):
        # No saved environment and a saved one that was never confirmed, judged by the real evaluate.
        for saved, code in ((None, 10), (({'model': 'm', 'base_url': 'http://example.invalid/v1'}, {}), 11)):
            with self.subTest(saved=saved), contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(lab.lab_env, 'load_saved', return_value=saved))
                stack.enter_context(mock.patch.object(lab, 'inspect_image'))
                stack.enter_context(mock.patch.object(lab, 'run_suite'))
                got, _, _ = self.cli('--session', 'delegate-test', '--check', 'python3 -c pass')
                status = io.StringIO()
                with contextlib.redirect_stdout(status), mock.patch.dict(lab.OUTPUT):
                    expected = lab.cli(['env', 'status', '--session', 'delegate-test'])
                self.assertEqual((got, expected), (code, code))
                self.assertFalse(self.results.exists())
                lab.run_suite.assert_not_called()

    def test_the_real_command_line_exits_10_without_a_saved_environment(self):
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PI_LAB_SESSION': 'delegate-test'}
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/pi_lab.py'), 'delegate', '--project', str(self.project),
                               '--task', 'Change code.py.', '--results-dir', str(self.results), '--format', 'json'],
                              capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 10, done.stderr)
        document = json.loads(done.stdout)
        self.assertEqual((list(document), document['outcome'], document['exit_code']), (FIELDS, 'BLOCKED', 10))
        self.assertEqual(json.loads(done.stderr)['reason'], 'environment-no-environment')
        self.assertFalse(self.results.exists())

    def test_a_confirmed_environment_whose_health_check_fails_exits_12(self):
        endpoint = {'model': 'm', 'base_url': 'http://example.invalid/v1'}
        down = lab.lab_env.EnvError('the server does not answer', 'broken', 'endpoint-unreachable')
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(lab.lab_env, 'load_saved', return_value=(endpoint, {})))
            stack.enter_context(mock.patch.object(lab.lab_env, 'read_session', return_value={
                'confirmed_fingerprint': lab.lab_env.fingerprint_of(endpoint)}))
            health = stack.enter_context(mock.patch.object(lab.lab_env, 'health_check', side_effect=down))
            stack.enter_context(mock.patch.object(lab, 'inspect_image'))
            suite = stack.enter_context(mock.patch.object(lab, 'run_suite'))
            code, document, err = self.document('--session', 'delegate-test', '--check', 'python3 -c pass')
        self.assertEqual((code, document['exit_code'], document['outcome']), (12, 12, 'BLOCKED'))
        health.assert_called_once()  # the live check is asked for, as `env status` asks for it
        suite.assert_not_called()
        self.assertFalse(self.results.exists())
        self.assertEqual(json.loads(err)['reason'], 'endpoint-unreachable')

    def test_without_a_session_the_environment_is_not_ready(self):
        with mock.patch.object(lab, 'run_suite') as suite:
            code, document, err = self.document('--check', 'python3 -c pass')
        self.assertEqual((code, document['exit_code']), (2, 2))
        self.assertEqual(json.loads(err)['reason'], 'missing-session')
        suite.assert_not_called()
        self.assertFalse(self.results.exists())

    def test_a_project_without_a_check_exits_2_before_anything_else(self):
        generic = self.top / 'generic'
        generic.mkdir()
        (generic / 'main.c').write_text('int main(void) { return 0; }\n')
        self.environment()
        evaluate = lab.lab_env.evaluate
        for argv in ((), ('--format', 'json')):
            with self.subTest(argv=argv):
                code, out, err = self.cli(*argv, project=generic)
                self.assertEqual(code, 2)
                self.assertIn('check-required', err)
                if argv:
                    self.assertEqual(json.loads(out)['exit_code'], 2)
                self.nothing_made()
                evaluate.assert_not_called()
        self.assertEqual(sorted(path.name for path in generic.iterdir()), ['main.c'])
        # The same project with a check is accepted.
        self.assertEqual(self.cli('--check', 'sh run-tests', project=generic)[0], 0)

    def test_a_python_project_without_tests_has_no_default_check(self):
        (self.project / 'tests/test_code.py').unlink()
        (self.project / 'tests').rmdir()
        self.environment()
        code, _, err = self.cli()
        self.assertEqual(code, 2)
        self.assertIn('check-required', err)
        self.nothing_made()

    def test_a_missing_image_stops_before_the_run_directory(self):
        self.environment()
        missing = lab.LabError('Image not present locally: x', 'image-missing')
        with mock.patch.object(lab, 'inspect_image', side_effect=missing):
            code, document, err = self.document('--check', 'python3 -c pass')
        self.assertEqual((code, document['exit_code'], json.loads(err)['reason']), (2, 2, 'image-missing'))
        self.nothing_made()

    def test_results_inside_the_project_are_refused(self):
        self.environment()
        code, _, err = self.cli('--check', 'python3 -c pass', '--results-dir', str(self.project / 'results'), results=False)
        self.assertEqual(code, 2)
        self.assertIn('evidence_destination_unavailable', err)
        self.assertEqual(sorted(path.name for path in self.project.iterdir()), ['code.py', 'tests'])
        self.suite.assert_not_called()

    def test_the_project_must_be_a_directory(self):
        self.environment()
        code, _, err = self.cli('--check', 'python3 -c pass', project=self.top / 'missing')
        self.assertEqual(code, 2)
        self.assertIn('project-invalid', err)


class PlanTests(Base):
    def test_the_plan_is_in_the_run_directory_and_passes_validate_plan(self):
        self.environment()
        before = tree(self.project)
        _, document, _ = self.document('--check', 'python3 -c pass', '--protect', 'code.py')
        plan = Path(document['run']) / 'plan.json'
        self.assertTrue(plan.is_file())
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), mock.patch.dict(lab.OUTPUT):
            code = lab.cli(['validate-plan', '--plan', str(plan)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['valid'], True)
        content = json.loads(plan.read_text())
        self.assertEqual([check['argv'] for check in content['checks']], [['python3', '-c', 'pass']])
        self.assertIn('Change code.py.', content['agents'][0]['prompt'])
        self.assertEqual(content['protected_paths'], ['tests', 'code.py'])
        # The plan is nowhere else: not in the project, and no plan file next to the runs.
        self.assertEqual(tree(self.project), before)
        self.assertEqual([path.name for path in self.results.iterdir() if path.name != 'latest'], [Path(document['run']).name])

    def test_a_task_file_inside_the_project_is_protected(self):
        self.environment()
        (self.project / 'TASK.md').write_text('Change code.py.\n')
        _, document, _ = self.document('--check', 'python3 -c pass', task=('--task-file', str(self.project / 'TASK.md')))
        plan = json.loads((Path(document['run']) / 'plan.json').read_text())
        self.assertIn('TASK.md', plan['protected_paths'])


if __name__ == '__main__':
    unittest.main()
