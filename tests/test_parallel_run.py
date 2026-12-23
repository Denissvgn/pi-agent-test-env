"""The test runner in several processes: the same tests and closing lines as in one, and no way to pass by losing a file.

Every check runs tools/run_tests.py on a small synthetic suite, as tests/test_run_tests.py does.
"""
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
for directory in (TESTS, TESTS.parent / 'tools'):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
import build_release  # noqa: E402
import docker_ci  # noqa: E402
import parallel_run  # noqa: E402
import run_tests  # noqa: E402
import test_publishing  # noqa: E402
import test_run_tests as runner  # noqa: E402
import verify_release  # noqa: E402

DEADLINE = 60


def module(body):
    return textwrap.dedent(body).lstrip()


# Appends a line per run of a file to $MARKS, so that a test can count how often each file ran and in which process.
MARK = module('''
    import os, sys, time, unittest
    from pathlib import Path
    MARKS = Path(os.environ['MARKS'])
    def mark(name, value=''):
        with open(MARKS / name, 'a') as stream:
            stream.write(f'{os.getpid()} {value}'.strip() + '\\n')
    def await_mark(name, seconds=60):
        deadline = time.monotonic() + seconds
        while not (MARKS / name).exists():
            if time.monotonic() > deadline:
                raise AssertionError(f'{name} never appeared')
            time.sleep(0.01)
''')


def marked(body):
    return MARK + module(body)


# Two files that each need the other to be running: they pass only when two processes run them at the same time.
def meeting(own, other):
    return marked(f'''
        class Meets(unittest.TestCase):
            def test_it(self):
                mark('{own}')
                await_mark('{other}')
    ''')


def exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class ProcessCase(runner.RunnerCase):
    def setUp(self):
        super().setUp()
        self.marks = self.root / 'marks'
        self.marks.mkdir()

    def environment(self, **extra):
        return super().environment(MARKS=str(self.marks), **extra)

    def marked_by(self, name):
        path = self.marks / name
        return path.read_text().split('\n')[:-1] if path.exists() else []

    def parallel(self, processes=3, *args):
        return self.run_runner('--processes', str(processes), *args)


def closing(stderr):
    """The lines that the release verifier, the container runner and a reader of a log rely on."""
    ran = re.findall(r'(?m)^Ran (\d+) tests? in [\d.]+s$', stderr)
    verdict = re.findall(r'(?m)^(?:OK|FAILED|NO TESTS RAN)(?: \(.*\))?$', stderr)
    skipped = stderr[stderr.index('Skipped tests ('):]
    headers = sorted(re.findall(r'(?m)^(?:ERROR|FAIL|UNEXPECTED SUCCESS): .*$', stderr))
    return ran, verdict, skipped, headers


class SameAsOneProcessTests(ProcessCase):
    FILES = {
        'test_passes.py': '''
            class Passes(unittest.TestCase):
                def test_one(self):
                    mark('test_passes.py')
                def test_two(self):
                    """A test with a description."""
        ''',
        'test_skips.py': '''
            mark('test_skips.py')
            class Skips(unittest.TestCase):
                def test_skip(self):
                    self.skipTest('a reason')
                def test_part(self):
                    for number in range(3):
                        with self.subTest(number=number):
                            if number:
                                self.skipTest(f'part {number}')
        ''',
        'test_fails.py': '''
            mark('test_fails.py')
            class Fails(unittest.TestCase):
                def test_fails(self):
                    """A failing test with a description."""
                    self.fail('broken on purpose')
                def test_errs(self):
                    raise ValueError('error on purpose')
                def test_parts(self):
                    for number in range(3):
                        with self.subTest(number=number):
                            self.assertEqual(number, 0)
                @unittest.expectedFailure
                def test_expected(self):
                    self.fail('expected')
                @unittest.expectedFailure
                def test_unexpected(self):
                    pass
        ''',
        'test_fixtures.py': '''
            def setUpModule():
                mark('test_fixtures.py')
            def tearDownModule():
                mark('torn-down')
            class NoClass(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise RuntimeError('no fixture')
                def test_never(self):
                    pass
        ''',
        'test_absent_module.py': '''
            mark('test_absent_module.py')
            import there_is_no_such_module
        ''',
    }

    def setUp(self):
        super().setUp()
        for name, body in self.FILES.items():
            self.add(name, marked(body))

    def test_tests_skips_failures_closing_lines_and_exit_status_are_those_of_one_process(self):
        one = self.parallel(1)
        for name in self.marks.iterdir():
            name.unlink()
        several = self.parallel(3)
        self.assertEqual((one.returncode, several.returncode), (1, 1), several.stderr)
        self.assertEqual(closing(several.stderr), closing(one.stderr))
        ran, verdict, skipped, headers = closing(several.stderr)
        self.assertEqual((len(ran), len(verdict), several.stderr.count('Skipped tests (')), (1, 1, 1), several.stderr)
        self.assertEqual(skipped.count('reason'), 1)
        self.assertIn('ERROR: setUpClass (test_fixtures.NoClass)', headers)
        self.assertIn('broken on purpose', several.stderr)
        self.assertIn('there_is_no_such_module', several.stderr)
        self.assertEqual(len(self.marked_by('torn-down')), 1)

    def test_every_file_runs_exactly_once(self):
        for name in self.FILES:
            (self.suite / name).unlink()
        names = [f'test_{number:02}.py' for number in range(12)]
        for name in names:
            self.add(name, marked(f'''
                class Once(unittest.TestCase):
                    def test_it(self):
                        mark('{name}')
            '''))
        done = self.parallel(4)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual({path.name: len(self.marked_by(path.name)) for path in self.marks.iterdir()},
                         dict.fromkeys(names, 1))
        lines = re.findall(r'(?m)^(test\w*\.py): 1 tests in .* \(\d+/12\)$', done.stderr)
        self.assertEqual(sorted(lines), names, done.stderr)
        self.assertRegex(done.stderr, r'(?m)^Ran 12 tests in')

    def test_skips_above_the_ceiling_fail_as_in_one_process(self):
        for name in self.FILES:
            (self.suite / name).unlink()
        self.add('test_a.py', runner.skipping(2))
        self.add('test_b.py', runner.skipping(2))
        self.write_ceilings(3)
        done = self.parallel(2)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertRegex(done.stderr, r'(?m)^OK \(skipped=4\)$')
        self.assertIn('4 tests were skipped, more than the 3 that', done.stderr)
        self.write_ceilings(4)
        self.assertEqual(self.parallel(2).returncode, 0)

    def test_the_fast_tier_runs_only_its_files_and_no_tests_is_a_failure(self):
        for name in self.FILES:
            (self.suite / name).unlink()
        self.assertEqual(self.parallel(3).returncode, 1)
        self.add('test_quick.py', runner.PASSING)
        self.add('test_other.py', marked('''
            class Other(unittest.TestCase):
                def test_it(self):
                    self.fail('not in the fast tier')
        '''))
        (self.suite / 'fast-tier.txt').write_text('test_quick.py\n')
        fast = self.parallel(2, '--tier', 'fast')
        self.assertEqual(fast.returncode, 0, fast.stderr)
        self.assertIn('Ran 1 test in', fast.stderr)

    def test_files_that_the_fast_tier_does_not_list_start_first_and_the_list_drops_none(self):
        for name in self.FILES:
            (self.suite / name).unlink()
        for name in ('test_a.py', 'test_b.py', 'test_c.py'):
            self.add(name, marked(f'''
                class Orders(unittest.TestCase):
                    def test_it(self):
                        mark('order', '{name}')
            '''))
        (self.suite / 'fast-tier.txt').write_text('test_a.py\ntest_gone.py\ntest_b.py\n')
        processes = self.parallel(1)
        self.assertEqual(processes.returncode, 0, processes.stderr)
        (self.marks / 'order').unlink()
        first = parallel_run.ParallelSuite(self.suite, ['test_a.py', 'test_b.py', 'test_c.py'], 2, False, {},
                                           first=run_tests.started_first(self.suite))
        self.assertEqual(list(first.queue), ['test_c.py', 'test_a.py', 'test_b.py'])
        done = self.parallel(2)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(line.split()[1] for line in self.marked_by('order')), ['test_a.py', 'test_b.py', 'test_c.py'])

    def test_options(self):
        for args in (('--processes', '0'), ('--processes', '2', '--write-fast-tier'),
                     ('--processes', '2', '--measure', str(self.root / 'durations.json'))):
            with self.subTest(args=args):
                self.assertEqual(self.run_runner(*args).returncode, 2)


class ProcessTests(ProcessCase):
    def test_files_run_at_the_same_time_each_process_with_its_own_home_group_and_the_guards_of_every_file(self):
        check = '''
            class Sealed(unittest.TestCase):
                def test_it(self):
                    home = Path(os.environ['HOME'])
                    assert home.is_dir() and list(home.iterdir()) == [], list(home.iterdir())
                    mark('home', home)
                    assert os.getsid(0) == os.getpid() == os.getpgrp()
                    assert os.environ['GUARD_INSTALLED'] == '1'
                    assert sys.path[1:].count(sys.path[0]) == 0 and Path.cwd() == Path(sys.argv[0]).parents[1]
        '''
        self.add('test_a.py', meeting('a', 'b') + module(check))
        self.add('test_b.py', meeting('b', 'a') + module(check.replace('class Sealed', 'class Again')))
        self.add('test_z_guard.py', module('''
            import os, unittest
            os.environ['GUARD_INSTALLED'] = '1'
        '''))
        done = self.parallel(2)
        self.assertEqual(done.returncode, 0, done.stderr)
        (first,), (second,) = self.marked_by('a'), self.marked_by('b')
        self.assertNotEqual(first, second)
        homes = [line.split(' ', 1)[1] for line in self.marked_by('home')]
        self.assertEqual(len(set(homes)), 2, homes)
        self.assertFalse(any(Path(home).exists() for home in homes))

    def test_sigint_has_its_default_handler_in_the_processes_also_under_a_background_job(self):
        self.add('test_sealed.py', runner.EnvironmentTests.SEALED)
        self.add('test_passes.py', runner.PASSING)
        env = self.environment(CALLER_HOME=str(self.root / 'caller-home'), **runner.EnvironmentTests.CALLER_VARIABLES)
        for shell in (False, True):
            with self.subTest(shell=shell):
                done = self.run_runner('--processes', '2', env=env, shell=shell)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertRegex(done.stderr, r'(?m)^Ran 4 tests in')

    def test_each_file_starts_in_the_same_directory_whatever_the_file_before_it_left(self):
        self.add('test_a_leaves.py', marked('''
            import tempfile
            class Leaves(unittest.TestCase):
                def test_it(self):
                    await_mark('holding')  # the other process has its file, so this one takes the last
                    with tempfile.TemporaryDirectory() as removed:
                        os.chdir(removed)
        '''))
        self.add('test_b_holds.py', marked('''
            class Holds(unittest.TestCase):
                def test_it(self):
                    mark('holding')
                    await_mark('after')
        '''))
        self.add('test_c_after.py', marked('''
            class After(unittest.TestCase):
                def test_it(self):
                    mark('after')
                    assert Path.cwd() == Path(sys.argv[0]).parents[1]
        '''))
        done = self.parallel(2)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_signal_to_the_process_group_of_one_test_does_not_reach_the_others(self):
        self.add('test_a_sends.py', marked('''
            import signal
            class Sends(unittest.TestCase):
                def test_it(self):
                    await_mark('waiting')
                    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
                    try:
                        os.killpg(os.getpgrp(), signal.SIGINT)
                    finally:
                        signal.signal(signal.SIGINT, before)
                    mark('sent')
        '''))
        self.add('test_b_waits.py', marked('''
            class Waits(unittest.TestCase):
                def test_it(self):
                    mark('waiting')
                    await_mark('sent')
                    time.sleep(0.2)
        '''))
        done = self.parallel(2)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_output_of_the_files_is_handed_on_file_by_file_and_to_the_same_stream(self):
        for own, other in (('a', 'b'), ('b', 'a')):
            self.add(f'test_{own}.py', meeting(own, other) + module(f'''
                class Speaks(unittest.TestCase):
                    def test_it(self):
                        for number in range(200):
                            print('{own} out', number, flush=True)
                            print('{own} err', number, file=sys.stderr, flush=True)
                        subprocess.run([sys.executable, '-c', 'print("{own} from a child")'], check=True)
                        sys.stderr.write('{own} without a newline')
                import subprocess
            '''))
        done = self.parallel(2)
        self.assertEqual(done.returncode, 0, done.stderr)
        for own in 'ab':
            self.assertIn(f'{own} from a child\n', done.stdout)
            self.assertNotIn(f'{own} err', done.stdout)
            block = ''.join(f'{own} err {number}\n' for number in range(200))
            self.assertIn(block + f'{own} without a newline\n', done.stderr)
        self.assertEqual(done.stdout.count(' out '), 400)

    def test_verbose_names_every_test(self):
        self.add('test_passes.py', runner.PASSING)
        done = self.parallel(2, '-v')
        self.assertIn('test_it (test_passes.Passes.test_it) ... ok', done.stderr)


class LostFileTests(ProcessCase):
    def assertFailsNaming(self, done, name, *fragments):
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertRegex(done.stderr, rf'(?m)^ERROR: .*{re.escape(name)}')
        self.assertRegex(done.stderr, r'(?m)^FAILED \(')
        self.assertNotRegex(done.stderr, r'(?m)^OK\b')
        for fragment in fragments:
            self.assertIn(fragment, done.stderr)

    def dying(self, statement):
        self.add('test_dies.py', marked(f'''
            import signal
            class Dies(unittest.TestCase):
                def test_it(self):
                    {statement}
        '''))
        for name in ('test_x.py', 'test_y.py'):
            self.add(name, marked(f'''
                class Stays(unittest.TestCase):
                    def test_it(self):
                        mark('{name}')
            '''))

    def test_a_process_that_dies_fails_the_run_and_names_the_file_and_the_others_still_run(self):
        for statement, end in (('os._exit(3)', 'exit status 3'), ('os._exit(0)', 'exit status 0'),
                               ('os.kill(os.getpid(), signal.SIGKILL)', 'signal 9 (SIGKILL)'),
                               ('raise KeyboardInterrupt', 'signal 2 (SIGINT)')):
            with self.subTest(statement=statement):
                for name in self.marks.iterdir():
                    name.unlink()
                self.dying(statement)
                done = self.parallel(2)
                self.assertFailsNaming(done, 'test_dies.py', f'ended with {end} before it reported a result')
                self.assertEqual((len(self.marked_by('test_x.py')), len(self.marked_by('test_y.py'))), (1, 1))

    def test_files_that_no_process_is_left_to_run_are_named(self):
        for number in range(5):
            self.add(f'test_{number}.py', marked('''
                class Dies(unittest.TestCase):
                    def test_it(self):
                        os._exit(3)
            '''))
        done = self.parallel(2)
        self.assertFailsNaming(done, 'test files that were not run',
                               'No result came from these files:\ntest_2.py\ntest_3.py\ntest_4.py\n')
        self.assertFailsNaming(done, 'test_0.py')
        self.assertFailsNaming(done, 'test_1.py')

    def test_a_file_that_cannot_be_imported_is_named_once(self):
        for body in ('def broken(:\n', "raise RuntimeError('at import')\n"):
            with self.subTest(body=body):
                self.add('test_broken.py', body)
                self.add('test_passes.py', runner.PASSING)
                done = self.parallel(3)
                self.assertFailsNaming(done, 'test_broken.py', 'This file cannot be imported', 'test files that were not run')
                self.assertEqual(done.stderr.count('This file cannot be imported'), 1, done.stderr)
                self.assertEqual(self.parallel(1).returncode, 1)

    def test_a_process_that_dies_while_importing_names_the_file(self):
        self.add('test_exits.py', 'import os\nos._exit(4)\n')
        self.add('test_passes.py', runner.PASSING)
        done = self.parallel(2)
        self.assertFailsNaming(done, 'test_exits.py', 'ended with exit status 4 while importing this file')

    def test_a_process_that_ends_badly_after_its_last_file_fails_the_run_and_names_its_files(self):
        self.add('test_late.py', module('''
            import atexit, os, unittest
            class Late(unittest.TestCase):
                def test_it(self):
                    atexit.register(os._exit, 5)
        '''))
        self.add('test_passes.py', runner.PASSING)
        done = self.parallel(2)
        self.assertFailsNaming(done, 'test_late.py', 'ended with exit status 5')

    def test_a_file_that_runs_twice_fails_the_run_and_is_named(self):
        # A forked child that does not end with the test goes on as a second copy of its process.
        self.add('test_forks.py', module('''
            import os, signal, unittest
            class Forks(unittest.TestCase):
                def test_it(self):
                    signal.alarm(60)
                    child = os.fork()
                    if child:
                        os.waitpid(child, 0)
        '''))
        done = self.parallel(2)
        self.assertFailsNaming(done, 'test_forks.py', 'The result of this file was reported twice.')

    def test_a_result_reported_twice_or_by_the_wrong_process_fails_the_run(self):
        suite = parallel_run.ParallelSuite(self.suite, ['test_a.py', 'test_b.py'], 2, False, {})
        suite.result = unittest.TextTestResult(parallel_run.Lines(io.StringIO()), True, 0)
        worker = mock.Mock(current='test_a.py', finished=[])
        worker.out.new_text.return_value = worker.err.new_text.return_value = ''
        report = dict(file='test_a.py', run=1, seconds=0.1, failures=[], errors=[], skipped=[], expected=[], unexpected=[])
        with mock.patch.object(suite, 'give'):
            suite.record(worker, report)
            self.assertTrue(suite.result.wasSuccessful())
            self.assertFalse(suite.stopped)
            worker.current = 'test_a.py'
            suite.record(worker, report)
            self.assertEqual((suite.result.testsRun, suite.stopped), (1, True))
            worker.current = 'test_a.py'
            suite.record(worker, dict(report, file='test_b.py'))
        self.assertEqual([(str(test), text.strip()) for test, text in suite.result.errors],
                         [('test_a.py', 'The result of this file was reported twice.'),
                          ('test_b.py', 'A result of this file came from a process that was running test_a.py.')])
        self.assertEqual(suite.reported, {'test_a.py'})


class CallerTests(ProcessCase):
    """The release verifier and the container runner ask for the processes and read a parallel run."""

    def parallel_log(self):
        self.add('test_passes.py', runner.PASSING)
        self.add('test_skips.py', runner.skipping(2))
        done = self.parallel(2)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stderr

    def test_the_release_verifier_passes_the_processes_on_and_reads_the_result(self):
        log = self.parallel_log()
        repository = test_publishing.PublishingTests().copied_repository(self.root.resolve())
        archives = self.root.resolve() / 'archives'
        build_release.build(archives, repository, candidate=True)
        for processes, asked in ((3, ['--processes', '3']), (1, [])):
            commands = []

            def run(argv, cwd, timeout=180):
                tests = str(argv[1]).endswith('run_tests.py')
                if tests:
                    commands.append(argv[2:])
                return {'command': argv, 'exit_code': 0, 'stdout': '', 'stderr': log if tests else ''}

            report = self.root.resolve() / f'report-{processes}.json'
            with mock.patch.object(verify_release, 'run', side_effect=run):
                result = verify_release.verify(archives, report, repository, test_processes=processes)
            self.assertEqual(commands, [['-v', *asked]])
            self.assertEqual((result['tests_run'], result['tests_skipped'], result['test_processes']), (3, 2, processes))
        for value in (0, -1, True, 1.5, '2'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'positive integer'):
                verify_release.verify(archives, self.root / 'unwritten.json', repository, test_processes=value)

    def test_the_container_runner_passes_the_processes_on_and_reads_the_result(self):
        log = self.parallel_log()
        identity = {'Os': 'linux', 'Architecture': 'arm64', 'Id': 'sha256:image'}
        for processes, asked in ((4, ['--processes', '4']), (1, [])):
            commands = []

            def container(image, platform, source, limits, argv, timeout):
                commands.append(argv)
                return {'command': argv, 'exit_code': 0, 'seconds': 0, 'stdout': 'Python 3.14.0\nv24.0.0', 'stderr': log}

            with tempfile.TemporaryDirectory() as temporary, \
                 mock.patch.object(docker_ci, 'docker', return_value=json.dumps([identity])), \
                 mock.patch.object(docker_ci, 'stage', side_effect=lambda place: place.mkdir() or place), \
                 mock.patch.object(docker_ci, 'container', side_effect=container):
                result = docker_ci.run('image', Path(temporary) / 'report.json', platform='linux/arm64', processes=processes)
            self.assertIn(['python3', 'tools/run_tests.py', *asked], commands)
            job, = [row for row in result['jobs'] if 'tests_run' in row]
            self.assertEqual((job['tests_run'], job['verdict'], result['test_processes']), (3, 'OK (skipped=2)', processes))


class EndingTests(ProcessCase):
    """Each file starts a child and a child in a session of its own, as some tests do, then waits for a long time."""

    HANGS = '''
        import signal, subprocess
        signal.alarm(120)  # no handler: ends this process should the runner fail to
        SLEEPS = [sys.executable, '-c', 'import signal, time; signal.alarm(120); time.sleep(120)']
        class Hangs(unittest.TestCase):
            def test_it(self):
                children = [subprocess.Popen(SLEEPS), subprocess.Popen(SLEEPS, start_new_session=True)]
                grandchild = subprocess.Popen(
                    [sys.executable, '-c', 'import signal, subprocess, sys; signal.alarm(120); '
                     'p = subprocess.Popen(sys.argv[1:], start_new_session=True); print(p.pid, flush=True); p.wait()', *SLEEPS],
                    stdout=subprocess.PIPE, text=True, start_new_session=True)
                pids = [os.getpid(), grandchild.pid, int(grandchild.stdout.readline()), *(child.pid for child in children)]
                (MARKS / NAME).write_text(' '.join(map(str, pids)))
                time.sleep(120)
    '''

    def start(self, **options):
        for name in ('one', 'two'):
            self.add(f'test_{name}.py', marked(f"NAME = '{name}'\n" + textwrap.dedent(self.HANGS)))
        process = subprocess.Popen(
            [sys.executable, str(runner.RUNNER), '--tests-dir', str(self.suite), '--processes', '2'],
            env=self.environment(), cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **options)
        self.addCleanup(process.wait)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.kill)
        self.wait_for(lambda: all((self.marks / name).exists() and len((self.marks / name).read_text().split()) == 5
                                  for name in ('one', 'two')), 'the tests did not start')
        self.pids = [int(pid) for name in ('one', 'two') for pid in (self.marks / name).read_text().split()]
        self.assertEqual(len(set(self.pids)), 10)
        self.assertTrue(all(map(exists, self.pids)))
        return process

    def wait_for(self, condition, message):
        deadline = time.monotonic() + DEADLINE
        while not condition():
            self.assertLess(time.monotonic(), deadline, message)
            time.sleep(0.02)

    def assertAllEnded(self):
        # An orphan stays until its new parent collects it, which takes a moment.
        self.wait_for(lambda: not any(map(exists, self.pids)), 'processes of the run are left')

    def test_an_interrupt_a_termination_and_a_hangup_end_every_process_and_the_runner_by_that_signal(self):
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                process = self.start()
                process.send_signal(signum)
                _, stderr = process.communicate(timeout=DEADLINE)
                self.assertEqual(process.returncode, -signum, stderr)
                self.assertIn(f'run_tests: ended by {signum.name}; running were: test_one.py, test_two.py', stderr)
                self.assertNotRegex(stderr, r'(?m)^OK\b')
                self.assertAllEnded()
                for path in self.marks.iterdir():
                    path.unlink()

    def test_ctrl_c_of_a_terminal_reaches_the_runner_only_and_still_ends_every_process(self):
        process = self.start(start_new_session=True)  # a job of its own, as a shell starts it
        self.assertNotIn(process.pid, {os.getpgid(pid) for pid in self.pids})
        os.killpg(process.pid, signal.SIGINT)  # what a terminal does with Ctrl-C
        _, stderr = process.communicate(timeout=DEADLINE)
        self.assertEqual(process.returncode, -signal.SIGINT, stderr)
        self.assertIn('run_tests: ended by SIGINT', stderr)
        self.assertAllEnded()

    def test_a_caller_that_kills_the_runner_at_its_time_limit_leaves_no_process_and_gets_its_output(self):
        process = self.start()
        process.kill()
        # As subprocess.run does at its time limit; no process of the run may hold the caller's pipes.
        process.communicate(timeout=DEADLINE)
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assertAllEnded()


if __name__ == '__main__':
    unittest.main()
