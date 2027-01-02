"""Protected entry kinds, using disposable trees and synthetic stages."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from test_results import fixture, lab, mocked_suite


def leave_unchanged(workspace):
    pass


def populate(workspace):
    (workspace / 'empty').mkdir()
    (workspace / 'only-folders/child/leaf').mkdir(parents=True)
    (workspace / 'mixed/empty').mkdir(parents=True)
    (workspace / 'mixed/data.txt').write_text('fixture\n')


class ProtectedInputs(unittest.TestCase):
    def run_project(self, mutate=leave_unchanged, *, seed=populate, in_place=False, baseline=None,
                    check=leave_unchanged, check_status='completed'):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            args = fixture(top)
            args.in_place = in_place
            args.secrets_dir = str(top / 'unused')
            seed(top / 'project')
            plan = lab.controls.read(args.plan)
            plan['protected_paths'] = ['empty', 'only-folders', 'mixed']
            lab.save(Path(args.plan), plan)

            def stage(args, image, run, workspace, label, operation, **options):
                (run / label).mkdir()
                if label.startswith('agent'):
                    mutate(workspace)
                elif label.startswith('check'):
                    check(workspace)
                return {'exit_code': 0, 'cleanup_confirmed': True}

            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab.application_credentials, 'resolve', return_value={}))
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if baseline is not None:
                stack.enter_context(mock.patch.object(lab, 'protected_before', return_value=baseline))
            code = lab.run_suite(args)
            run = (top / 'results/latest').resolve()
            summary, result, agent, score = (lab.controls.read(run / name) for name in (
                'summary.json', 'result.json', 'agent-1-dev/evidence.json', 'check-1-oracle/score.json'))
            self.assertTrue(agent['agent_invocation_verified'])
            self.assertEqual(score['status'], check_status)
            self.assertTrue(result['sealed'])
            self.assertEqual(summary['protected_inputs'], result['protected_inputs'])
            self.assertEqual(summary['protected_paths_unchanged'], result['protected_paths_unchanged'])
            self.assertEqual(summary['checks'][0]['scorer'], score)
            return (code, result, lab.read_protected_record(run / 'protected-before.json'),
                    lab.read_protected_record(run / 'protected-after.json'))

    def assert_outcome(self, code, result, changed):
        self.assertEqual((code, result['status']), (1, 'FAIL') if changed else (0, 'PASS'))
        self.assertEqual(result['protected_inputs']['status'], 'changed' if changed else 'unchanged')
        self.assertEqual(result['verdict']['outcome'], 'protected_input_changed' if changed else 'pass')

    def test_completed_run_compares_empty_directories(self):
        code, result, baseline, after = self.run_project()
        self.assert_outcome(code, result, changed=False)
        self.assertEqual(baseline, after)
        self.assertEqual(baseline['empty'], {'.': 'directory'})
        self.assertEqual(baseline['only-folders'], {'.': 'directory', 'child': 'directory', 'child/leaf': 'directory'})
        self.assertEqual(baseline['mixed']['empty'], 'directory')
        for root, relative in (('empty', '.'), ('only-folders', 'child'), ('only-folders', 'child/leaf'), ('mixed', 'empty')):
            with self.subTest(root=root, relative=relative):
                code, result, before, after = self.run_project(lambda ws: shutil.rmtree(ws / root / relative))
                self.assert_outcome(code, result, changed=True)
                self.assertEqual(before, baseline)
                self.assertNotIn(relative, after[root])

    def test_added_empty_root_and_descendant_have_directory_entries(self):
        # A recorded link target can be absent at baseline. Model that comparison directly.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            populate(root)
            paths = ['later', 'mixed']
            before = lab.protected_hashes(root, paths)
            (root / 'later').mkdir()
            (root / 'mixed/later').mkdir()
            after = lab.protected_hashes(root, paths)
            self.assertEqual(before['later'], {})
            self.assertEqual(after['later'], {'.': 'directory'})
            self.assertNotIn('later', before['mixed'])
            self.assertEqual(after['mixed']['later'], 'directory')
        code, result, _, after = self.run_project(lambda ws: (ws / 'mixed/later').mkdir())
        self.assert_outcome(code, result, changed=True)
        self.assertEqual(after['mixed']['later'], 'directory')

    def test_check_that_removes_an_empty_directory_invalidates_its_score(self):
        code, result, before, after = self.run_project(check=lambda ws: (ws / 'empty').rmdir(),
                                                       check_status='error')
        self.assertEqual((code, result['status']), (1, 'FAIL'))
        self.assertEqual(before, after)
        self.assertEqual(result['protected_inputs']['status'], 'unchanged')
        self.assertEqual(result['checks'][0]['scorer']['reason'], 'acceptance_inputs_changed')

    def test_regular_file_content_mode_and_symlink_controls(self):
        def seed(workspace):
            populate(workspace)
            (workspace / 'mixed/alias').symlink_to('data.txt')
            (workspace / 'mixed/other.txt').write_text('fixture\n')
            (workspace / 'mixed/data.txt').chmod(0o644)

        def point_to_other(workspace):
            link = workspace / 'mixed/alias'
            link.unlink()
            link.symlink_to('other.txt')

        for entry, mutate in (('data.txt', lambda ws: (ws / 'mixed/data.txt').write_text('edited\n')),
                              ('data.txt', lambda ws: (ws / 'mixed/data.txt').chmod(0o755)),
                              ('alias', point_to_other)):
            with self.subTest(entry=entry, mutation=mutate.__name__):
                code, result, before, after = self.run_project(mutate, seed=seed)
                self.assert_outcome(code, result, changed=True)
                self.assertNotEqual(before['mixed'][entry], after['mixed'][entry])
                self.assertEqual(before['mixed']['empty'], after['mixed']['empty'])

    def test_special_entries_are_compared_without_opening_them(self):
        def seed(workspace):
            populate(workspace)
            os.mkfifo(workspace / 'mixed/pipe')

        def replace(workspace):
            pipe = workspace / 'mixed/pipe'
            # Keep the original FIFO present outside the protected tree to give the new one a distinct inode.
            pipe.rename(workspace / 'previous-pipe')
            os.mkfifo(pipe)

        real_open = Path.open

        def guarded_open(path, *args, **kwargs):
            self.assertNotEqual(path.name, 'pipe', 'a FIFO must be inspected without opening it')
            return real_open(path, *args, **kwargs)

        with mock.patch.object(Path, 'open', guarded_open):
            code, result, before, after = self.run_project(seed=seed, in_place=True)
        self.assert_outcome(code, result, changed=False)
        self.assertEqual(before['mixed']['pipe'], after['mixed']['pipe'])
        for change, mutate, prepare in (
                ('added', lambda ws: os.mkfifo(ws / 'mixed/pipe'), populate),
                ('removed', lambda ws: (ws / 'mixed/pipe').unlink(), seed),
                ('replaced', replace, seed)):
            with self.subTest(change=change):
                code, result, before, after = self.run_project(mutate, seed=prepare, in_place=True)
                self.assert_outcome(code, result, changed=True)
                first, last = (record['mixed'].get('pipe') for record in (before, after))
                self.assertNotEqual(first, last)
                self.assertEqual(first is None, change == 'added')
                self.assertEqual(last is None, change == 'removed')
                for value in (first, last):
                    if value is not None:
                        self.assertTrue(value.startswith('special:fifo:'))

    def test_legacy_baseline_is_read_but_does_not_match_another_format(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            populate(root)
            legacy = {name: lab.tree_hashes(root / name) for name in ('empty', 'only-folders', 'mixed')}
        code, result, before, after = self.run_project(baseline=legacy)
        self.assert_outcome(code, result, changed=True)
        self.assertEqual(before, legacy)
        self.assertEqual(after['/schema'], 2)
        self.assertEqual(after['mixed']['data.txt'], legacy['mixed']['data.txt'])

    def test_after_record_that_exceeds_the_limit_has_a_bounded_diagnostic(self):
        def grow(workspace):
            folder = workspace / 'mixed' / ('a' * 180) / ('b' * 180)
            folder.mkdir(parents=True)
            suffix = 'c' * 180
            for number in range(1900):
                (folder / f'{number:04d}-{suffix}').mkdir()

        code, result, _, after = self.run_project(grow)
        self.assert_outcome(code, result, changed=True)
        self.assertEqual(set(after), {'/schema', '/overflow'})
        self.assertGreater(after['/overflow'], lab.controls.RECORD_LIMIT)
        self.assertLess(lab.record_size(after), 100)


class RecordReader(unittest.TestCase):
    def test_malformed_records_name_the_file_and_problem(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'protected-before.json'
            for body, message in (('{', 'JSONDecodeError'), ('[]', 'expected a protected input object'),
                                  ('{"/schema": 3}', 'unsupported protected input schema'),
                                  ('{"/schema": 2, "empty": []}', 'invalid protected input entries'),
                                  ('{"empty": {".": "directory"}}', 'invalid protected input entry value'),
                                  ('"' + 'é' * (lab.controls.RECORD_LIMIT // 2) + '"', 'Record exceeds limit')):
                with self.subTest(message=message):
                    path.write_text(body, encoding='utf-8')
                    with self.assertRaisesRegex(lab.LabError, f'protected-before.json.*{message}') as stopped:
                        lab.read_protected_record(path)
                    self.assertEqual(stopped.exception.reason, 'protected-record-invalid')


if __name__ == '__main__':
    unittest.main()
