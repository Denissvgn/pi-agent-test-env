"""Snapshot follow-ups: protected content behind links, --include below a restored directory,
the copy report of every caller, and a project path that cannot be read."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import pi_lab as lab
import reasons
import workspace_patch
from test_snapshot_links_includes import SENTINEL, listing, run_project, write

AGENT = {'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}


def plan_of(*protected, checks=None):
    return {'schema': 1, 'agents': [AGENT], 'checks': checks or [{'name': 'oracle', 'argv': ['true']}],
            'protected_paths': list(protected)}


def linked_project(project):
    write(project / 'shared' / 'expected.txt', 'expected')
    write(project / 'shared' / 'other.txt', 'other')
    write(project / 'tests' / 'test_a.py', 'pass')
    os.symlink('../shared/expected.txt', project / 'tests' / 'expected.txt')


def rewrite_shared(workspace):
    (workspace / 'shared' / 'expected.txt').write_text('tampered')


class ProtectedLinkTests(unittest.TestCase):
    def run_linked(self, *protected, mutate=None):
        return run_project(linked_project, plan=plan_of(*protected), mutate=mutate)

    def test_a_link_that_is_the_protected_path_protects_the_file_it_names(self):
        seen = self.run_linked('tests/expected.txt', mutate=rewrite_shared)
        self.assertEqual(seen['summary']['protected_inputs']['status'], 'changed')
        self.assertNotEqual(seen['result']['status'], 'PASS')

    def test_a_link_inside_a_protected_directory_protects_the_file_it_names(self):
        seen = self.run_linked('tests', mutate=rewrite_shared)
        self.assertEqual(seen['summary']['protected_inputs']['status'], 'changed')
        self.assertNotEqual(seen['result']['status'], 'PASS')

    def test_a_link_the_agent_repoints_or_adds_is_a_change(self):
        def repoint(workspace):
            (workspace / 'tests' / 'expected.txt').unlink()
            os.symlink('../shared/other.txt', workspace / 'tests' / 'expected.txt')

        def add(workspace):
            os.symlink('../shared/other.txt', workspace / 'tests' / 'extra.txt')
        for name, mutate in (('repoint', repoint), ('add', add)):
            with self.subTest(name=name):
                seen = self.run_linked('tests', mutate=mutate)
                self.assertEqual(seen['summary']['protected_inputs']['status'], 'changed')

    def test_an_untouched_run_passes_and_the_record_names_the_added_target(self):
        seen = self.run_linked('tests')
        self.assertEqual(seen['summary']['protected_inputs']['status'], 'unchanged')
        self.assertEqual(seen['summary']['protected_inputs']['link_targets'],
                         [{'path': 'shared/expected.txt', 'link': 'tests/expected.txt'}])
        self.assertEqual(seen['result']['protected_inputs']['link_targets'][0]['path'], 'shared/expected.txt')

    def test_a_project_without_links_records_no_target_and_keeps_its_plan(self):
        seen = run_project(lambda p: write(p / 'tests' / 'a.py'), plan=plan_of('tests'))
        self.assertEqual(seen['summary']['protected_inputs']['status'], 'unchanged')
        self.assertEqual(seen['summary']['protected_inputs'].get('link_targets', []), [])

    def test_the_acceptance_copy_of_a_check_guards_the_target_too(self):
        written = []

        def stage(args, image, run, workspace, label, operation, **kw):
            (run / label).mkdir(exist_ok=True)
            if label.startswith('check') and (workspace / 'shared' / 'expected.txt').exists():
                (workspace / 'shared' / 'expected.txt').write_text('tampered by a check')
                written.append(label)
            return {'exit_code': 0, 'cleanup_confirmed': True}
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            from test_results import fixture, mocked_suite
            top = Path(td)
            args = fixture(top)
            linked_project(top / 'project')
            args.include, args.exclude = [], []
            lab.save(Path(args.plan), plan_of('tests'))
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            lab.run_suite(args)
            run = (top / 'results' / 'latest').resolve()
            record = lab.controls.read(run / 'summary.json')
        self.assertTrue(written)
        self.assertEqual(record['checks'][0]['scorer']['reason'], 'acceptance_inputs_changed')

    def test_a_patch_to_the_target_of_a_protected_link_is_refused(self):
        import stage_control
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            runroot, workspace = top / 'run', top / 'run' / 'workspace'
            workspace.mkdir(parents=True)
            linked_project(workspace)
            lab.save(runroot / 'plan.json', plan_of('tests'))
            added = lab.protected_link_targets(workspace, ['tests'])
            lab.save(runroot / 'protected-links.json', {'schema': 1, 'added': added})
            self.assertEqual(lab.effective_protected(runroot, ['tests']), ['tests', 'shared/expected.txt'])
            (top / 'control').mkdir(); (top / 'state').mkdir()
            # The stage descriptor, which the stopped-writer patch reads, carries the same set.
            desc = stage_control.create(runroot, workspace, 'agent', 'agent', None, top / 'control', top / 'state',
                                        '11111111-1111-4111-8111-111111111111', 'c')
        self.assertEqual(desc['protected_paths'], ['tests', 'shared/expected.txt'])
        with self.assertRaises(workspace_patch.PatchError):
            workspace_patch.check_target('shared/expected.txt', desc['protected_paths'])
        workspace_patch.check_target('shared/other.txt', desc['protected_paths'])

    def test_link_targets_follow_a_chain_a_directory_and_ignore_what_the_container_cannot_reach(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'real' / 'data.txt'); write(top / 'solo.txt')
            os.symlink('../real/data.txt', top / 'tests_link')
            (top / 'tests').mkdir()
            os.symlink('../hop', top / 'tests' / 'a')            # a -> hop -> solo.txt
            os.symlink('solo.txt', top / 'hop')
            os.symlink('/etc/hosts', top / 'tests' / 'abs')       # Absolute: nothing the agent can write
            os.symlink('../../outside', top / 'tests' / 'up')     # Above the workspace
            os.symlink('real', top / 'dirlink')                   # A protected path below a directory link
            found = lab.protected_link_targets(top, ['tests', 'dirlink/data.txt'])
        self.assertEqual({row['path'] for row in found}, {'hop', 'solo.txt', 'real/data.txt'})


class LinkTargetLimitTests(unittest.TestCase):
    def many(self, top, count):
        write(top / 'files' / 'target.txt')
        for number in range(count):
            write(top / 'files' / f'f{number}.txt')
            (top / 'tests').mkdir(exist_ok=True)
            os.symlink(f'../files/f{number}.txt', top / 'tests' / f'l{number}')

    def test_up_to_the_limit_it_runs_and_one_above_it_stops_with_a_reason(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(lab, 'MAX_PROTECTED_LINK_TARGETS', 3):
            top = Path(td)
            self.many(top, 3)
            self.assertEqual(len(lab.protected_link_targets(top, ['tests'])), 3)
            os.symlink('../files/target.txt', top / 'tests' / 'l3')
            with self.assertRaises(lab.LabError) as stopped:
                lab.protected_link_targets(top, ['tests'])
        self.assertEqual(stopped.exception.reason, 'too-many-links')
        self.assertEqual(reasons.attribution('too-many-links'), 'configuration')
        self.assertIn('protect fewer paths', str(stopped.exception))

    def test_a_directory_full_of_links_is_not_read_far_past_the_limit(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(lab, 'MAX_PROTECTED_LINK_TARGETS', 3):
            top = Path(td)
            self.many(top, 200)
            real, reads = os.readlink, []

            def counting(path, *a, **k):
                reads.append(path)
                return real(path, *a, **k)
            with mock.patch.object(lab.os, 'readlink', side_effect=counting), self.assertRaises(lab.LabError):
                lab.protected_link_targets(top, ['tests'])
        self.assertLessEqual(len(reads), 4)

    def test_a_run_with_more_targets_than_the_limit_starts_no_agent(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            from test_results import fixture, mocked_suite
            top = Path(td)
            args = fixture(top)
            self.many(top / 'project', 4)
            lab.save(Path(args.plan), plan_of('tests'))
            args.include, args.exclude = [], []
            stack.enter_context(mock.patch.object(lab, 'MAX_PROTECTED_LINK_TARGETS', 3))
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=AssertionError('a stage started')))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            code = lab.run_suite(args)
            record = lab.controls.read((top / 'results' / 'latest').resolve() / 'summary.json')
        self.assertEqual(code, 2)
        self.assertEqual(record['infrastructure']['reason'], 'too-many-links')
        self.assertEqual(record['agents'], [])


class IncludeBelowRestoredDirectoryTests(unittest.TestCase):
    def copy(self, include):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            for name in ('.env.d/id_github', '.env.d/ID_Other', '.env.d/sub/id_rsa', '.env.d/sub/deep/x.pem', '.env.d/sub/k.key'):
                write(top / 'src' / name, SENTINEL)
            write(top / 'src' / '.env.d' / 'ok.txt', 'fine')
            write(top / 'src' / '.env.d' / 'sub' / 'ok2.txt', 'fine')
            report = {}
            result = lab.snapshot(top / 'src', top / 'dst', [], 5, include=include, report=report)
            found = listing(top / 'dst')
            return found, result, report

    def test_names_that_are_never_restored_stay_out_of_a_restored_directory(self):
        for include in (['.env.*'], ['.env.d'], ['.env.d', '.env.d/sub']):
            with self.subTest(include=include):
                found, result, report = self.copy(include)
                self.assertEqual(sorted(found), ['.env.d', '.env.d/ok.txt', '.env.d/sub', '.env.d/sub/deep', '.env.d/sub/ok2.txt'])
                for name in ('.env.d/id_github', '.env.d/ID_Other', '.env.d/sub/id_rsa', '.env.d/sub/deep/x.pem', '.env.d/sub/k.key'):
                    self.assertIn(name, result['skipped'])
                # A name no pattern of the default list skips is refused by the rule, and recorded as such.
                self.assertEqual(sorted(report['refused']), ['.env.d/ID_Other', '.env.d/id_github'])


class CopyReportOfEveryCallerTests(unittest.TestCase):
    def project(self, top):
        write(top / 'main.py', 'print(1)'); write(top / '.env.example', 'KEY='); write(top / 'k.pem', SENTINEL)

    def test_a_compiled_application_run_prints_and_records_what_a_plain_run_does(self):
        import application_dispatch

        class Stop(Exception):
            pass
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            self.project(top / 'project')
            args = types.SimpleNamespace(_compiled_application={'plan': {}, 'manifest': {}, 'root': str(top)},
                                         _application_authority=None, project=str(top / 'project'), exclude=[],
                                         include=['.env.example', '*.pem', 'nothing-here'], max_project_mb=5)
            attempt = types.SimpleNamespace(record={}, root=top / 'run')
            (top / 'run').mkdir()
            stack.enter_context(mock.patch.object(application_dispatch, '_reserved_outputs', side_effect=Stop))
            error = io.StringIO()
            stack.enter_context(contextlib.redirect_stderr(error))
            with self.assertRaises(Stop):
                application_dispatch.execute(args, attempt, lab)
            tree = listing(top / 'run' / 'workspace')
        self.assertEqual(tree['.env.example'], 'file')
        self.assertNotIn('k.pem', tree)
        self.assertEqual(len([l for l in error.getvalue().splitlines() if l.startswith('Snapshot:')]), 1)
        self.assertIn("--include 'nothing-here'", error.getvalue())
        record = attempt.record['copy']
        self.assertEqual((record['included'], record['include_refused'], record['include_unmatched']),
                         (['.env.example'], ['k.pem'], ['nothing-here']))
        self.assertEqual(record['includes'], ['.env.example', '*.pem', 'nothing-here'])
        self.assertIn('copied_bytes', record)

    def test_the_report_of_a_copy_is_one_line_and_lands_in_the_record(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            self.project(top / 'project')
            report, summary = {}, {}
            copied = lab.snapshot(top / 'project', top / 'dst', [], 5, include=['*.pem'], report=report)
            error = io.StringIO()
            stack.enter_context(contextlib.redirect_stderr(error))
            lab.report_copy(copied, report, ['*.pem'], summary)
        self.assertEqual(len([l for l in error.getvalue().splitlines() if l.startswith('Snapshot:')]), 1)
        self.assertEqual(summary['copy']['include_refused'], ['k.pem'])
        self.assertEqual(summary['copy']['copied_bytes'], copied['copied_bytes'])

    def test_every_caller_of_the_project_snapshot_reports_its_copy(self):
        import ast
        found = {}
        for path in sorted((ROOT / 'scripts').glob('*.py')):
            tree = ast.parse(path.read_text())
            calls = []
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                function = node.func
                name = function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else ''
                owner = function.value.id if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name) else ''
                if name == 'snapshot' and owner in ('', 'lab') and len(node.args) >= 4:
                    keywords = {keyword.arg for keyword in node.keywords}
                    if 'score_copy' not in keywords:
                        calls.append(keywords)
            if calls:
                found[path.name] = (calls, 'report_copy(' in path.read_text())
        self.assertEqual(set(found), {'application_dispatch.py', 'application_experiments.py', 'experiments.py', 'pi_lab.py'})
        for name, (calls, reports) in found.items():
            with self.subTest(module=name):
                self.assertTrue(reports, 'the module copies a project without telling its user what was left out')
                self.assertTrue(all('report' in keywords for keywords in calls), calls)


class UnreadableProjectTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest('root reads every directory')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name)
        write(self.top / 'src' / 'a.txt'); write(self.top / 'src' / 'locked' / 'b.txt')
        os.chmod(self.top / 'src' / 'locked', 0o400)  # Listable, not searchable
        self.addCleanup(os.chmod, self.top / 'src' / 'locked', 0o700)

    def test_a_directory_that_cannot_be_searched_stops_the_copy_with_a_reason(self):
        with self.assertRaises(lab.LabError) as stopped:
            lab.snapshot(self.top / 'src', self.top / 'dst', [], 5)
        self.assertEqual(stopped.exception.reason, 'project-unreadable')
        self.assertIn('locked', str(stopped.exception))
        self.assertEqual(reasons.attribution('project-unreadable'), 'configuration')
        self.assertTrue(reasons.remedy('project-unreadable'))

    def test_a_directory_that_cannot_be_listed_stops_the_copy_and_only_a_score_copy_skips_it(self):
        os.chmod(self.top / 'src' / 'locked', 0o000)
        with self.assertRaises(lab.LabError) as stopped:
            lab.snapshot(self.top / 'src', self.top / 'dst', [], 5)
        self.assertEqual(stopped.exception.reason, 'project-unreadable')
        result = lab.snapshot(self.top / 'src', self.top / 'score', [], 5, score_copy=True)
        self.assertIn('locked [unreadable]', result['skipped'])

    def test_the_run_is_blocked_not_started_with_the_files_missing(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            from test_results import fixture, mocked_suite
            top = Path(td)
            args = fixture(top)
            write(top / 'project' / 'locked' / 'b.txt')
            os.chmod(top / 'project' / 'locked', 0o400)
            stack.callback(os.chmod, top / 'project' / 'locked', 0o700)
            args.include, args.exclude = [], []
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=AssertionError('a stage started')))
            error = io.StringIO()
            stack.enter_context(contextlib.redirect_stderr(error))
            code = lab.run_suite(args)
            record = lab.controls.read((top / 'results' / 'latest').resolve() / 'summary.json')
        self.assertEqual(code, 2)
        self.assertEqual(record['infrastructure']['reason'], 'project-unreadable')
        self.assertEqual(record['agents'], [])

    def test_a_vanished_entry_is_still_a_change_and_the_score_copy_still_skips(self):
        result = lab.snapshot(self.top / 'src', self.top / 'score', [], 5, score_copy=True)
        self.assertIn('locked/b.txt [unreadable]', result['skipped'])
        self.assertIn('a.txt', listing(self.top / 'score'))


class SmallCorrectionTests(unittest.TestCase):
    def test_a_link_that_matches_a_pattern_but_is_skipped_is_not_counted_as_restored(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'ok.txt'); write(top / 'outside' / 'x', 'x')
            os.symlink('../outside/x', top / 'src' / '.env.link')       # Leaves the project
            os.symlink('ok.txt', top / 'src' / '.env.good')              # Stays inside
            report = {}
            lab.snapshot(top / 'src', top / 'dst', [], 5, include=['.env.*'], report=report)
            found = listing(top / 'dst')
        self.assertNotIn('.env.link', found)
        self.assertEqual(found['.env.good'], 'link -> ok.txt')
        self.assertEqual(report['included'], ['.env.good'])
        self.assertNotIn('.env.link', report['included'])

    def test_the_include_help_names_every_key_pattern_it_never_restores(self):
        action = next(a for a in lab.parser()._subparsers._group_actions[0].choices['run']._actions if '--include' in a.option_strings)
        for name in ('id_rsa*', 'id_ed25519*', 'id_ecdsa*', 'id_dsa*'):
            self.assertIn(name, action.help)

    def test_a_link_whose_last_step_is_another_link_is_not_copied(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'main.py')
            # The link that is a target is made first, in a folder the other link has not listed yet.
            (top / 'src' / 'x').mkdir()
            os.symlink('../main.py', top / 'src' / 'x' / 'a')
            os.symlink('x/a', top / 'src' / 'z')
            lab.snapshot(top / 'src', top / 'dst', [], 5)
            found = listing(top / 'dst')
        self.assertEqual(found['x/a'], 'link -> ../main.py')
        self.assertNotIn('z', found)

    def test_a_file_replaced_by_another_with_the_same_size_and_time_is_taken_back(self):
        real = shutil.copy2
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a.txt', 'original'); write(top / 'src' / 'b.txt', 'second')

            def copy_then_swap(source, destination, **kw):
                done = real(source, destination, **kw)
                if Path(source).name == 'a.txt':
                    old = os.lstat(source)
                    replacement = Path(source).with_name('swap.tmp')
                    replacement.write_text('replaced')                 # Same length, other inode
                    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
                    os.chmod(replacement, old.st_mode & 0o7777)
                    os.replace(replacement, source)
                return done
            with mock.patch.object(lab.shutil, 'copy2', side_effect=copy_then_swap):
                result = lab.snapshot(top / 'src', top / 'dst', [], 5)
            found = listing(top / 'dst')
        self.assertNotIn('a.txt', found)
        self.assertIn('a.txt [changed during copy]', result['skipped'])


if __name__ == '__main__':
    unittest.main()
