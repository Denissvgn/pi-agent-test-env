"""The test runner seals the suite against the caller's shell and holds the skip ceiling.

Every check runs tools/run_tests.py as a child process on a small synthetic suite (its --tests-dir), so the repository's
own suite is never started from inside itself.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / 'tools/run_tests.py'
PLATFORM = 'linux' if sys.platform.startswith('linux') else sys.platform
SERIAL = 0


def module(body):
    return textwrap.dedent(body).lstrip()


PASSING = module('''
    import unittest
    class Passes(unittest.TestCase):
        def test_it(self):
            pass
''')


def skipping(count):
    return module('''
        import unittest
        class Skips(unittest.TestCase):
    ''') + ''.join(f"    def test_skip_{n}(self):\n        self.skipTest('reason number {n}')\n" for n in range(count))


class RunnerCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.suite = self.root / 'suite'
        self.suite.mkdir()
        self.write_ceilings(10)

    def write_ceilings(self, count):
        (self.suite / 'expected-skips.json').write_text(json.dumps({'darwin': count, 'linux': count}))

    def add(self, name, source):
        (self.suite / name).write_text(source)

    def fake_node(self, version):
        """A directory with an executable `node` that prints the given version, for PATH."""
        directory = self.root / ('node-' + re.sub(r'\W', '', version or 'none'))
        directory.mkdir(exist_ok=True)
        if version is not None:
            node = directory / 'node'
            node.write_text(f'#!/bin/sh\necho {version}\n')
            node.chmod(stat.S_IRWXU)
        return directory

    def environment(self, **extra):
        home = self.root / 'caller-home'
        home.mkdir(exist_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PI_', 'XDG_'))}
        # The synthetic suites need no Node.js; a stand-in keeps these checks independent of the host's.
        env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE='1',
                   PATH=str(self.fake_node('v24.0.0')) + os.pathsep + os.environ.get('PATH', os.defpath))
        env.update(extra)
        return env

    def run_runner(self, *args, env=None, shell=False):
        env = self.environment() if env is None else env
        command = [sys.executable, str(RUNNER), '--tests-dir', str(self.suite), *args]
        if shell:
            # The exact form of a shell background job: the child starts with SIGINT ignored.
            quoted = ' '.join("'" + part + "'" for part in command)
            command = ['/bin/sh', '-c', f'( {quoted} ) & wait $!']
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=120, cwd=self.root)


class EnvironmentTests(RunnerCase):
    SEALED = module('''
        import os, signal, subprocess, sys, unittest
        from pathlib import Path
        CALLER_HOME = os.environ['CALLER_HOME']
        class Sealed(unittest.TestCase):
            def test_no_variable_of_the_caller_is_left(self):
                for name in os.environ:
                    self.assertFalse(name.startswith(('PI_LAB_', 'PI_SYNTHETIC_', 'XDG_')), name)
                for name in ('PI_BASE_URL', 'PI_MODEL', 'PI_API_KEY', 'SOURCE_DATE_EPOCH'):
                    self.assertNotIn(name, os.environ)

            def test_home_is_a_new_directory_of_the_run(self):
                home = Path(os.environ['HOME'])
                self.assertNotEqual(str(home), CALLER_HOME)
                self.assertTrue(home.is_dir())
                self.assertEqual(list(home.iterdir()), [])

            def test_sigint_has_its_default_handler_here_and_in_children(self):
                self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)
                code = 'import signal; print(signal.getsignal(signal.SIGINT) is signal.default_int_handler)'
                done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
                self.assertEqual(done.stdout.strip(), 'True')
    ''')
    CALLER_VARIABLES = {'PI_LAB_STATE_DIR': '/nonexistent/state', 'PI_LAB_CONFIG_DIR': '/nonexistent/config',
                        'PI_SYNTHETIC_READER_PROVIDER': 'x', 'PI_BASE_URL': 'http://example.invalid/v1', 'PI_MODEL': 'm',
                        'PI_API_KEY': 'invented', 'SOURCE_DATE_EPOCH': '1', 'XDG_STATE_HOME': '/nonexistent/xdg'}

    def test_the_run_is_sealed_against_the_callers_shell_and_home(self):
        self.add('test_sealed.py', self.SEALED)
        env = self.environment(CALLER_HOME=str(self.root / 'caller-home'), **self.CALLER_VARIABLES)
        done = self.run_runner(env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Ran 3 tests', done.stderr)
        # Rosetta, which runs an amd64 image on an arm64 Docker host, keeps its cache in the HOME it is started with.
        self.assertEqual([p for p in (self.root / 'caller-home').rglob('*') if '.cache' not in p.relative_to(self.root / 'caller-home').parts[:1]], [])

    def test_the_run_passes_as_a_shell_background_job(self):
        self.add('test_sealed.py', self.SEALED)
        env = self.environment(CALLER_HOME=str(self.root / 'caller-home'), **self.CALLER_VARIABLES)
        done = self.run_runner(env=env, shell=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Ran 3 tests', done.stderr)

    def test_a_background_job_does_start_with_sigint_ignored(self):
        """The control for the test above: without the runner's reset the child would see SIGINT ignored."""
        code = 'import signal; print(signal.getsignal(signal.SIGINT) == signal.SIG_IGN)'
        done = subprocess.run(['/bin/sh', '-c', f'( {sys.executable} -c "{code}" ) & wait $!'],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), 'True')

    def test_the_portability_tests_leave_the_variables_they_set_unset(self):
        code = ("import os, sys, unittest; sys.path.insert(0, 'tests'); "
                "unittest.main(module='test_portability', exit=False, verbosity=0); "
                "print([n for n in ('PI_BASE_URL', 'PI_MODEL') if n in os.environ])")
        env = self.environment()
        done = subprocess.run([sys.executable, '-c', code], env=env, cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout.strip(), '[]', done.stderr)


class SkipCeilingTests(RunnerCase):
    def test_more_skips_than_the_ceiling_fail_and_every_reason_is_listed(self):
        self.add('test_skips.py', skipping(3))
        self.add('test_passes.py', PASSING)
        self.write_ceilings(2)
        done = self.run_runner()
        self.assertEqual(done.returncode, 1, done.stderr)
        for number in range(3):
            self.assertRegex(done.stderr, rf'test_skips\.Skips\.test_skip_{number}: reason number {number}')
        self.assertRegex(done.stderr, r'3 tests were skipped, more than the 2 that')

    def test_skips_up_to_the_ceiling_pass_and_are_still_listed(self):
        self.add('test_skips.py', skipping(3))
        self.write_ceilings(3)
        done = self.run_runner()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('reason number 2', done.stderr)

    def test_a_failing_test_fails_the_run_whatever_the_ceiling(self):
        self.add('test_fails.py', module('''
            import unittest
            class Fails(unittest.TestCase):
                def test_it(self):
                    self.fail('broken on purpose')
        '''))
        done = self.run_runner()
        self.assertEqual(done.returncode, 1)
        self.assertIn('broken on purpose', done.stderr)

    def test_a_platform_without_a_ceiling_is_a_host_problem(self):
        self.add('test_passes.py', PASSING)
        (self.suite / 'expected-skips.json').write_text(json.dumps({'plan9': 1}))
        done = self.run_runner()
        self.assertEqual(done.returncode, 2)
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
        self.assertIn(f'no skip ceiling for {PLATFORM}', done.stderr)

    def test_no_tests_is_a_failure(self):
        done = self.run_runner()
        self.assertEqual(done.returncode, 1, done.stderr)


class NodeTests(RunnerCase):
    def run_with_node(self, version):
        directory = self.fake_node(version)
        return self.run_runner(env=self.environment(PATH=str(directory)))

    def assertOneLine(self, done, wanted):
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(done.stdout, '')
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
        self.assertIn('Node.js 24 or later', done.stderr)
        self.assertIn(wanted, done.stderr)

    def test_without_node_the_runner_exits_2_with_one_line_before_any_test(self):
        self.add('test_marker.py', module('''
            import unittest
            raise RuntimeError('a test module was imported')
        '''))
        self.assertOneLine(self.run_with_node(None), 'failed')

    def test_an_older_node_is_refused_and_named(self):
        self.add('test_passes.py', PASSING)
        self.assertOneLine(self.run_with_node('v22.11.0'), 'v22.11.0')

    def test_a_node_that_prints_no_version_is_refused(self):
        self.add('test_passes.py', PASSING)
        self.assertOneLine(self.run_with_node('unexpected'), 'no version')

    def test_node_24_and_a_newer_one_are_accepted(self):
        self.add('test_passes.py', PASSING)
        for version in ('v24.0.0', 'v26.9.0'):
            with self.subTest(version=version):
                done = self.run_with_node(version)
                self.assertEqual(done.returncode, 0, done.stderr)


class TierTests(RunnerCase):
    def test_the_fast_tier_runs_only_the_listed_files(self):
        self.add('test_quick.py', module('''
            import unittest
            class Quick(unittest.TestCase):
                def test_it(self):
                    pass
        '''))
        self.add('test_other.py', module('''
            import unittest
            class Other(unittest.TestCase):
                def test_it(self):
                    self.fail('not in the fast tier')
        '''))
        (self.suite / 'fast-tier.txt').write_text('# a comment\n\ntest_quick.py\n')
        fast = self.run_runner('--tier', 'fast')
        self.assertEqual(fast.returncode, 0, fast.stderr)
        self.assertIn('Ran 1 test', fast.stderr)
        full = self.run_runner()
        self.assertEqual(full.returncode, 1)
        self.assertIn('not in the fast tier', full.stderr)

    def test_a_listed_file_that_is_gone_is_named(self):
        self.add('test_quick.py', PASSING)
        (self.suite / 'fast-tier.txt').write_text('test_quick.py\ntest_gone.py\n')
        done = self.run_runner('--tier', 'fast')
        self.assertEqual(done.returncode, 2)
        self.assertIn('test_gone.py', done.stderr)
        self.assertIn('--write-fast-tier', done.stderr)

    def test_every_file_is_imported_before_the_first_test_runs(self):
        """A guard installed by importing a later file must already hold when an earlier file's tests run."""
        self.add('test_a_first.py', module('''
            import os, unittest
            class First(unittest.TestCase):
                def test_guard_of_a_later_file_is_in_place(self):
                    self.assertEqual(os.environ.get('GUARD_INSTALLED'), '1')
        '''))
        self.add('test_z_last.py', module('''
            import os, unittest
            os.environ['GUARD_INSTALLED'] = '1'
            class Last(unittest.TestCase):
                def test_it(self):
                    pass
        '''))
        done = self.run_runner()
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_measure_writes_every_files_duration_and_the_fast_tier_is_rewritten_from_it(self):
        # The runner's clock stands still and only the slow file moves it, so the durations do not depend on the host.
        self.add('test_quick.py', module('''
            import time, unittest
            now = [time.perf_counter()]
            def clock():
                return now[0]
            def advance(seconds):
                now[0] += seconds
            clock.advance = advance
            time.perf_counter = clock
            class Quick(unittest.TestCase):
                def test_it(self):
                    pass
        '''))
        self.add('test_slow.py', module('''
            import time, unittest
            class Slow(unittest.TestCase):
                def test_it(self):
                    time.perf_counter.advance(0.6)
        '''))
        measured = self.root / 'durations.json'
        done = self.run_runner('--measure', str(measured), '--write-fast-tier', '--fast-seconds', '0.3')
        self.assertEqual(done.returncode, 0, done.stderr)
        durations = json.loads(measured.read_text())
        self.assertEqual(sorted(durations), ['test_quick.py', 'test_slow.py'])
        self.assertGreaterEqual(durations['test_slow.py'], 0.6)
        self.assertLess(durations['test_quick.py'], 0.3)
        listed = [line for line in (self.suite / 'fast-tier.txt').read_text().splitlines() if not line.startswith('#')]
        self.assertEqual(listed, ['test_quick.py'])

    def test_a_failing_suite_does_not_rewrite_the_fast_tier(self):
        self.add('test_fails.py', module('''
            import unittest
            class Fails(unittest.TestCase):
                def test_it(self):
                    self.fail('x')
        '''))
        (self.suite / 'fast-tier.txt').write_text('test_fails.py\n')
        done = self.run_runner('--write-fast-tier')
        self.assertEqual(done.returncode, 1)
        self.assertEqual((self.suite / 'fast-tier.txt').read_text(), 'test_fails.py\n')

    def test_timing_options_refuse_the_fast_tier(self):
        self.add('test_passes.py', PASSING)
        self.assertEqual(self.run_runner('--tier', 'fast', '--write-fast-tier').returncode, 2)


class RepositoryDataTests(unittest.TestCase):
    def test_the_ceilings_name_both_platforms_with_whole_numbers(self):
        ceilings = json.loads((ROOT / 'tests/expected-skips.json').read_text())
        self.assertEqual(sorted(ceilings), ['darwin', 'linux'])
        for platform, count in ceilings.items():
            with self.subTest(platform=platform):
                self.assertIs(type(count), int)
                self.assertGreaterEqual(count, 0)

    def test_the_fast_tier_lists_real_files_and_keeps_the_process_wide_guard(self):
        names = [line.strip() for line in (ROOT / 'tests/fast-tier.txt').read_text().splitlines()
                 if line.strip() and not line.startswith('#')]
        self.assertEqual(names, sorted(set(names)))
        self.assertEqual([name for name in names if not (ROOT / 'tests' / name).is_file()], [])
        # Importing this file installs the guard against plain HTTP servers for the whole run.
        self.assertIn('test_server_start_paths.py', names)

    def test_no_test_skips_for_a_missing_node(self):
        offenders = [path.name for path in sorted((ROOT / 'tests').glob('*.py'))
                     if path != Path(__file__).resolve()
                     and re.search(r'skip\w*\([^\n]*(?:shutil\.which\([\'"]node|[\'"]Node[ .])', path.read_text())]
        self.assertEqual(offenders, [])

    def test_the_callers_start_the_runner_not_discovery(self):
        self.assertIn("'tools/run_tests.py'", (ROOT / 'tools/docker_ci.py').read_text())
        self.assertIn("'tools/run_tests.py'", (ROOT / 'tools/verify_release.py').read_text())
        for path in (ROOT / 'tools/docker_ci.py', ROOT / 'tools/verify_release.py'):
            self.assertNotIn("'unittest'", path.read_text(), path.name)
        self.assertIn('python3 tools/run_tests.py', (ROOT / 'CONTRIBUTING.md').read_text())
        workflow = ROOT / '.github/workflows/ci.yml'
        if workflow.exists():
            self.assertIn('python3 tools/run_tests.py --tier fast', workflow.read_text())


if __name__ == '__main__':
    unittest.main()
