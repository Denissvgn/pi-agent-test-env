#!/usr/bin/env python3
"""Run the maintainer test suite the same way on every host.

Before any test is loaded the runner removes the variables that steer the tool
(PI_LAB_*, PI_SYNTHETIC_*, PI_BASE_URL, PI_MODEL, PI_API_KEY, SOURCE_DATE_EPOCH,
XDG_*), points HOME at a new temporary directory, gives SIGINT its default
handler (a shell background job starts with it ignored) and checks that Node.js
24 or later is on PATH. It then runs the suite, prints every skipped test with
its reason and fails when more tests were skipped than tests/expected-skips.json
allows for this platform. With --processes N the files run in N processes (see
tools/parallel_run.py); tests, skips, the closing lines and the exit status are
those of one process.

Exit status: 0 all tests passed, 1 a test failed or too many were skipped, 2 the
host cannot run the suite (no Node.js 24, no skip ceiling for this platform, a
stale tier file).
"""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
import parallel_run

REPO = Path(__file__).resolve().parents[1]
MINIMUM_NODE = 24
FAST_SECONDS = 1.0
SCRUBBED_PREFIXES = ('PI_LAB_', 'PI_SYNTHETIC_', 'XDG_')
SCRUBBED_NAMES = ('PI_BASE_URL', 'PI_MODEL', 'PI_API_KEY', 'SOURCE_DATE_EPOCH')


class HostError(Exception):
    """The host cannot run the suite as specified; the message is one line."""


def scrub(environment):
    """Remove the variables that would reach the tool or its state from the caller's shell."""
    for name in list(environment):
        if name in SCRUBBED_NAMES or name.startswith(SCRUBBED_PREFIXES):
            del environment[name]


def node_problem(command='node'):
    """Return one line saying why Node.js 24 or later is not available, or None."""
    wanted = f'Node.js {MINIMUM_NODE} or later is required on PATH'
    try:
        done = subprocess.run([command, '--version'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        return f'{wanted}; running `node --version` failed: {type(error).__name__}'
    match = re.fullmatch(r'v(\d+)\.\d+\.\d+\S*', done.stdout.strip())
    if done.returncode != 0 or match is None:
        return f'{wanted}; `node --version` gave no version'
    if int(match[1]) < MINIMUM_NODE:
        return f'{wanted}; found {done.stdout.strip()}'
    return None


def platform_name():
    return 'linux' if sys.platform.startswith('linux') else sys.platform


def skip_ceiling(path, platform):
    try:
        ceilings = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise HostError(f'cannot read the skip ceilings {path}: {type(error).__name__}') from None
    value = ceilings.get(platform) if isinstance(ceilings, dict) else None
    if type(value) is not int or value < 0:
        raise HostError(f'{path} has no skip ceiling for {platform}')
    return value


def discover_files(tests):
    return sorted(path.name for path in tests.glob('test*.py'))


def listed_files(tests, tier_file):
    names = [line.strip() for line in tier_file.read_text().splitlines()
             if line.strip() and not line.lstrip().startswith('#')]
    missing = [name for name in names if not (tests / name).is_file()]
    if missing:
        raise HostError(f'{tier_file.name} names {missing[0]}, which does not exist; regenerate it with --write-fast-tier')
    return names


class TimedSuite(unittest.TestSuite):
    """The tests of one file, run as a unit so that the file's duration can be recorded."""

    def __init__(self, name, tests, durations):
        super().__init__(tests)
        self.name, self.durations = name, durations

    def run(self, result, debug=False):
        started = time.perf_counter()
        try:
            return super().run(result, debug)
        finally:
            self.durations[self.name] = self.durations.get(self.name, 0.0) + time.perf_counter() - started


def load(tests, names, durations):
    """Import every named file first and run them afterwards, as `unittest discover` does.

    Some modules install process-wide guards when they are imported; a guard must
    be in place before the first test runs, not after its own file was reached.
    """
    if str(tests) not in sys.path:
        sys.path.insert(0, str(tests))
    loader, suites = unittest.TestLoader(), []
    for name in names:
        started = time.perf_counter()
        suite = loader.loadTestsFromName(name[:-3])
        durations[name] = time.perf_counter() - started
        suites.append(TimedSuite(name, suite, durations))
    return unittest.TestSuite(suites)


def started_first(tests):
    """Whether a file starts before the others in a parallel run: every file the fast tier does not list.

    This only orders the queue: a stale or missing list changes how long a run takes, not which files run.
    """
    try:
        fast = set((tests / 'fast-tier.txt').read_text().split())
    except OSError:
        fast = set()
    return lambda name: name not in fast


def skip_lines(skipped):
    return [f'  {test.id()}: {reason}' for test, reason in sorted(skipped, key=lambda row: row[0].id())]


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tier', choices=('fast', 'full'), default='full',
                        help='fast runs the files listed in tests/fast-tier.txt; full (the default) runs every file')
    parser.add_argument('--measure', type=Path, metavar='FILE',
                        help='write the duration of every test file, in seconds, to this JSON file (runs the full tier)')
    parser.add_argument('--write-fast-tier', action='store_true',
                        help='run the full tier, then rewrite tests/fast-tier.txt with every file faster than --fast-seconds')
    parser.add_argument('--fast-seconds', type=float, default=FAST_SECONDS,
                        help=f'a file is fast when it takes less than this many seconds (default {FAST_SECONDS:g})')
    parser.add_argument('--processes', type=int, default=1, metavar='N',
                        help='run the test files in N processes (default 1: every file in this process)')
    parser.add_argument('-v', '--verbose', action='store_true', help='name every test as it runs')
    parser.add_argument('--tests-dir', type=Path, default=REPO / 'tests', metavar='DIR',
                        help='directory with the test files, fast-tier.txt and expected-skips.json (default: tests); '
                             'for checking the runner itself')
    args = parser.parse_args(argv)
    if args.fast_seconds <= 0:
        parser.error('--fast-seconds must be positive')
    if (args.measure or args.write_fast_tier) and args.tier == 'fast':
        parser.error('--measure and --write-fast-tier time every file: use them with --tier full')
    if args.processes < 1:
        parser.error('--processes must be at least 1')
    if args.processes > 1 and (args.measure or args.write_fast_tier):
        parser.error('--measure and --write-fast-tier time every file alone: use them with one process')
    args.tests_dir = args.tests_dir.resolve()
    args.measure = args.measure.resolve() if args.measure else None
    return args


def run(args):
    tests = args.tests_dir
    platform = platform_name()
    ceiling = skip_ceiling(tests / 'expected-skips.json', platform)
    names = listed_files(tests, tests / 'fast-tier.txt') if args.tier == 'fast' else discover_files(tests)
    durations = {}
    if args.processes > 1:
        suite = parallel_run.ParallelSuite(tests, names, args.processes, args.verbose, durations,
                                           first=started_first(tests))
    else:
        suite = load(tests, names, durations)
    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=2 if args.verbose else 1,
                                     resultclass=unittest.TextTestResult).run(suite)
    rounded = {name: round(seconds, 3) for name, seconds in durations.items()}
    if args.measure:
        args.measure.write_text(json.dumps(rounded, indent=1, sort_keys=True) + '\n')
    sys.stderr.write(f'Skipped tests ({len(result.skipped)}, at most {ceiling} allowed on {platform}):\n')
    sys.stderr.write('\n'.join(skip_lines(result.skipped)) + ('\n' if result.skipped else ''))
    if not result.wasSuccessful():
        return 1
    if result.testsRun == 0:
        sys.stderr.write('run_tests: no tests ran\n')
        return 1
    if len(result.skipped) > ceiling:
        sys.stderr.write(f'run_tests: {len(result.skipped)} tests were skipped, more than the {ceiling} that '
                         f'expected-skips.json allows on {platform}; a skip that should not happen is a failure\n')
        return 1
    if args.write_fast_tier:
        fast = sorted(name for name, seconds in rounded.items() if seconds < args.fast_seconds)
        header = (f'# Test files that took less than {args.fast_seconds:g} s each on the measuring host.\n'
                  '# Written by `python3 tools/run_tests.py --write-fast-tier`; do not edit by hand.\n')
        (tests / 'fast-tier.txt').write_text(header + ''.join(name + '\n' for name in fast))
        sys.stderr.write(f'run_tests: {len(fast)} of {len(names)} files are in the fast tier\n')
    return 0


def main(argv=None):
    args = parse(sys.argv[1:] if argv is None else argv)
    problem = node_problem()
    if problem:
        sys.stderr.write(f'run_tests: {problem}\n')
        return 2
    scrub(os.environ)
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    signal.signal(signal.SIGINT, signal.default_int_handler)
    # `python3 -m unittest` from the repository root has the root, not tools/, first on the path.
    sys.path[0:1] = [str(REPO)]
    os.chdir(REPO)
    with tempfile.TemporaryDirectory(prefix='pi-tests-home-', ignore_cleanup_errors=True) as home:
        os.environ['HOME'] = home
        try:
            return run(args)
        except HostError as error:
            sys.stderr.write(f'run_tests: {error}\n')
            return 2
        except parallel_run.Interrupted as ended:
            signum = ended.signum
    # End as one process ends: by the signal, after the temporary HOME is gone.
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    return 128 + signum


if __name__ == '__main__':
    sys.exit(main())
