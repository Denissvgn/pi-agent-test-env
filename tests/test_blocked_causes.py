"""Failures that name the wrong culprit are worse than none: whose fault each of these is, and what to do next.

Docker without usable limits, a project file that cannot be read, options that a compiled plan forbids, a host
or image that differs from it, a prompt path with a NUL, and experiment errors. The real commands run with
Docker replaced; the code, attribution and remedy come from the sealed record or the printed lines."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import application_dispatch as dispatch  # noqa: E402
import builder  # noqa: E402
import lab_env  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import secret_store  # noqa: E402
import test_application_preparation as preparation_fixture  # noqa: E402
import test_experiments as experiment_fixture  # noqa: E402
from tests.test_verdict import arguments, sealed, suite  # noqa: E402

REQUIRE_HOST = lab.require_host
DOCKER = {'ID': 'fixture-daemon', 'ServerVersion': '27.0.0', 'OSType': 'linux', 'Architecture': 'aarch64',
          'NCPU': 8, 'MemTotal': 16 * 1024 ** 3}
UNUSABLE = {'too little memory': {'MemTotal': 64 * 1024 ** 2}, 'no CPU count': {'NCPU': None}, 'no memory total': {'MemTotal': 0},
            'no memory limits': {'Warnings': ['WARNING: No memory limit support']},
            'no swap limits': {'Warnings': ['WARNING: No swap limit support']},
            'no CPU quota': {'Warnings': ['WARNING: No cpu cfs quota support']}}


def context(argv, **named):
    text = json.dumps([{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}]) if 'inspect' in argv else 'default\n'
    return mock.Mock(returncode=0, stdout=text, stderr='')


class RunCases(unittest.TestCase):
    def blocked(self, setup=None, extra=(), **plan):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            args = arguments(top, *extra, **plan)
            args.include, args.exclude = [], list(args.exclude)
            suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=AssertionError('a stage started')))
            if setup:
                setup(stack, args, top)
            self.assertEqual(lab.run_suite(args), 2)
            result = sealed(top)[1]
        self.assertEqual(result['verdict']['outcome'], 'blocked')
        return result['infrastructure'], result['verdict']['attribution']

    def test_docker_that_cannot_hold_the_limits_is_the_hosts_fault(self):
        for name, fields in UNUSABLE.items():
            def host(stack, args, top, fields=fields):
                stack.enter_context(mock.patch.object(lab, 'require_host', REQUIRE_HOST))
                stack.enter_context(mock.patch.object(lab, 'docker_info', return_value={**DOCKER, **fields}))
                stack.enter_context(mock.patch.object(lab, 'command', side_effect=context))
            with self.subTest(docker=name):
                infrastructure, attribution = self.blocked(host)
                self.assertEqual((infrastructure['reason'], attribution), ('docker-resources-unusable', 'infrastructure'))
                self.assertIn('docker info', infrastructure['remedy'])
                self.assertNotIn('error_class', infrastructure)

    def test_doctor_reports_it_as_a_row_and_still_prints_the_other_checks(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            out = io.StringIO()
            stack.enter_context(mock.patch.object(lab, 'docker_info', return_value={**DOCKER, **UNUSABLE['too little memory']}))
            stack.enter_context(mock.patch.object(lab, 'command', side_effect=context))
            stack.enter_context(contextlib.redirect_stdout(out))
            code = lab.cli(['doctor', '--skip-network', '--probe-image', '--endpoint', td + '/none.json', '--lock-file', td + '/lease'])
        rows = {row['check']: row for row in json.loads(out.getvalue())['checks']}
        self.assertEqual(code, 2)
        self.assertEqual(rows['image-probe']['reason'], 'docker-resources-unusable')
        self.assertEqual(rows['docker']['status'], 'ok')

    def test_a_prompt_path_with_a_nul_is_the_plans_fault(self):
        infrastructure, attribution = self.blocked(agents=[{'name': 'dev', 'prompt_file': 'a\0b', 'require_tools': []}])
        self.assertEqual((infrastructure['reason'], attribution), ('invalid-plan', 'configuration'))

    @unittest.skipIf(os.geteuid() == 0, 'root reads every file')
    def test_a_project_file_that_cannot_be_read_is_the_projects_fault_however_it_is_met(self):
        def locked(name):
            def setup(stack, args, top):
                (top / 'project' / name).write_text('x')
                (top / 'project' / name).chmod(0)
            return setup
        # (file, options, does --exclude help?): copied; excluded by the caller; skipped by a built-in pattern; in place.
        for name, extra in (('locked.txt', ()), ('locked.txt', ('--exclude', 'locked.txt')), ('.env', ()), ('locked.txt', ('--in-place',))):
            with self.subTest(file=name, options=extra):
                infrastructure, attribution = self.blocked(locked(name), extra)
                self.assertEqual((infrastructure['reason'], attribution), ('project-unreadable', 'configuration'))
                if extra or name == '.env':
                    self.assertIn('--exclude does not help', infrastructure['remedy'])


class CompiledPlanCases(unittest.TestCase):
    """The real preparation and admission of a compiled plan; only Docker and the confirmed session are replaced."""

    def setUp(self):
        fixture = preparation_fixture.PreparationTests(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture, self.root, self.project = fixture, fixture.root, fixture.root / 'project'
        self.project.mkdir()
        (self.project / 'code.py').write_text('pass')
        self.store = self.root / 'store'
        for number, name in enumerate([*fixture.source['application']['credentials'].values(), fixture.endpoint['api_key_env']]):
            secret_store.write_secret(name, f'disposable-fixture-key-{number}-123456', self.store)
        self.plan = Path(fixture.compile()['root']) / 'plan.json'
        self.docker, self.image = dict(DOCKER), copy.deepcopy(fixture.runtime)

    def blocked(self, *options, project=True):
        argv = ['run', '--compiled-plan', str(self.plan), '--results-dir', str(self.root / 'runs'), '--lock-file', str(self.root / 'lease'),
                '--secrets-dir', str(self.store), '--session', 'fixture', *(['--project', str(self.project)] if project else []), *options]
        saved = (lab.normalize_endpoint(self.fixture.endpoint), {})
        with contextlib.ExitStack() as stack:
            out, err = io.StringIO(), io.StringIO()
            for patch in (mock.patch.object(lab_env, 'evaluate', return_value={'state': 'ready'}),
                          mock.patch.object(lab_env, 'load_saved', return_value=saved),
                          mock.patch.object(lab, 'docker_info', side_effect=lambda: self.docker),
                          mock.patch.object(lab, 'command', side_effect=context),
                          mock.patch.object(lab, 'probe_image', side_effect=lambda *a: copy.deepcopy(self.image)),
                          mock.patch.object(lab, 'run_stage', side_effect=AssertionError('a stage started')),
                          contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
                stack.enter_context(patch)
            self.assertEqual(lab.cli(argv), 2)
        result = json.loads(out.getvalue())
        line = next(text for text in err.getvalue().splitlines() if text.startswith('BLOCKED'))
        if 'verdict' not in result:
            # Refused by the offline check before a run began: the failure document names the reason and
            # the remedy is the line after the message.
            self.assertEqual(result['status'], 'BLOCKED')
            reason = result['infrastructure']['reason']
            remedy = next(text for text in err.getvalue().splitlines() if text.startswith('Remedy: '))
            return (reason, reasons.attribution(reason)), line, remedy
        self.assertEqual(result['verdict']['outcome'], 'blocked')
        return (result['infrastructure']['reason'], result['verdict']['attribution']), line, result['infrastructure']['remedy']

    def test_the_compiled_plan_is_read_from_its_source_once(self):
        """The offline check loads the plan and hands it over: the run does not load the source again."""
        sources = []
        real = dispatch.preparation.load_compiled

        def spy(path, **options):
            sources.append(Path(path))
            return real(path, **options)
        argv = ['run', '--compiled-plan', str(self.plan), '--results-dir', str(self.root / 'runs'), '--lock-file', str(self.root / 'lease'),
                '--secrets-dir', str(self.store), '--session', 'fixture', '--project', str(self.project)]
        saved = (lab.normalize_endpoint(self.fixture.endpoint), {})
        with contextlib.ExitStack() as stack:
            for patch in (mock.patch.object(lab_env, 'evaluate', return_value={'state': 'ready'}),
                          mock.patch.object(lab_env, 'load_saved', return_value=saved),
                          mock.patch.object(lab, 'docker_info', side_effect=lambda: self.docker),
                          mock.patch.object(lab, 'command', side_effect=context),
                          mock.patch.object(lab, 'probe_image', side_effect=lambda *a: copy.deepcopy(self.image)),
                          mock.patch.object(lab, 'run_stage', side_effect=AssertionError('a stage started')),
                          mock.patch.object(dispatch.preparation, 'load_compiled', side_effect=spy),
                          contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
                stack.enter_context(patch)
            lab.cli(argv)
        self.assertEqual(sources.count(self.plan), 1, sources)

    def test_options_that_the_compiled_plan_fixes_are_named(self):
        for options, named in ((('--plan', 'plan.json'), '--plan'), (('--endpoint', 'e.json'), '--endpoint'), (('--in-place',), '--in-place'),
                               (('--memory', '4g'), '--memory'), (('--uid', '7'), '--uid')):
            if named == '--plan':
                (self.root / 'plan.json').write_text('{}')
                options = ('--plan', str(self.root / 'plan.json'))
            with self.subTest(options=options):
                cause, line, remedy = self.blocked(*options)
                self.assertEqual(cause, ('invalid-arguments', 'configuration'))
                self.assertIn(named, line)
                self.assertIn('compile-application-plan', remedy)

    def test_a_missing_project_option_says_so(self):
        cause, line, _ = self.blocked(project=False)
        self.assertEqual(cause, ('invalid-arguments', 'configuration'))
        self.assertIn('needs --project', line)

    def test_a_host_below_the_frozen_limits_is_the_hosts_fault(self):
        self.docker['MemTotal'] = 2 * 1024 ** 3
        cause, _, remedy = self.blocked()
        self.assertEqual(cause, ('docker-resources-unusable', 'infrastructure'))
        self.assertIn('compile a new plan', remedy)

    def test_another_image_names_the_one_the_plan_was_compiled_for(self):
        self.image['id'] = 'sha256:' + 'b' * 64
        cause, line, remedy = self.blocked()
        self.assertEqual(cause, ('image-missing', 'configuration'))
        self.assertIn('b' * 64, line)
        self.assertIn(self.fixture.source['runtime']['image_id'], remedy)

    def test_a_project_that_the_credential_scan_refuses_says_why(self):
        (self.project / 'link').symlink_to('code.py')
        cause, _, remedy = self.blocked()
        self.assertEqual(cause, ('application-credentials', 'configuration'))
        self.assertIn('links', remedy)
        (self.project / 'link').unlink()
        shutil.rmtree(self.project)
        self.assertEqual(self.blocked()[0], ('invalid-project', 'configuration'))

    @unittest.skipIf(os.geteuid() == 0, 'root reads every file')
    def test_an_unreadable_project_file_has_the_same_code_as_in_a_plain_run(self):
        (self.project / 'locked.txt').write_text('x')
        (self.project / 'locked.txt').chmod(0)
        cause, line, remedy = self.blocked()
        self.assertEqual(cause, ('project-unreadable', 'configuration'))
        self.assertIn('locked.txt', line)
        self.assertEqual(remedy, lab.WHOLE_PROJECT_REMEDY)


class ExperimentCases(experiment_fixture.ExperimentFixture):
    def command(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = lab.cli([str(value) for value in argv])
        return code, err.getvalue().splitlines()

    def prepare_command(self, name='prepared'):
        return self.command('experiment-prepare', '--definition', self.root / 'experiment.json', '--endpoint', self.root / 'endpoint.json',
                            '--experiment-dir', self.root / name)

    def assert_experiment_error(self, outcome, message):
        code, lines = outcome
        self.assertEqual(code, 2)
        self.assertTrue(lines[0].startswith('BLOCKED [invalid-experiment]: '), lines)
        self.assertIn(message, lines[0])
        self.assertEqual(lines[1], 'Remedy: ' + reasons.remedy('invalid-experiment'))
        for wrong in ('TEST-CONTRACT.md', 'validate-plan'):
            self.assertNotIn(wrong, lines[1])

    def test_experiment_errors_never_send_the_reader_to_the_plan_schema(self):
        self.assertEqual(self.prepare_command()[0], 0)
        self.assert_experiment_error(self.prepare_command(), 'destination already exists')
        self.assert_experiment_error(self.prepare_command('project/evidence'), 'outside every project')
        (self.root / 'prepared').rename(self.root / 'moved')
        self.assert_experiment_error(self.command('experiment-run', '--experiment', self.root / 'moved'), 'prepare a new experiment')
        self.write('experiment.json', {**self.definition, 'unknown': 1})
        self.assert_experiment_error(self.prepare_command('other'), 'unsupported experiment fields')

    def test_a_plan_that_a_case_names_is_still_a_plan_error(self):
        self.write('plan.json', {**self.plan, 'unknown': 1})
        code, lines = self.prepare_command()
        self.assertEqual((code, lines[0]), (2, 'BLOCKED [invalid-plan]: Unknown plan field'))

    @unittest.skipIf(os.geteuid() == 0, 'root reads every file')
    def test_an_unreadable_project_file_of_a_case_has_its_code(self):
        (self.root / 'project' / 'locked.txt').write_text('x')
        (self.root / 'project' / 'locked.txt').chmod(0)
        code, lines = self.prepare_command()
        self.assertEqual(code, 2)
        self.assertTrue(lines[0].startswith('BLOCKED [project-unreadable]: '), lines)


class BuildCases(unittest.TestCase):
    """The real raise sites of the build, not an error made by the test."""

    def test_a_failed_and_a_timed_out_build_are_build_errors(self):
        effective = {'build': {'cpus': 1.0, 'memory': '1g', 'max_parallelism': 1, 'timeout_seconds': 60}}
        args = mock.Mock(resource_report={'effective': effective}, platform='linux/arm64', image='x', pi_version='1.5.2', profile='core',
                         apt_package=[], base_image='base@sha256:' + 'd' * 64, buildkit_image='bk@sha256:' + 'c' * 64)
        state = {'Os': 'linux', 'Architecture': 'arm64', 'Id': 'sha256:' + 'a' * 64, 'RepoDigests': [], 'Image': 'sha256:' + 'b' * 64,
                 'HostConfig': {'CpuPeriod': 100000, 'CpuQuota': 100000, 'Memory': 1 << 30, 'MemorySwap': 1 << 30}}

        def command(argv, timeout=30, required=True):
            return mock.Mock(stdout=json.dumps([state]), stderr='', returncode=0)
        for name, build in (('failed', {'return_value': mock.Mock(returncode=1)}),
                            ('timed out', {'side_effect': builder.subprocess.TimeoutExpired('docker', 60)})):
            with self.subTest(build=name), mock.patch.object(builder.subprocess, 'run', **build), \
                 mock.patch.object(builder, 'resolve_base', return_value={'image': None, 'argument': None}), \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Exception) as caught:
                builder.limited_build(args, Path('/dev/null'), Path('/tmp'), command)
            self.assertIn('build', str(caught.exception).lower())
            self.assertEqual(outcomes.reason_of(caught.exception), 'image-build-failed')


if __name__ == '__main__':
    unittest.main()
