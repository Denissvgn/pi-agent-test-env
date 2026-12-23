"""The weekly checks and the upstream Pi watch: what their files allow, and that each lane can fail.

The shell of a step is taken from the workflow file and run with stand-ins for the slow tools, once
as it should pass and once for each reason it must fail. GitHub evaluates the rest of the files.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_release_workflow as reader  # noqa: E402

WORKFLOWS = ROOT / '.github/workflows'
WEEKLY, WATCH = WORKFLOWS / 'scheduled.yml', WORKFLOWS / 'pi-upstream.yml'


def step(path, job, name):
    """(shell text, whole step) of the step of a job with this name."""
    body = reader.jobs(reader.uncommented(path))[job]
    match = re.search(rf'(?ms)^      - name: {re.escape(name)}\n(.*?)(?=^      - |\Z)', body)
    scripts = reader.run_scripts(match.group(1))
    assert len(scripts) == 1, name
    return textwrap.dedent(scripts[0]).strip() + '\n', match.group(0)


class StructureTests(unittest.TestCase):
    def setUp(self):
        self.texts = {path: reader.uncommented(path) for path in (WEEKLY, WATCH)}
        self.jobs = {path: reader.jobs(text) for path, text in self.texts.items()}

    def test_only_the_watch_job_may_write_and_only_issues(self):
        for path, text in self.texts.items():
            self.assertEqual(reader.permissions(text, 0), {'contents': 'read'})
        self.assertEqual(self.texts[WEEKLY].count('permissions:'), 1)
        self.assertEqual(self.texts[WATCH].count('permissions:'), 2)
        self.assertEqual(reader.permissions(self.jobs[WATCH]['watch'], 4), {'contents': 'read', 'issues': 'write'})
        for text in self.texts.values():
            self.assertNotRegex(text, r'(?i)\bsecrets\b|write-all|read-all|self-hosted|pull_request|\bcache\b')
            self.assertEqual(text.count('uses: actions/checkout@'), text.count('persist-credentials: false'))
        self.assertNotIn('github.token', self.texts[WEEKLY])
        self.assertEqual(self.texts[WATCH].count('github.token'), 3)

    def test_both_run_on_a_schedule_and_on_dispatch_only(self):
        for path, cron in ((WEEKLY, r"'\d+ \d+ \* \* \d'"), (WATCH, r"'\d+ \d+ \* \* \*'")):
            on = reader.block(self.texts[path], 'on')
            self.assertEqual(reader.keys(on, 2), ['schedule', 'workflow_dispatch'])
            self.assertRegex(on, rf'(?m)^    - cron: {cron}$')
        self.assertEqual(reader.keys(reader.block(reader.block(self.texts[WATCH], 'on'), 'inputs', 4), 6), ['assume_reviewed'])

    def test_no_expression_reaches_a_shell_line(self):
        for text in self.texts.values():
            for script in reader.run_scripts(text):
                self.assertNotIn('${{', script)

    def test_every_job_has_a_hosted_runner_and_a_time_limit(self):
        for path, jobs in self.jobs.items():
            for name, job in jobs.items():
                if name != 'ci':
                    with self.subTest(job=name):
                        self.assertRegex(job, r'(?m)^    timeout-minutes: \d+$')
                        self.assertRegex(job, r'(?m)^    runs-on: (ubuntu-24\.04(-arm)?|\$\{\{ matrix\.runner \}\})$')
                        self.assertNotIn('continue-on-error', job)

    def test_a_weekly_run_and_a_push_run_never_share_a_concurrency_group(self):
        ci = reader.uncommented(reader.CI)
        group = re.search(r'(?m)^  group: (.*)$', reader.block(ci, 'concurrency')).group(1)

        def group_of(workflow):
            filled = group.replace('${{ github.workflow }}', workflow)
            filled = filled.replace('${{ github.event.pull_request.number || github.ref }}', 'refs/heads/main')
            self.assertNotIn('${{', filled)
            return filled

        def own(text):
            concurrency = reader.block(text, 'concurrency')
            self.assertRegex(concurrency, r'(?m)^  cancel-in-progress: false$')
            return re.search(r'(?m)^  group: (.*)$', concurrency).group(1)

        names = {path: re.search(r'(?m)^name: (.*)$', text).group(1) for path, text in
                 {**self.texts, reader.CI: ci, reader.WORKFLOW: reader.uncommented(reader.WORKFLOW)}.items()}
        groups = [group_of(name) for name in names.values()]
        groups += [own(text) for text in self.texts.values()]
        self.assertEqual(len(groups), len(set(groups)), groups)

    def test_the_weekly_run_has_the_decided_lanes(self):
        jobs = self.jobs[WEEKLY]
        self.assertEqual(set(jobs), {'ci', 'amd64', 'repeat', 'background', 'state-directories', 'coverage', 'vendored-validator'})
        self.assertEqual(jobs['ci'].strip(), 'uses: ./.github/workflows/ci.yml')
        self.assertIn('runner: [ubuntu-24.04-arm, ubuntu-24.04]', jobs['repeat'])
        budget = int(re.search(r'--timeout-seconds (\d+)', jobs['repeat']).group(1))
        self.assertGreater(int(re.search(r'timeout-minutes: (\d+)', jobs['repeat']).group(1)) * 60, 3 * budget)
        self.assertIn('--cpus "$(nproc)" --processes "$(nproc)"', jobs['repeat'])
        # Coverage follows the code in its own process only, so that run keeps every test in one.
        self.assertIn('--source=skill/scripts,skill/runtime,tools tools/run_tests.py\n', jobs['coverage'])
        self.assertIn('--branch', jobs['coverage'])
        self.assertIn('--require-hashes', jobs['coverage'])
        self.assertRegex(jobs['coverage'], r'coverage==\d+\.\d+\.\d+ --hash=sha256:[0-9a-f]{64}\b')
        self.assertNotIn('fail-under', jobs['coverage'])

    def test_the_amd64_job_reads_the_report_that_ci_uploads(self):
        ci, job = reader.jobs(reader.uncommented(reader.CI))['linux'], self.jobs[WEEKLY]['amd64']
        self.assertIn('name: linux-${{ matrix.runner }}-python-${{ matrix.python }}', ci)
        self.assertIn('path: ${{ runner.temp }}/ci-report.json', ci)
        python = re.search(r"python: \['([\d.]+)'\]", ci).group(1)
        self.assertIn(f'name: linux-ubuntu-24.04-python-{python}\n', job)
        self.assertEqual(reader.needs(job), {'ci'})
        self.assertRegex(job, r'(?m)^    if: \$\{\{ !cancelled\(\) \}\}$')

    def test_the_issue_is_opened_last_and_only_when_one_is_due(self):
        job = self.jobs[WATCH]['watch']
        names = re.findall(r'(?m)^      - name: (.*)$', job)
        self.assertEqual(names, ['Look for a release without a review issue', 'Prepare the review packet',
                                 'Upload the packet', 'Open the review issue'])
        for name in names[1:]:
            self.assertIn(f"- name: {name}\n        if: ${{{{ steps.check.outputs.release != '' }}}}\n", job)
        self.assertNotRegex(job, r'always\(\)|failure\(\)|cancelled\(\)')
        self.assertIn('if-no-files-found: error', job)


class LaneTests(unittest.TestCase):
    """Each step runs as GitHub runs it: `bash -e` on a file."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.work, self.temp = self.root / 'work', self.root / 'runner'
        for path in (self.work / 'tools', self.temp, self.root / 'home', self.root / 'bin'):
            path.mkdir(parents=True)
        (self.root / 'bin/python3').symlink_to(sys.executable)

    def tool(self, name, source):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source))

    def run_step(self, path, job, name, **variables):
        script, _whole = step(path, job, name)
        file = self.root / 'step.sh'
        file.write_text(script)
        environment = {'PATH': f'{self.root / "bin"}{os.pathsep}{os.environ.get("PATH", os.defpath)}', 'HOME': str(self.root / 'home'),
                       'RUNNER_TEMP': str(self.temp), 'PYTHONDONTWRITEBYTECODE': '1', **variables}
        done = subprocess.run(['bash', '-e', str(file)], cwd=self.work, env=environment, capture_output=True, text=True, timeout=60)
        self.output = done.stdout + done.stderr
        return done.returncode

    def test_amd64_fails_for_a_failed_or_missing_report(self):
        name = 'Require the AMD64 container checks of the CI run to have passed'
        self.assertNotEqual(self.run_step(WEEKLY, 'amd64', name), 0)
        (self.temp / 'amd64').mkdir()
        for text, passes in (('{"status": "pass"}', True), ('{"status": "fail"}', False), ('{}', False), ('', False)):
            with self.subTest(text=text):
                (self.temp / 'amd64/ci-report.json').write_text(text)
                self.assertEqual(self.run_step(WEEKLY, 'amd64', name) == 0, passes, self.output)

    def test_repeat_runs_three_times_and_fails_when_any_run_failed(self):
        name = 'Run the container checks three times'
        self.tool('tools/docker_ci.py', '''
            import os, sys
            report = sys.argv[sys.argv.index('--report') + 1]
            print('RUN', report)
            sys.exit(os.environ['FAILING'] in os.path.basename(report))
        ''')
        for failing, code in (('none', 0), ('run-1', 1), ('run-2', 1), ('run-3', 1)):
            with self.subTest(failing=failing):
                self.assertEqual(self.run_step(WEEKLY, 'repeat', name, FAILING=failing), code, self.output)
                self.assertEqual(self.output.count('RUN '), 3)

    def test_background_starts_the_suite_with_sigint_ignored_and_passes_its_failure_on(self):
        name = 'Run the suite as a background job'
        self.tool('tools/run_tests.py', '''
            import os, signal, sys
            print('IGNORED', signal.getsignal(signal.SIGINT) == signal.SIG_IGN)
            sys.exit(int(os.environ['CODE']))
        ''')
        for code in (0, 1, 2):
            self.assertEqual(self.run_step(WEEKLY, 'background', name, CODE=str(code)), code, self.output)
            self.assertIn('IGNORED True', self.output)

    def state_lane(self, body):
        """The exit codes of the two steps with a suite whose only test runs `body`."""
        shutil.rmtree(self.temp / 'caller', ignore_errors=True)
        self.tool('tests/test_one.py', f'''
            import os, unittest
            from pathlib import Path
            class One(unittest.TestCase):
                def test_it(self):
                    {body}
        ''')
        variables = {f'PI_LAB_{kind.upper()}_DIR': str(self.temp / 'caller' / kind) for kind in ('state', 'config')}
        suite, _whole = step(WEEKLY, 'state-directories', 'Run the suite with both directories exported')
        self.assertIn('unittest discover', suite)
        return (self.run_step(WEEKLY, 'state-directories', 'Run the suite with both directories exported', **variables),
                self.run_step(WEEKLY, 'state-directories', 'Require both directories to be empty'))

    def test_state_directories_fails_when_a_test_writes_into_either(self):
        self.assertEqual(self.state_lane('pass'), (0, 0), self.output)
        for name in ('PI_LAB_STATE_DIR', 'PI_LAB_CONFIG_DIR'):
            with self.subTest(variable=name):
                self.assertEqual(self.state_lane(f"(Path(os.environ['{name}']) / 'left').write_text('x')"), (0, 1))
                self.assertIn('/left', self.output)
        self.assertEqual(self.state_lane("os.rmdir(os.environ['PI_LAB_STATE_DIR'])"), (0, 1), self.output)
        self.assertEqual(self.state_lane("self.fail('x')"), (1, 0), self.output)

    def test_state_directories_first_sees_the_tool_use_both(self):
        (self.work / 'skill').symlink_to(ROOT / 'skill')
        name = 'See the tool use both directories'
        variables = {f'PI_LAB_{kind}_DIR': str(self.temp / 'control' / kind) for kind in ('STATE', 'CONFIG')}
        self.assertEqual(self.run_step(WEEKLY, 'state-directories', name, **variables), 0, self.output)
        (self.work / 'skill').unlink()
        for ignored in variables:
            with self.subTest(ignored=ignored):
                shutil.rmtree(self.temp / 'control')
                self.tool('skill/scripts/pi_lab.py', f'''
                    import os
                    for name in {sorted(variables)}:
                        os.makedirs(os.environ[name] + ('' if name == '{ignored}' else '/written'))
                ''')
                self.assertNotEqual(self.run_step(WEEKLY, 'state-directories', name, **variables), 0)

    def test_coverage_fails_with_the_suite_and_without_a_report(self):
        name = 'Run the suite with branch coverage'
        self.tool('coverage.py', '''
            import os, sys
            print('COVERAGE', sys.argv[1])
            sys.exit(sys.argv[1] == os.environ['FAILING'])
        ''')
        for failing, passes in (('none', True), ('run', False), ('report', False), ('json', False), ('html', False)):
            with self.subTest(failing=failing):
                shutil.rmtree(self.temp / 'coverage', ignore_errors=True)
                code = self.run_step(WEEKLY, 'coverage', name, FAILING=failing, GITHUB_STEP_SUMMARY=str(self.temp / 'summary.md'))
                self.assertEqual(code == 0, passes, self.output)

    def test_vendored_validator_prints_a_notice_for_a_new_head_and_fails_for_an_odd_answer(self):
        name = 'Compare the vendored validator with its upstream head'
        lock = 'tools/validation/toolchain.lock.json'
        self.tool(lock, (ROOT / lock).read_text())
        pinned = json.loads((ROOT / lock).read_text())['upstream_commit']
        git = self.root / 'bin/git'
        git.write_text('#!/bin/sh\nprintf "$ANSWER"\nexit "$CODE"\n')
        git.chmod(0o755)
        for answer, code, passes, notice in ((pinned + '\\tHEAD\\n', '0', True, False), ('a' * 40 + '\\tHEAD\\n', '0', True, True),
                                             ('', '128', False, False), ('main\\tHEAD\\n', '0', False, False),
                                             ('a' * 40 + '\\tHEAD\\n::error::x\\n', '0', False, False)):
            with self.subTest(answer=answer):
                self.assertEqual(self.run_step(WEEKLY, 'vendored-validator', name, ANSWER=answer, CODE=code) == 0, passes, self.output)
                self.assertEqual('::notice' in self.output, notice)

    def test_the_watch_stops_unless_the_intake_wrote_a_packet(self):
        self.tool('tools/pi_release_intake.py', '''
            import os, sys
            print(sys.argv[1:])
            sys.exit(int(os.environ['CODE']))
        ''')
        for code, passes in ((0, True), (3, True), (1, False), (2, False)):
            with self.subTest(code=code):
                done = self.run_step(WATCH, 'watch', 'Prepare the review packet', RELEASE='9.9.9', BASE='9.9.8', CODE=str(code))
                self.assertEqual(done == 0, passes)
                self.assertIn("['--release', '9.9.9', '--base', '9.9.8', '--skip-tarball', '--output-dir'", self.output)

    def test_the_watch_refuses_an_assumed_version_that_is_shell_text(self):
        for path in ('tools', 'skill'):
            shutil.rmtree(self.work / path, ignore_errors=True)
            (self.work / path).symlink_to(ROOT / path)
        output = self.temp / 'output'
        code = self.run_step(WATCH, 'watch', 'Look for a release without a review issue', GITHUB_OUTPUT=str(output),
                             ASSUME_REVIEWED='"; touch injected; echo "', GITHUB_REPOSITORY='example/project')
        self.assertEqual(code, 2, self.output)
        self.assertEqual(output.read_text(), '')
        self.assertFalse((self.work / 'injected').exists())


if __name__ == '__main__':
    unittest.main()
