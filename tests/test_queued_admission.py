"""Real local flock/signal boundaries; no Docker, endpoint, keys or participant."""
import contextlib
import errno
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'skill/scripts'))
import ownership_registry
import resources


class QueuedAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.handler = signal.getsignal(signal.SIGALRM)
        self.timer = signal.getitimer(signal.ITIMER_REAL)
        self.mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
        self.assertEqual(self.timer, (0.0, 0.0))
        self.assertNotIn(signal.SIGALRM, self.mask)
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name)/'lease'
        self.children = []

    def tearDown(self):
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, self.handler)
        signal.pthread_sigmask(signal.SIG_SETMASK, self.mask)
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=3)
        self.temporary.cleanup()

    def holder(self, duration=3):
        code = ('import fcntl,sys,time\n'
                'with open(sys.argv[1],"a+") as h:\n'
                ' fcntl.flock(h,fcntl.LOCK_EX)\n'
                ' print("held",flush=True)\n'
                ' time.sleep(float(sys.argv[2]))\n')
        child = subprocess.Popen([sys.executable, '-I', '-B', '-c', code,
                                  str(self.path), str(duration)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.children.append(child)
        self.assertEqual(child.stdout.readline(), 'held\n')
        return child

    def assert_restored(self, handler):
        self.assertIs(signal.getsignal(signal.SIGALRM), handler)
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, set()), self.mask)

    def assert_timer_arms(self, arm, expected):
        self.assertEqual(len(arm.call_args_list), len(expected))
        for call, remaining in zip(arm.call_args_list, expected):
            timer, seconds = call.args
            self.assertEqual(timer, signal.ITIMER_REAL)
            self.assertAlmostEqual(seconds, remaining)

    def test_kernel_queue_acquires_once_same_fd_and_registry_custody(self):
        child = self.holder(.12)
        original = resources.fcntl.flock
        calls = []
        def observed(fd, operation):
            calls.append((fd, operation))
            return original(fd, operation)
        arms = []
        arm = signal.setitimer
        def armed(which, seconds, *rest):
            arms.append((seconds, time.monotonic()))
            return arm(which, seconds, *rest)
        entered = time.monotonic()
        with mock.patch.object(resources.fcntl, 'flock', side_effect=observed), \
             mock.patch.object(signal, 'setitimer', side_effect=armed):
            with resources.admission_lock(self.path, 1) as registry:
                self.assertIs(ownership_registry.CURRENT.get(), registry)
                self.assertEqual(registry.lease_fd, calls[0][0])
                with self.assertRaises(BlockingIOError), self.path.open('a+') as other:
                    original(other, fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.assertIsNone(ownership_registry.CURRENT.get())
        self.assertEqual([operation for _, operation in calls], [fcntl.LOCK_EX, fcntl.LOCK_UN])
        self.assertEqual(child.wait(timeout=120), 0)
        # The alarm was armed for the whole wait that was asked for, less only the time already spent.
        seconds, at = arms[0]
        self.assertLessEqual(seconds, 1)
        self.assertGreaterEqual(seconds, 1 - (at - entered) - .001)
        self.assert_restored(self.handler)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_timeout_closes_fd_without_later_acquisition(self):
        child = self.holder()
        with mock.patch.object(resources.fcntl, 'flock', wraps=fcntl.flock) as flock, \
             mock.patch.object(signal, 'setitimer', wraps=signal.setitimer) as arm, \
             self.assertRaises(resources.AdmissionError) as caught:
            with resources.admission_lock(self.path, .05):
                self.fail('expired waiter entered')
        self.assertEqual(caught.exception.reason, 'host-admission-busy')
        self.assertLessEqual(arm.call_args_list[0].args[1], .05)
        fd, operation = flock.call_args.args
        self.assertEqual(operation, fcntl.LOCK_EX)
        with self.assertRaises(OSError) as closed:
            os.fstat(fd)
        self.assertEqual(closed.exception.errno, errno.EBADF)
        self.assertIsNone(child.poll(), 'the waiter must time out while the owner still holds the lock')
        child.terminate()
        child.wait(timeout=3)
        with resources.admission_lock(self.path):
            pass
        self.assert_restored(self.handler)

    def test_earlier_outer_error_propagates_same_instance(self):
        self.holder()
        for error in (RuntimeError('outer'), OSError('outer'), KeyboardInterrupt()):
            with self.subTest(kind=type(error).__name__):
                def outer(_signum, _frame):
                    raise error
                signal.signal(signal.SIGALRM, outer)
                # The alarm is armed inside the block: on a stalled host it may fire before the wait begins.
                with self.assertRaises(type(error)) as caught:
                    signal.setitimer(signal.ITIMER_REAL, .03)
                    with resources.admission_lock(self.path, .3):
                        self.fail('outer expired')
                self.assertIs(caught.exception, error)
                self.assert_restored(outer)
                self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_later_outer_deadline_not_reset_by_inner_timeout(self):
        now = 100.0
        events = []
        def outer(_signum, _frame):
            events.append(now)
        signal.signal(signal.SIGALRM, outer)
        def delayed_flock(_fd, operation):
            nonlocal now
            self.assertEqual(operation, fcntl.LOCK_EX)
            now += .08
            signal.getsignal(signal.SIGALRM)(signal.SIGALRM, None)
        with mock.patch.object(resources, 'time', mock.Mock(monotonic=lambda: now)), \
             mock.patch.object(signal, 'getitimer', return_value=(.18, 0)), \
             mock.patch.object(signal, 'setitimer') as arm, \
             mock.patch.object(resources.fcntl, 'flock', side_effect=delayed_flock), \
             self.assertRaises(resources.AdmissionError) as caught:
            resources._queued_flock(-1, .05)
        self.assertEqual(caught.exception.reason, 'host-admission-busy')
        self.assert_timer_arms(arm, (.05, 0, .10))
        self.assert_restored(outer)
        self.assertEqual(events, [])

    def test_success_preserves_outer_timer_inside_body(self):
        now = 100.0
        events = []
        def outer(_signum, _frame):
            events.append(now)
        signal.signal(signal.SIGALRM, outer)
        real_flock = fcntl.flock
        def elapsed_flock(fd, operation):
            nonlocal now
            real_flock(fd, operation)
            if operation == fcntl.LOCK_EX:
                now += .05
        with mock.patch.object(resources, 'time', mock.Mock(wraps=time, monotonic=lambda: now)), \
             mock.patch.object(signal, 'getitimer', return_value=(.17, 0)), \
             mock.patch.object(signal, 'setitimer') as arm, \
             mock.patch.object(resources.fcntl, 'flock', side_effect=elapsed_flock):
            with resources.admission_lock(self.path, .5):
                self.assert_restored(outer)
                self.assert_timer_arms(arm, (.17, 0, .12))
                now += arm.call_args.args[1]
                signal.getsignal(signal.SIGALRM)(signal.SIGALRM, None)
                self.assertEqual(len(events), 1)
                self.assertAlmostEqual(events[0], 100.17)

    def test_returning_earlier_outer_callback_fires_once(self):
        self.holder()
        events = []
        def outer(_signum, _frame):
            events.append(True)
        signal.signal(signal.SIGALRM, outer)
        signal.setitimer(signal.ITIMER_REAL, .025)
        with self.assertRaises(resources.AdmissionError) as caught:
            with resources.admission_lock(self.path, .08):
                self.fail('busy')
        self.assertEqual(caught.exception.reason, 'host-admission-busy')
        self.assertEqual(events, [True])
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))
        self.assert_restored(outer)

    def test_acquisition_restore_race_delivers_outer_before_body(self):
        error = RuntimeError('outer restore')
        def outer(_signum, _frame):
            raise error
        signal.signal(signal.SIGALRM, outer)
        original = resources.fcntl.flock
        def delayed(fd, operation):
            original(fd, operation)
            if operation == fcntl.LOCK_EX:
                signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
                time.sleep(.04)
        with mock.patch.object(resources.fcntl, 'flock', side_effect=delayed):
            with self.assertRaises(RuntimeError) as caught:
                signal.setitimer(signal.ITIMER_REAL, .02)
                with resources.admission_lock(self.path, .4):
                    self.fail('expired outer entered body')
        self.assertIs(caught.exception, error)
        self.assert_restored(outer)
        with resources.admission_lock(self.path):
            pass

    def test_sigint_interrupt_preserves_outer_and_does_not_acquire_later(self):
        # A runner started as a shell background job inherits SIGINT ignored, and
        # Python leaves it ignored, so install the handler that raises KeyboardInterrupt.
        self.addCleanup(signal.signal, signal.SIGINT,
                        signal.signal(signal.SIGINT, signal.default_int_handler))
        # SIGINT goes to the waiter once it is queued in flock, and the holder is
        # released only after the interrupt, so thread scheduling cannot decide
        # whether the waiter acquires first.
        child = self.holder()
        def outer(_signum, _frame):
            self.fail('later outer should not fire')
        signal.signal(signal.SIGALRM, outer)
        signal.setitimer(signal.ITIMER_REAL, 10)
        original = resources.fcntl.flock
        waiter, gate, queued = threading.get_ident(), threading.Lock(), threading.Event()
        def queue(fd, operation):
            if operation != fcntl.LOCK_EX:
                return original(fd, operation)
            queued.set()
            try:
                return original(fd, operation)
            finally:
                with gate:
                    queued.clear()
        def interrupt():
            if queued.wait(5):
                time.sleep(.05)  # let the waiter enter the blocking syscall
                with gate:  # never signal a waiter that has already left flock
                    if queued.is_set():
                        signal.pthread_kill(waiter, signal.SIGINT)
        interrupter = threading.Thread(target=interrupt)
        interrupter.start()
        try:
            with mock.patch.object(resources.fcntl, 'flock', side_effect=queue):
                with self.assertRaises(KeyboardInterrupt):
                    with resources.admission_lock(self.path, 5):
                        self.fail('interrupted waiter entered')
        finally:
            interrupter.join()
        self.assert_restored(outer)
        self.assertGreater(signal.getitimer(signal.ITIMER_REAL)[0], 5)
        signal.setitimer(signal.ITIMER_REAL, 0)
        child.terminate(); child.wait(timeout=1)
        with resources.admission_lock(self.path):
            pass

    def test_unsafe_contexts_never_call_blocking_flock(self):
        def outer(_signum, _frame):
            pass
        for kind in ('periodic', 'ignored', 'blocked', 'interrupt_blocked', 'pending', 'thread'):
            with self.subTest(kind=kind):
                signal.signal(signal.SIGALRM, outer)
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.pthread_sigmask(signal.SIG_SETMASK, self.mask)
                stack = contextlib.ExitStack()
                if kind == 'periodic': signal.setitimer(signal.ITIMER_REAL, 5, 1)
                if kind == 'ignored':
                    signal.signal(signal.SIGALRM, signal.SIG_IGN)
                    signal.setitimer(signal.ITIMER_REAL, 5)
                if kind == 'blocked': signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
                if kind == 'interrupt_blocked': signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
                if kind == 'pending': stack.enter_context(mock.patch.object(signal, 'sigpending', return_value={signal.SIGALRM}))
                if kind == 'thread': stack.enter_context(mock.patch.object(resources.threading, 'current_thread', return_value=object()))
                with stack, mock.patch.object(resources.fcntl, 'flock') as flock:
                    with self.assertRaises(resources.AdmissionError) as caught:
                        with resources.admission_lock(self.path, .1):
                            self.fail('unsafe context entered')
                    self.assertEqual(caught.exception.reason, 'admission-lock-unavailable')
                    flock.assert_not_called()
                signal.setitimer(signal.ITIMER_REAL, 0)
        signal.pthread_sigmask(signal.SIG_SETMASK, self.mask)

    def test_interrupt_at_restore_entry_still_restores_timer_handler_and_fd(self):
        self.interrupted_mask_boundary(2)

    def test_interrupt_at_install_entry_restores_original_mask_and_timer(self):
        self.interrupted_mask_boundary(1)

    def interrupted_mask_boundary(self, fail_at):
        def outer(_signum, _frame):
            self.fail('later outer should not fire')
        signal.signal(signal.SIGALRM, outer)
        # Far longer than the wait, so what is left of it shows that the timer was put back.
        armed_at = time.monotonic()
        signal.setitimer(signal.ITIMER_REAL, 60)
        original = signal.pthread_sigmask
        blocks = []
        error = KeyboardInterrupt()
        def interrupt_once(operation, mask):
            result = original(operation, mask)
            if operation == signal.SIG_BLOCK and signal.SIGALRM in mask:
                blocks.append(True)
                if len(blocks) == fail_at:
                    raise error
            return result
        with mock.patch.object(signal, 'pthread_sigmask', side_effect=interrupt_once):
            with self.assertRaises(KeyboardInterrupt) as caught:
                with resources.admission_lock(self.path, .3):
                    self.fail('interrupted restoration entered body')
        self.assertIs(caught.exception, error)
        self.assert_restored(outer)
        # Nothing but the time that passed may be missing from it, however long that was.
        left = signal.getitimer(signal.ITIMER_REAL)[0]
        self.assertGreaterEqual(left, 60 - (time.monotonic() - armed_at) - .05)
        signal.setitimer(signal.ITIMER_REAL, 0)
        with resources.admission_lock(self.path):
            pass

    def test_zero_wait_never_touches_alarm_or_blocking_flock(self):
        child = self.holder()
        with mock.patch.object(signal, 'setitimer', side_effect=AssertionError('timer touched')):
            with self.assertRaises(resources.AdmissionError) as caught:
                with resources.admission_lock(self.path):
                    self.fail('busy')
        self.assertEqual(caught.exception.reason, 'host-admission-busy')
        child.terminate(); child.wait(timeout=1)


if __name__ == '__main__':
    unittest.main()
