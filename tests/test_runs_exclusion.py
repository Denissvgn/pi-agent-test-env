"""`runs prune` against everything that works at the same time, and the report it owes in every ending.

Real processes where the claim is about processes: a child that holds the lock of apply, a real `apply`
that is held open by a hook while a real prune runs, a real prune that is hit by a signal. HOME, XDG and
every path are temporary; no Docker, model or network.
"""
import argparse
import errno
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runs_fixture as fixtures
from runs_fixture import Store, tree
import pi_lab as lab
import run_changes
import run_store
import test_run_changes as changes
from test_runs_command import Case, failure_lines, hold, record_lease, write_record

SCRIPTS = str(fixtures.ROOT / 'scripts')


def child_environment():
    return {'PATH': os.environ['PATH'], 'HOME': os.environ['HOME'], 'XDG_STATE_HOME': os.environ['XDG_STATE_HOME'],
            'PYTHONDONTWRITEBYTECODE': '1'}


def mark(husk):
    """The marker that prune writes before it hides a run, for a directory that a test hides by hand."""
    fd = os.open(husk.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        info = os.stat(husk, follow_symlinks=False)
        run_store._mark(argparse.Namespace(results_fd=fd), husk.name, (info.st_dev, info.st_ino))
    finally:
        os.close(fd)


def prune_process(store, *options, fmt='json', timeout=120):
    """A real `runs prune` in a child process."""
    return subprocess.run([sys.executable, str(fixtures.ROOT / 'scripts' / 'pi_lab.py'), 'runs', 'prune', *options,
                           '--results-dir', str(store.results), '--lock-file', str(store.lease), '--format', fmt],
                          env=child_environment(), capture_output=True, text=True, timeout=timeout)


class ReportTests(Case):
    """Item: what was removed is printed in every ending, with the right status word."""

    def sealed_store(self, count=4):
        runs = self.sealed(count, start=20)
        self.store.latest(runs[-1])
        return runs

    def interrupt_after_first(self, fmt):
        runs = self.sealed_store()
        real = run_store.remove_run

        def once(context, chosen, done):
            real(context, chosen, done)
            raise KeyboardInterrupt
        with mock.patch.object(run_store, 'remove_run', side_effect=once):
            code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--yes', '--lock-file',
                                            str(self.store.lease), '--format', fmt)
        return runs, code, out, err

    def test_an_interrupt_prints_what_was_removed_in_text_and_in_json(self):
        runs, code, out, err = self.interrupt_after_first('text')
        self.assertEqual(code, 130)
        self.assertIn('Removed ' + runs[0].name, out)
        self.assertIn('INTERRUPTED', err)
        runs = None
        self.setUp()
        runs, code, out, err = self.interrupt_after_first('json')
        document = json.loads(out)
        self.assertEqual((code, document['status'], [row['id'] for row in document['removed']]),
                         (130, 'INTERRUPTED', [runs[0].name]))

    def test_a_real_signal_to_a_real_process_prints_what_was_removed(self):
        for sent, fmt in ((signal.SIGINT, 'text'), (signal.SIGTERM, 'text'), (signal.SIGTERM, 'json')):
            with self.subTest(signal=sent.name, format=fmt):
                self.setUp()
                runs = self.sealed_store()
                driver = textwrap.dedent(f"""
                    import os, signal, sys
                    sys.path.insert(0, {SCRIPTS!r})
                    import pi_lab, resources, run_store
                    resources.install_interrupt_handlers()
                    real = run_store.remove_run
                    def once(context, chosen, done):
                        real(context, chosen, done)
                        os.kill(os.getpid(), signal.{sent.name})
                    run_store.remove_run = once
                    sys.exit(pi_lab.cli(['runs', 'prune', '--keep', '0', '--yes', '--results-dir', {str(self.store.results)!r},
                                         '--lock-file', {str(self.store.lease)!r}, '--format', {fmt!r}]))
                    """)
                done = subprocess.run([sys.executable, '-c', driver], env=child_environment(), capture_output=True,
                                      text=True, timeout=120)
                self.assertEqual(done.returncode, 130, done.stderr)
                if fmt == 'text':
                    self.assertIn('Removed ' + runs[0].name, done.stdout)
                else:
                    document = json.loads(done.stdout)
                    self.assertEqual((document['status'], [row['id'] for row in document['removed']]),
                                     ('INTERRUPTED', [runs[0].name]))
                self.assertFalse(runs[0].exists())
                self.assertTrue(runs[1].exists())

    def test_an_exception_after_a_removal_still_reports_it(self):
        runs = self.sealed_store()
        real = run_store.remove_run
        calls = []

        def boom(context, chosen, done):
            calls.append(chosen.name)
            if len(calls) == 2:
                raise ValueError('synthetic')
            return real(context, chosen, done)
        for fmt in ('text', 'json'):
            self.setUp()
            runs = self.sealed_store()
            calls.clear()
            with mock.patch.object(run_store, 'remove_run', side_effect=boom):
                code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--yes', '--lock-file',
                                                str(self.store.lease), '--format', fmt)
            self.assertEqual(code, 2)
            self.assertFalse(runs[0].exists())
            if fmt == 'json':
                document = json.loads(out)
                self.assertEqual((document['status'], [row['id'] for row in document['removed']]),
                                 ('INCOMPLETE', [runs[0].name]))
            else:
                self.assertIn('Removed ' + runs[0].name, out)

    def test_a_failed_prune_prints_its_report_in_text_too(self):
        runs = self.sealed_store()
        real = os.rename

        def refuse(source, target, **kw):
            if source == runs[1].name and str(target).startswith('.pruning-'):
                raise OSError(5, 'input/output error')
            return real(source, target, **kw)
        with mock.patch.object(run_store.os, 'rename', side_effect=refuse):
            code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--yes', '--lock-file',
                                            str(self.store.lease))
        self.assertEqual(code, 2)
        self.assertIn('Removed ' + runs[0].name, out)
        self.assertIn('Not removed ' + runs[1].name, out)
        self.assertIn('prune-incomplete', err)

    def test_status_words_say_whether_anything_was_begun(self):
        runs = self.sealed_store()
        with hold(self.store.lease):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['reason']), (2, 'BLOCKED', 'host-admission-busy'))
        self.assertIn('BLOCKED', err)
        # an interrupt while the runs are read: nothing was begun, and the word is INTERRUPTED
        with mock.patch.object(run_store, 'listing', side_effect=KeyboardInterrupt):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['removed']), (130, 'INTERRUPTED', []))
        # a failure while the runs are read: nothing was begun
        with mock.patch.object(run_store.os, 'listdir', side_effect=OSError(5, 'input/output error')):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status']), (2, 'BLOCKED'))
        self.assertTrue(all(run.exists() for run in runs))

    def test_a_signal_while_a_hidden_run_is_finished_reports_it_as_finished(self):
        runs = self.sealed_store()
        husk = self.store.results / ('.pruning-' + 'a' * 32)
        husk.mkdir()
        (husk / 'x').write_text('x')
        mark(husk)
        real = run_store.remove_entry

        def signalled(parent_fd, name):
            if name == husk.name:
                os.kill(os.getpid(), signal.SIGINT)
            return real(parent_fd, name)
        with mock.patch.object(run_store, 'remove_entry', side_effect=signalled):
            code, document, out, err = self.store.prune('--keep', '5', '--yes')
        self.assertEqual((code, document['status'], document['partial_finished']), (130, 'INTERRUPTED', [husk.name]))
        self.assertFalse(husk.exists())

    def test_the_status_running_never_leaves_the_program(self):
        for situation in ('busy', 'listing', 'finish'):
            self.setUp()
            runs = self.sealed_store()
            if situation == 'busy':
                with hold(self.store.lease):
                    code, document, out, err = self.store.prune('--keep', '0', '--yes')
            elif situation == 'listing':
                with mock.patch.object(run_store, 'listing', side_effect=RuntimeError('synthetic')):
                    code, document, out, err = self.store.prune('--keep', '0', '--yes')
            else:
                with mock.patch.object(run_store, 'finish_partial', side_effect=KeyboardInterrupt):
                    code, document, out, err = self.store.prune('--keep', '0', '--yes')
            self.assertNotIn(document['status'], ('RUNNING', 'DRY_RUN'), situation)


    def unread(self, *command):
        """The command in text and in JSON, interrupted while the second run is read: (text, document)."""
        self.setUp()
        self.sealed_store()
        real = run_store.examine
        answers = []
        for fmt in ('text', 'json'):
            calls = []

            def interrupted(*args, **kw):
                calls.append(args[0])
                if len(calls) == 2:
                    raise KeyboardInterrupt
                return real(*args, **kw)
            with mock.patch.object(run_store, 'examine', side_effect=interrupted):
                code, out, err = self.store.cli(*command, '--lock-file', str(self.store.lease), '--format', fmt)
            self.assertEqual(code, 130, err)
            answers.append(out)
        return answers[0], json.loads(answers[1])

    def test_a_reading_that_was_interrupted_counts_nothing(self):
        for command, counted in ((('runs', 'list'), ('runs', 'other_entries', 'partial_removals')),
                                 (('runs', 'prune', '--keep', '0'), ('selected', 'kept', 'partial_removals')),
                                 (('runs', 'prune', '--keep', '0', '--yes'), ('selected', 'kept', 'partial_removals'))):
            with self.subTest(command):
                text, document = self.unread(*command)
                self.assertIn(f'Runs in {self.store.results}: not read', text)
                self.assertNotIn('none', text)
                self.assertNotIn('is selected', text)
                self.assertEqual(document['status'], 'INTERRUPTED')
                self.assertEqual({name: document[name] for name in counted}, dict.fromkeys(counted))

    def test_a_reading_that_failed_counts_nothing(self):
        for command, status in ((('runs', 'list'), 'BLOCKED'), (('runs', 'prune', '--keep', '0'), 'BLOCKED'),
                                (('runs', 'prune', '--keep', '0', '--yes'), 'BLOCKED')):
            with self.subTest(command):
                self.setUp()
                self.sealed_store()
                with mock.patch.object(run_store, 'examine', side_effect=OSError(5, 'input/output error')):
                    code, out, err = self.store.cli(*command, '--lock-file', str(self.store.lease))
                    self.assertEqual(code, 2, err)
                    self.assertIn('not read', out)
                    self.assertNotIn('none', out)
                    code, out, err = self.store.cli(*command, '--lock-file', str(self.store.lease), '--format', 'json')
                document = json.loads(out)
                self.assertEqual((document['status'], document['partial_removals']), (status, None))

    def test_what_was_finished_before_an_interrupted_reading_is_reported(self):
        self.sealed_store()
        husk = self.store.results / ('.pruning-' + 'c' * 32)
        husk.mkdir()
        mark(husk)
        with mock.patch.object(run_store, 'listing', side_effect=KeyboardInterrupt):
            code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--yes', '--lock-file', str(self.store.lease))
        self.assertEqual(code, 130)
        self.assertIn('not read', out)
        self.assertIn('Finished a removal that was cut short: ' + husk.name, out)


class HiddenDirectoryTests(Case):
    def test_the_failure_line_of_an_incomplete_prune_says_incomplete_as_the_report_does(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        hidden = self.store.results / ('.pruning-' + 'd' * 32)  # whole, but no run id: it cannot be given back
        hidden.mkdir()
        (hidden / 'result.json').write_text('{}')
        (hidden / 'identity.json').write_text('{}')
        mark(hidden)
        code, out, err = self.store.cli('runs', 'prune', '--keep', '1', '--yes', '--lock-file', str(self.store.lease))
        self.assertEqual(code, 2)
        self.assertIn('Removed ' + runs[0].name, out)
        self.assertEqual(failure_lines(err), ['INCOMPLETE [prune-incomplete]'])
        code, document, out, err = self.store.prune('--keep', '1', '--yes')
        self.assertEqual((document['status'], json.loads(err)['status']), ('INCOMPLETE', 'INCOMPLETE'))
        with hold(self.store.lease):  # nothing was begun
            code, document, out, err = self.store.prune('--keep', '1', '--yes')
        self.assertEqual((document['status'], json.loads(err)['status']), ('BLOCKED', 'BLOCKED'))

    def test_a_hidden_name_that_is_a_link_is_left_alone_and_never_followed(self):
        runs = self.sealed(2, start=20)
        self.store.latest(runs[-1])
        outside = self.top / 'outside'
        outside.mkdir()
        (outside / 'precious').write_text('mine')
        hidden = self.store.results / ('.pruning-' + 'e' * 32)
        os.symlink(outside, hidden)
        info = os.stat(outside)  # a marker that names what the link points to does not make it prune's
        fd = os.open(self.store.results, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        run_store._mark(argparse.Namespace(results_fd=fd), hidden.name, (info.st_dev, info.st_ino))
        code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--yes', '--lock-file', str(self.store.lease))
        self.assertEqual(code, 0, out + err)
        self.assertIn('Removed ' + runs[0].name, out)
        self.assertEqual((outside / 'precious').read_text(), 'mine')
        self.assertTrue(hidden.is_symlink())

    def test_without_a_latest_link_a_hidden_directory_is_never_the_run_of_another_command(self):
        runs = self.sealed(2, start=20)
        (self.store.results / 'latest').unlink()
        hidden = self.store.results / ('.pruning-' + 'f' * 32)
        runs[0].rename(hidden)
        os.utime(runs[1], (1, 1))  # the hidden one is the newest directory
        args = argparse.Namespace(run=None, results_dir=str(self.store.results))
        self.assertEqual(lab.find_run_dir(args), runs[1])
        code, out, err = self.store.cli('diff', '--project', str(self.top / 'work2' / 'project'), '--format', 'json')
        self.assertEqual(json.loads(out)['run_dir'], str(runs[1]), out)
        runs[1].rename(self.top / 'elsewhere')
        with self.assertRaises(lab.LabError) as caught:
            lab.find_run_dir(args)
        self.assertEqual(caught.exception.reason, 'run-not-found')

    def test_a_hidden_run_with_a_damaged_identity_is_one_failed_row_and_the_others_go_on(self):
        for damage in ('{"run_id": 5}', '{"run_id": null}', '{"run_id": ["x"]}', '{"run_id": "notes"}',
                       '{"run_id": "../elsewhere"}', '[]', '{', None):
            with self.subTest(damage):
                self.setUp()
                first, second, third, latest = self.sealed(4, start=20)
                self.store.latest(latest)
                husk, cut_short = (self.store.results / ('.pruning-' + letter * 32) for letter in 'ab')
                first.rename(husk)
                mark(husk)
                if damage is None:
                    (husk / 'identity.json').unlink()
                else:
                    (husk / 'identity.json').write_text(damage)
                second.rename(cut_short)
                mark(cut_short)
                (cut_short / 'result.json').unlink()
                before = tree(husk)
                code, document, out, err = self.store.prune('--keep', '0', '--yes')
                self.assertEqual((code, document['status'], document['reason']), (2, 'INCOMPLETE', 'prune-incomplete'))
                (row,) = document['failed']
                self.assertEqual((row['id'], row['left']), (husk.name, husk.name))
                self.assertIn(husk.name, row['message'])
                self.assertEqual(document['partial_finished'], [cut_short.name])
                self.assertEqual([item['id'] for item in document['removed']], [third.name])
                self.assertEqual(tree(husk), before, 'it still has its seal, so nothing of it is removed')


class ApplyExcludesPruneTests(changes.Base):
    """One run is never applied and pruned at once."""

    def setUp(self):
        super().setUp()
        self.home = self.top / 'home'
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.home / 'state')})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = Store(self.top)

    def make(self, *args, **options):
        run = super().make(*args, **options)
        for kind, label in (('boundary', 'boundary'), ('agent', 'agent-1-dev'), ('check', 'check-1-oracle')):
            record_lease(run, self.store.lease, label=label, kind=kind)  # what the real stages leave
        return run

    def prune(self, *options):
        done = prune_process(self.store, '--keep', '0', '--yes', *options)
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else None, done.stderr

    def test_a_run_that_apply_holds_is_not_pruned_and_apply_succeeds(self):
        run = self.make()
        self.store.start(run, 30)
        newer = Store(self.top)  # the same results directory and lease
        newer.count = 100
        latest = newer.make(age_days=1)
        newer.latest(latest)
        seen = {}
        real = run_changes.write_changes

        def while_applying(*args, **kw):
            seen['prune'] = self.prune()
            return real(*args, **kw)
        with mock.patch.object(run_changes, 'write_changes', side_effect=while_applying):
            code, out, err = self.cli('apply', '--yes')
        self.assertEqual(code, 0, err)
        code, document, perr = seen['prune']
        self.assertEqual((code, document['removed']), (0, []))
        self.assertEqual([row['id'] for row in document['skipped']], [run.name])
        self.assertTrue(run.exists())
        self.assertEqual(self.applied()['status'], 'APPLIED')

    def test_apply_refuses_a_run_that_prune_is_removing(self):
        run = self.make()
        child = subprocess.Popen([sys.executable, '-c', textwrap.dedent(f"""
            import fcntl, os, sys, time
            fd = os.open({str(run)!r}, os.O_RDONLY | os.O_DIRECTORY)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print('held', flush=True)
            sys.stdin.readline()
            """)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'held')
            before = tree(self.top / 'project')
            for flags in (('--yes',), ('--check',)):
                code, out, err = self.cli('apply', *flags)
                self.assertEqual((code, failure_lines(err)), (2, ['BLOCKED [run-busy]']), err)
            self.assertEqual(tree(self.top / 'project'), before)
            self.assertFalse((run / 'apply.json').exists())
        finally:
            child.stdin.write('\n')
            child.stdin.close()
            child.wait(timeout=30)
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual(code, 0, err)

    def test_without_a_working_flock_prune_looks_at_apply_json_after_the_rename_and_gives_the_name_back(self):
        run = self.make()
        newer = Store(self.top)
        newer.count = 100
        latest = newer.make(age_days=1)
        newer.latest(latest)
        self.store.start(run, 30)
        real = run_store.walk

        def apply_begins(fd, strict=False):
            result = real(fd, strict)
            if strict:  # the strict walk is the last step before the rename
                (run / 'apply.json').write_text(json.dumps({'status': 'APPLYING'}))
            return result
        inode = os.stat(run).st_ino
        real_flock = fcntl.flock

        def no_locks_on_runs(fd, operation):
            if os.fstat(fd).st_ino == inode:
                raise OSError(errno.ENOLCK, 'no locks available')  # the file system of the run has none
            return real_flock(fd, operation)
        with mock.patch.object(run_store, 'walk', side_effect=apply_begins), \
                mock.patch.object(run_store.fcntl, 'flock', side_effect=no_locks_on_runs):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, [row['id'] for row in document['skipped']]), (0, [run.name]))
        self.assertTrue((run / 'result.json').exists() and (run / 'workspace').is_dir())
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])


class TwoPrunesTests(Case):
    def test_a_second_prune_in_the_same_results_directory_is_refused_whatever_its_lease(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        other = Store(self.top)
        other.lease = self.top / 'second-lease'
        other.lease.write_text('')
        os.chmod(other.lease, 0o600)
        fd = os.open(self.store.results, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the first prune's lock on the results directory
        before = tree(self.store.results)
        code, document, out, err = other.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['reason']), (2, 'BLOCKED', 'run-busy'))
        self.assertEqual(tree(self.store.results), before)

    def test_a_hidden_run_is_not_touched_by_a_prune_that_does_not_hold_the_directory(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        husk = self.store.results / ('.pruning-' + 'b' * 32)
        husk.mkdir()
        (husk / 'x').write_text('x')
        fd = os.open(self.store.results, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(code, 2)
        self.assertTrue((husk / 'x').exists())

    def test_the_rename_back_of_a_second_prune_cannot_leave_an_empty_directory_with_a_run_name(self):
        # Two prunes under two leases, started in the window between the rename and the removal of the seal.
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        first = Store(self.top)
        second = Store(self.top)
        second.lease = self.top / 'second-lease'
        second.lease.write_text('')
        os.chmod(second.lease, 0o600)
        real = os.unlink
        results = {}

        def window(name, **kw):
            if name == 'result.json' and 'second' not in results:
                results['second'] = second.prune('--keep', '0', '--yes')
            return real(name, **kw)
        with mock.patch.object(run_store.os, 'unlink', side_effect=window):
            code, document, out, err = first.prune('--keep', '0', '--yes')
        self.assertEqual(results['second'][1]['reason'], 'run-busy')
        for run in runs[:2]:
            self.assertFalse(run.exists())
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])
        self.assertEqual(sorted(self.store.names()), sorted([runs[2].name, 'latest']))


if __name__ == '__main__':
    unittest.main()
