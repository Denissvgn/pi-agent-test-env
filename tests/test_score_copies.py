"""Score copies and disk_bytes of a run: what stays in the run directory once the checks have ended.

Real sealed runs of the suite with synthetic stages; no Docker, model or network. HOME and every state path
point into a temporary directory, so no result of this machine is read or touched.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pi_lab as lab
import run_store
import test_dry_run_matches_launches as dry
from test_results import fixture, mocked_suite

CHECKS = 3


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        home = self.top / 'home'
        home.mkdir()
        patcher = mock.patch.dict(os.environ, {'HOME': str(home), 'XDG_STATE_HOME': str(home / 'state'),
                                               'XDG_CONFIG_HOME': str(home / 'config')})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in [name for name in os.environ if name.startswith('PI_LAB_')]:
            patcher = mock.patch.dict(os.environ)
            patcher.start()
            self.addCleanup(patcher.stop)
            del os.environ[name]

    def run_suite(self, keep=False, cleanup=lambda label: True, cancel_at=None, post_cancel=False, mutate_plan=None,
                  remove_subject=None, confirmed_on_cancel=False, missing_cwd=False):
        """One run with three checks; every check writes into its own copy, as a real check may."""
        args = fixture(self.top)
        args.keep_score_copies = keep
        args.score_after_cancel = post_cancel
        plan = json.loads(Path(args.plan).read_text())
        plan['checks'] = [{'name': f'check{index}', 'argv': ['true']} for index in range(CHECKS)]
        if missing_cwd:
            plan['checks'][1]['cwd'] = 'sub'
            (self.top / 'project' / 'sub').mkdir()
            (self.top / 'project' / 'sub' / 'f').write_text('x')
        lab.save(Path(args.plan), plan)
        (self.top / 'project' / 'big.bin').write_bytes(b'x' * 300_000)
        self.seen = []

        def stage(args, image, run, workspace, label, operation, **kw):
            (run / label).mkdir()
            self.seen.append((label, workspace.name))
            if label.startswith('agent'):
                (workspace / 'answer.txt').write_text('42')
                if missing_cwd:
                    shutil.rmtree(workspace / 'sub')
                if cancel_at == 'agent':
                    # A parent-owned receipt of the interrupted stage, as a real interrupt leaves it.
                    stage_id = str(uuid.uuid4())
                    control = run / 'controls' / stage_id
                    control.mkdir(parents=True)
                    lab.control_channels(control, os.getuid())
                    state = lab.state_dir(run / 'children', stage_id, os.getuid())
                    desc = lab.controls.create(run, workspace, label, 'agent', kw['task'], control, state, stage_id, 'fixture')
                    lab.controls.transition(run, desc, 'running')
                    lab.save(run / label / 'process.json', {'exit_code': 130, 'started': True, 'cancelled': True,
                                                            'cleanup_confirmed': True})
                    raise KeyboardInterrupt
            if label.startswith('check'):
                (workspace / 'cache').mkdir()
                (workspace / 'cache' / 'out.bin').write_bytes(b'y' * 100_000)
                if remove_subject:
                    remove_subject(workspace)
                if cancel_at == label:
                    if confirmed_on_cancel:  # the interrupted stage recorded that its container is gone
                        lab.save(run / label / 'process.json', {'exit_code': 130, 'started': True, 'cancelled': True,
                                                                'cleanup_confirmed': True})
                    raise KeyboardInterrupt
                return {'exit_code': 0, 'cleanup_confirmed': cleanup(label)}
            return {'exit_code': 0, 'cleanup_confirmed': True}
        self.err = io.StringIO()
        with contextlib.ExitStack() as stack:
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(self.err))
            self.code = lab.run_suite(args)
        self.run_dir = (self.top / 'results/latest').resolve()
        self.result = json.loads((self.run_dir / 'result.json').read_text())
        return self.result

    def left(self):
        return sorted(path.name for path in self.run_dir.iterdir() if path.name.startswith('score-'))


class ScoreCopyTests(Case):
    def test_a_passing_run_leaves_no_score_copy_and_records_its_size(self):
        result = self.run_suite()
        self.assertEqual((self.code, result['status']), (0, 'PASS'))
        self.assertEqual(self.left(), [])
        self.assertTrue((self.run_dir / 'workspace' / 'answer.txt').exists(), 'workspace/ is evidence and stays')
        self.assertIs(type(result['disk_bytes']), int)
        self.assertGreater(result['disk_bytes'], 300_000)
        self.assertEqual(result['score_copies']['kept'], False)
        self.assertEqual(sorted(result['score_copies']['removed']),
                         ['score-subject-0', 'score-subject-1', 'score-subject-2', 'score-workspace'])
        self.assertEqual(result['score_copies']['failed'], [])
        for index in range(CHECKS):
            self.assertTrue((self.run_dir / f'check-{index + 1}-check{index}' / 'score.json').exists())

    def test_keep_score_copies_leaves_every_copy_and_the_larger_size(self):
        result = self.run_suite(keep=True)
        self.assertEqual(self.left(), ['score-subject-0', 'score-subject-1', 'score-subject-2', 'score-workspace'])
        self.assertEqual(result['score_copies']['removed'], [])
        self.assertEqual(sorted((row['name'], row['reason']) for row in result['score_copies']['stayed']),
                         [('score-subject-0', 'keep-score-copies'), ('score-subject-1', 'keep-score-copies'),
                          ('score-subject-2', 'keep-score-copies'), ('score-workspace', 'keep-score-copies')])
        self.assertTrue(result['score_copies']['kept'])
        self.assertEqual((self.run_dir / 'score-subject-1' / 'cache' / 'out.bin').stat().st_size, 100_000)
        kept = result['disk_bytes']
        # The same run without the option is smaller by every copy: four trees of the project and three caches.
        other = Case.run_suite  # a second run in a second results directory
        self.top = self.top / 'second'
        self.top.mkdir()
        smaller = other(self, keep=False)['disk_bytes']
        self.assertGreater(kept - smaller, 3 * 300_000)

    def test_disk_bytes_counts_the_directory_before_result_json_exists(self):
        result = self.run_suite()
        live = run_store.disk_bytes(self.run_dir)
        self.assertLessEqual(result['disk_bytes'], live)
        # result.json and the rewritten summary.json are the only difference.
        self.assertLess(live - result['disk_bytes'], 64 * 1024)
        before = result['disk_bytes']
        (self.run_dir / 'later.bin').write_bytes(b'z' * 200_000)
        self.assertEqual(json.loads((self.run_dir / 'result.json').read_text())['disk_bytes'], before,
                         'the recorded size is the size at the seal')
        self.assertGreater(run_store.disk_bytes(self.run_dir), live + 190_000)

    def test_a_copy_whose_container_is_not_confirmed_gone_stays(self):
        result = self.run_suite(cleanup=lambda label: not label.startswith('check-2'))
        # check 2 has no confirmed cleanup: its copy stays, the later check is skipped and never copied again.
        self.assertIn('score-subject-1', self.left())
        self.assertNotIn('score-subject-0', self.left())
        self.assertNotIn('score-workspace', self.left())
        self.assertEqual([row['process']['cleanup_confirmed'] for row in result['checks']], [True, False])

    def test_a_copy_that_cannot_be_removed_changes_nothing_about_the_outcome(self):
        reference = self.run_suite()
        self.top = self.top / 'second'
        self.top.mkdir()
        with mock.patch.object(run_store, 'remove_below', side_effect=PermissionError(13, 'denied')):
            result = self.run_suite()
        self.assertEqual((result['status'], result['exit_code'], result['scoring']['status'], result['task_result']),
                         (reference['status'], reference['exit_code'], reference['scoring']['status'],
                          reference['task_result']))
        self.assertEqual(self.left(), ['score-subject-0', 'score-subject-1', 'score-subject-2', 'score-workspace'])
        self.assertEqual(sorted(row['name'] for row in result['score_copies']['failed']),
                         ['score-subject-0', 'score-subject-1', 'score-subject-2', 'score-workspace'])
        self.assertEqual({row['error'] for row in result['score_copies']['failed']}, {'EACCES'})
        self.assertIn('Could not remove score-subject-0', self.err.getvalue())
        self.assertNotIn(str(self.top), json.dumps(result['score_copies']))

    def interrupted_copy(self, error, **options):
        """A run whose second scoring copy fails with `error` after a part of it was written."""
        real = lab.snapshot

        def snapshot(source, target, *args, **kw):
            if target.name == 'score-subject-1':
                target.mkdir()
                (target / 'half.bin').write_bytes(b'h' * 200_000)
                raise error
            return real(source, target, *args, **kw)
        with mock.patch.object(lab, 'snapshot', side_effect=snapshot):
            return self.run_suite(**options)

    def test_a_copy_that_was_cut_short_is_removed_because_no_container_was_started_for_it(self):
        for error, status in ((KeyboardInterrupt(), 'INTERRUPTED'), (lab.LabError('synthetic', 'project-too-large'), 'FAIL')):
            with self.subTest(type(error).__name__):
                self.setUp()
                result = self.interrupted_copy(error)
                self.assertEqual(result['status'], status)
                self.assertFalse(any(label.startswith('check-2') for label, _ in self.seen))
                self.assertEqual(self.left(), [])
                self.assertIn('score-subject-1', result['score_copies']['removed'])
                self.assertEqual(result['score_copies']['stayed'], [])

    def test_a_copy_that_was_cut_short_and_cannot_be_removed_is_named(self):
        real = run_store.remove_below

        def refuse(parent, name):
            if name == 'score-subject-1':
                raise PermissionError(13, 'denied')
            return real(parent, name)
        with mock.patch.object(run_store, 'remove_below', side_effect=refuse):
            result = self.interrupted_copy(KeyboardInterrupt())
        self.assertEqual((result['status'], self.left()), ('INTERRUPTED', ['score-subject-1']))
        self.assertEqual(result['score_copies']['stayed'], [{'name': 'score-subject-1', 'reason': 'removal-failed'}])
        self.assertIn('Could not remove score-subject-1', self.err.getvalue())

    def test_a_copy_that_is_a_link_or_has_a_locked_directory_is_removed_without_following(self):
        outside = self.top / 'outside'
        outside.mkdir()
        (outside / 'precious.txt').write_text('keep me')

        def trap(workspace):
            os.symlink(outside, workspace / 'to-outside')
            os.symlink(outside / 'precious.txt', workspace / 'cache' / 'to-file')
            locked = workspace / 'locked'
            locked.mkdir()
            (locked / 'file').write_text('x')
            os.chmod(locked, 0o500)
        result = self.run_suite(remove_subject=trap)
        self.assertEqual(self.left(), [])
        self.assertEqual((outside / 'precious.txt').read_text(), 'keep me')
        self.assertEqual(result['score_copies']['failed'], [])

    def test_a_cancelled_scoring_removes_the_frozen_copy_and_keeps_the_copy_in_use(self):
        result = self.run_suite(cancel_at='check-2-check1')
        self.assertEqual(result['status'], 'INTERRUPTED')
        self.assertEqual(self.left(), ['score-subject-1'])
        self.assertNotIn('score-workspace', self.left())

    def test_scoring_after_a_cancellation_removes_its_copies_too(self):
        result = self.run_suite(cancel_at='agent', post_cancel=True)
        self.assertEqual(result['status'], 'INTERRUPTED')
        self.assertTrue(any(label.startswith('check') for label, _ in self.seen), 'the checks did run after the cancellation')
        self.assertEqual(self.left(), [])
        self.top = self.top / 'second'
        self.top.mkdir()
        result = self.run_suite(cancel_at='agent', post_cancel=True, keep=True)
        self.assertEqual(self.left(), ['score-subject-0', 'score-subject-1', 'score-subject-2', 'score-workspace'])

    def test_the_copy_of_a_cancelled_check_goes_when_its_container_is_confirmed_gone_and_stays_with_a_reason_otherwise(self):
        result = self.run_suite(cancel_at='check-2-check1', confirmed_on_cancel=True)
        self.assertEqual(self.left(), [])
        self.assertEqual(result['score_copies']['stayed'], [])
        self.assertIn('score-subject-1', result['score_copies']['removed'])
        self.top = self.top / 'second'
        self.top.mkdir()
        result = self.run_suite(cancel_at='check-2-check1')
        self.assertEqual(self.left(), ['score-subject-1'])
        self.assertEqual(result['score_copies']['stayed'], [{'name': 'score-subject-1', 'reason': 'cancelled-cleanup-unconfirmed'}])

    def test_every_copy_that_stays_is_named_with_its_reason(self):
        result = self.run_suite(cleanup=lambda label: not label.startswith('check-2'))
        self.assertEqual(result['score_copies']['stayed'], [{'name': 'score-subject-1', 'reason': 'cleanup-unconfirmed'}])
        self.assertEqual(self.left(), ['score-subject-1'])
        self.top = self.top / 'second'
        self.top.mkdir()
        with mock.patch.object(run_store, 'remove_below', side_effect=PermissionError(13, 'denied')):
            result = self.run_suite()
        self.assertEqual(sorted(row['name'] for row in result['score_copies']['stayed']), self.left())
        self.assertEqual({row['reason'] for row in result['score_copies']['stayed']}, {'removal-failed'})

    def test_the_copy_of_a_check_whose_directory_is_missing_is_removed(self):
        result = self.run_suite(missing_cwd=True)
        self.assertEqual(self.left(), [])
        self.assertIn('score-subject-1', result['score_copies']['removed'])
        self.assertEqual(result['checks'][1]['scorer']['reason'], 'check-target-missing')
        self.assertFalse(any(label == 'check-2-check1' for label, _ in self.seen), 'that check was never started')

    def test_the_note_about_a_copy_that_cannot_be_removed_gives_advice_that_can_be_followed(self):
        with mock.patch.object(run_store, 'remove_below', side_effect=run_store.StoreError('deep', 'too-deep')):
            self.run_suite()
        text = self.err.getvalue()
        self.assertIn('remove score-subject-0 from the run directory yourself', text)
        self.assertNotIn('`runs prune` removes it with the run', text)

    def test_a_cancellation_without_scoring_leaves_no_score_directory(self):
        result = self.run_suite(cancel_at='agent')
        self.assertEqual(self.left(), [])
        self.assertEqual(result['scoring']['status'], 'skipped')


class OptionTests(unittest.TestCase):
    def test_the_option_is_in_the_help_with_its_default_and_off_by_default(self):
        parsed = lab.parser().parse_args(['run', '--project', 'p', '--plan', 'q'])
        self.assertFalse(parsed.keep_score_copies)
        self.assertTrue(lab.parser().parse_args(['run', '--project', 'p', '--plan', 'q', '--keep-score-copies']).keep_score_copies)

    def test_the_dry_run_says_what_happens_to_the_copies(self):
        import run_preview
        with tempfile.TemporaryDirectory() as td:
            top = Path(td).resolve()
            (top / 'project').mkdir()
            (top / 'project' / 'code.py').write_text('pass')
            (top / 'plan.json').write_text(json.dumps({'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Task'}],
                                                       'checks': [{'name': 'oracle', 'argv': ['true']}]}))
            (top / 'endpoint.json').write_text(json.dumps({'base_url': 'http://example.invalid/v1', 'model': 'm',
                                                           'context_window': 8192, 'max_tokens': 1024,
                                                           'api_key_env': 'FIXTURE_API_KEY'}))
            (top / 'home').mkdir()
            texts = []
            for extra in ([], ['--keep-score-copies']):
                args = lab.parser().parse_args(['run', '--project', str(top / 'project'), '--plan', str(top / 'plan.json'),
                                                '--endpoint', str(top / 'endpoint.json'), '--results-dir', str(top / 'results'),
                                                '--lock-file', str(top / 'lease'), *extra])
                with mock.patch.dict(os.environ, {'HOME': str(top / 'home')}):
                    document = run_preview.build(lab, args, lab.validate_run_args(args))
                texts.append(document['workspace']['score_copies'])
            self.assertIn('removed', texts[0])
            self.assertIn('kept', texts[1])
            self.assertFalse((top / 'results').exists())


class RealCommandLineTests(dry.Case):
    """The program itself in a child process, with the fake docker of tests/fake_docker.py."""

    def test_a_run_through_the_command_line_leaves_no_score_copy_and_records_its_size(self):
        document, launches, timeouts, run_dir = self.both()
        self.assertIn('removed', document['workspace']['score_copies'])
        result = json.loads((run_dir / 'result.json').read_text())
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(sorted(path.name for path in run_dir.iterdir() if path.name.startswith('score-')), [])
        self.assertIs(type(result['disk_bytes']), int)
        self.assertGreater(result['disk_bytes'], 0)
        self.assertEqual(result['score_copies']['kept'], False)
        self.assertEqual(len(result['score_copies']['removed']), 3)  # two checks and score-workspace
        self.assertTrue((run_dir / 'workspace' / 'SPEC.md').exists())

    def test_keep_score_copies_through_the_command_line(self):
        document, launches, timeouts, run_dir = self.both('--keep-score-copies')
        self.assertIn('kept', document['workspace']['score_copies'])
        self.assertEqual(sorted(path.name for path in run_dir.iterdir() if path.name.startswith('score-')),
                         ['score-subject-0', 'score-subject-1', 'score-workspace'])
        result = json.loads((run_dir / 'result.json').read_text())
        self.assertTrue(result['score_copies']['kept'])
        # the copies are the launches' bind sources, so the dry run and the launches still agree
        self.assertMatches(document, launches, timeouts, run_dir)


if __name__ == '__main__':
    unittest.main()
