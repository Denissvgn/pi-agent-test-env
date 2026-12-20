"""`runs prune` against everything that works at the same time, and the report it owes in every ending.

Real processes where the claim is about processes: a child that holds the lock of apply, a real `apply`
that is held open by a hook while a real prune runs, a real prune that is hit by a signal. HOME, XDG and
every path are temporary; no Docker, model or network.
"""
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
from test_runs_command import Case, hold, record_lease, write_record

SCRIPTS = str(fixtures.ROOT / 'scripts')


def child_environment():
    return {'PATH': os.environ['PATH'], 'HOME': os.environ['HOME'], 'XDG_STATE_HOME': os.environ['XDG_STATE_HOME'],
            'PYTHONDONTWRITEBYTECODE': '1'}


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


if __name__ == '__main__':
    unittest.main()
