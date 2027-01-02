"""`run` is checked offline before any side effect, and `run --dry-run` shows what a run would do.

A command line that no run could carry out is refused with exit 2 and a message that names the cause,
before a lease is taken, a directory is made, a subprocess starts or a socket opens. Each test that expects
a refusal replaces the Docker, subprocess, lease and network entry points with functions that fail when
called, and compares the file tree of the results directory, the lease and the home directory before and
after. The dry run prints one JSON document in both output formats, builds its Docker arguments with the
function a real run uses, and shows no key value.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_env  # noqa: E402
import ownership_registry  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import resources  # noqa: E402
import run_preview  # noqa: E402
import scoring  # noqa: E402
import secret_store  # noqa: E402
import test_application_preparation as preparation_fixture  # noqa: E402

CANARY = 'canary-key-4f9d2c71e8a3b605'
ENDPOINT_CANARY = 'canary-endpoint-1b7e9a40c2d8f356'
APPLICATION_CANARY = 'canary-application-9a3c51e7d204b86f'
ENV_CANARY = 'canary-environment-6d0e84b21f93a7c5'
PLAN = {'schema': 1, 'name': 'fixture',
        'required_paths': ['SPEC.md'], 'protected_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
SCORER = {'schema': 1, 'id': 'answer', 'version': '1', 'assets': [{'source': 'artifact.py', 'target': 'artifact.py'}],
          'score_domain': {'min': 0, 'max': 1, 'direction': 'higher', 'pass_threshold': 1},
          'required_assertions': ['answer'], 'zero_test_policy': 'fail', 'all_skipped_policy': 'fail'}
MISSING = 'run needs '


def tree(path):
    """Every path below `path` with its kind and size, or None when it does not exist."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return None
    return sorted((str(item.relative_to(path)), item.is_dir(), item.stat().st_size if item.is_file() else 0)
                  for item in [path, *path.rglob('*')])


def forbidden(name):
    def refuse(*args, **options):
        raise AssertionError(f'{name} was called')
    return refuse


class Fixture(unittest.TestCase):
    """A project, a plan, an endpoint file and private results, lease and home locations."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('spec')
        self.plan = self.root / 'plan.json'
        self.plan.write_text(json.dumps(PLAN))
        self.endpoint = self.root / 'endpoint.json'
        self.endpoint.write_text(json.dumps(ENDPOINT))
        self.results = self.root / 'results'
        self.lease = self.root / 'lease'
        self.home = self.root / 'home'
        self.home.mkdir()
        self.secrets = self.root / 'secrets'
        self.secrets.mkdir(mode=0o700)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(('PI_APP_', 'PI_LAB_')) and key not in ('PI_API_KEY', 'DOCKER_HOST')}
        environment.update(HOME=str(self.home), PI_LAB_SECRETS_DIR=str(self.secrets), PI_API_KEY=CANARY,
                           FIXTURE_ENDPOINT_API_KEY=ENDPOINT_CANARY, PI_LAB_ENVIRONMENT_CANARY=ENV_CANARY)
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def options(self, *extra, project=True, plan=True, endpoint=True, defaults=True):
        argv = ['run']
        if project:
            argv += ['--project', str(self.project)]
        if plan:
            argv += ['--plan', str(self.plan)]
        if endpoint:
            argv += ['--endpoint', str(self.endpoint)]
        if defaults:
            argv += ['--results-dir', str(self.results), '--lock-file', str(self.lease)]
        return argv + [str(value) for value in extra]

    def watched(self):
        return {'results': tree(self.results), 'lease': tree(self.lease), 'home': tree(self.home),
                'project': tree(self.project), 'secrets': tree(self.secrets)}

    @contextlib.contextmanager
    def untouchable(self):
        """Every way a run reaches the host fails when used; yields the captured streams."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for target, name in ((subprocess, 'run'), (subprocess, 'Popen'), (subprocess, 'check_output'),
                                 (lab, 'command'), (lab, 'docker_info'), (lab, 'require_host'),
                                 (lab, 'probe_image'), (lab, 'run_stage'), (lab, 'endpoint_secret'),
                                 (lab, 'run_suite'), (resources, 'admission_lock'), (lab, 'admission_lock'),
                                 (secret_store, 'resolve_secret'), (lab_env, 'evaluate'), (lab_env, 'require_ready')):
                stack.enter_context(mock.patch.object(target, name, side_effect=forbidden(f'{target.__name__}.{name}')))
            stack.enter_context(mock.patch.object(socket.socket, 'connect', forbidden('socket.connect')))
            stack.enter_context(mock.patch.object(socket, 'create_connection', forbidden('socket.create_connection')))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            yield out, err

    def invoke(self, argv, fmt=None):
        """Run the command in this process; returns (exit code, stdout, stderr) and checks nothing was touched."""
        before = self.watched()
        full = [*argv, *(['--format', fmt] if fmt else [])]
        with self.untouchable() as (out, err):
            code = lab.cli(full)
        self.assertEqual(self.watched(), before, 'the command created or changed a file')
        return code, out.getvalue(), err.getvalue()

    def refused(self, argv, reason, fmt='text'):
        code, out, err = self.invoke(argv, fmt)
        self.assertEqual(code, 2, err)
        if fmt == 'json':
            failure = json.loads(err)
            self.assertEqual((failure['status'], failure['reason'], failure['exit_code']), ('BLOCKED', reason, 2))
            self.assertTrue(failure['message'])
            message = failure['message']
        else:
            first = err.splitlines()[0]
            self.assertTrue(first.startswith(f'BLOCKED [{reason}]'), first)
            self.assertTrue(err.splitlines()[1].startswith('Remedy: '), err)
            message = first
        document = json.loads(out)  # stdout carries exactly one document in both formats
        self.assertEqual((document['document_type'], document['status'], document['exit_code']), ('run_result', 'BLOCKED', 2))
        self.assertEqual(document['infrastructure']['reason'], reason)
        return message


class MissingOptionTests(Fixture):
    def test_no_flags_name_both_missing_options_and_touch_nothing(self):
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                message = self.refused(['run', '--results-dir', str(self.results), '--lock-file', str(self.lease)],
                                       'invalid-arguments', fmt)
                self.assertIn('--project', message)
                self.assertIn('--plan', message)
                self.assertIn('--compiled-plan', message)
                self.assertEqual(message.count('run needs'), 1)

    def test_run_with_no_options_at_all_is_refused_before_anything_else(self):
        # The defaults of --results-dir and --lock-file live in the real home; the private one stays empty.
        code, out, err = self.invoke(['run'])
        self.assertEqual(code, 2)
        self.assertIn('run needs --project and one of --plan or --compiled-plan', err)
        self.assertFalse((self.home / '.local').exists())

    def test_each_single_missing_flag_is_named_alone(self):
        cases = (('project', dict(project=False), ['--project'], ['--plan']),
                 ('plan', dict(plan=False), ['--plan', '--compiled-plan'], ['--project']))
        for name, left_out, named, not_named in cases:
            for fmt in ('text', 'json'):
                with self.subTest(missing=name, format=fmt):
                    message = self.refused(self.options(**left_out), 'invalid-arguments', fmt)
                    for option in named:
                        self.assertIn(option, message)
                    if name == 'plan':
                        self.assertNotIn('--project', message)
                    else:
                        self.assertNotIn('--plan', message)

    def test_both_plan_flags_are_refused_by_the_compiled_plan_rules(self):
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                message = self.refused(self.options('--compiled-plan', self.root / 'compiled' / 'plan.json'),
                                       'invalid-arguments', fmt)
                self.assertIn('cannot be combined with --plan', message)

    def test_a_compiled_plan_without_a_project_names_the_project(self):
        message = self.refused(self.options('--compiled-plan', self.root / 'plan.json', project=False, plan=False,
                                            endpoint=False), 'invalid-arguments')
        self.assertIn('--project', message)


class RefusalTests(Fixture):
    """Each refusal exits 2 with its own reason, in both formats, before any host call."""

    def changed_profile(self):
        shutil.copytree(ROOT / 'assets/profiles/fixture-lookup', self.root / 'changed')
        (self.root / 'changed' / 'fixtures.json').write_text('{"changed": "after the profile was reviewed"}')

    def cases(self):
        (self.root / 'broken-endpoint.json').write_text(json.dumps({'base_url': 'http://example.invalid/v1'}))
        (self.root / 'broken-environment.json').write_text('{')
        (self.root / 'broken-resources.json').write_text('{"runtime": {"cpus": "many"}}')
        (self.root / 'a-file').write_text('not a directory')
        (self.root / 'linked-project').mkdir()
        (self.root / 'linked-project' / 'SPEC.md').write_text('spec')
        (self.root / 'linked-project' / 'link').symlink_to(self.root / 'plan.json')
        (self.root / 'setup-network.json').write_text(json.dumps(
            {**PLAN, 'setup': [{'name': 'deps', 'argv': ['true'], 'network': 'inherit'}]}))
        (self.root / 'needs-path.json').write_text(json.dumps({**PLAN, 'required_paths': ['SPEC.md', 'missing.txt']}))
        (self.root / 'bad-cwd.json').write_text(json.dumps(
            {**PLAN, 'checks': [{'name': 'oracle', 'argv': ['true'], 'cwd': 'nowhere'}]}))
        for name, reference in (('credentials', 'APP_TOKEN'), ('credentials-key', 'FIXTURE_ENDPOINT_API_KEY')):
            (self.root / (name + '.json')).write_text(json.dumps({**PLAN, 'agents': [
                {**PLAN['agents'][0], 'application_secrets': {'PI_APP_TOKEN': reference}}]}))
        inside = self.project / 'secrets'
        return [
            ('plan with a syntax error', self.options(plan=False) + ['--plan', str(self.root / 'broken.json')], 'invalid-plan',
             lambda: (self.root / 'broken.json').write_text('{"schema": 1,')),
            ('plan that is not an object', self.options(plan=False) + ['--plan', str(self.root / 'list.json')], 'invalid-plan',
             lambda: (self.root / 'list.json').write_text('[]')),
            ('plan that does not validate', self.options(plan=False) + ['--plan', str(self.root / 'unknown.json')], 'invalid-plan',
             lambda: (self.root / 'unknown.json').write_text(json.dumps({**PLAN, 'surprise': True}))),
            ('plan file that does not exist', self.options(plan=False) + ['--plan', str(self.root / 'absent.json')], 'invalid-plan', None),
            ('project that does not exist', self.options(project=False) + ['--project', str(self.root / 'absent')],
             'invalid-project', None),
            ('project that is a file', self.options(project=False) + ['--project', str(self.root / 'a-file')],
             'invalid-project', None),
            ('project that is the complete home directory', self.options(project=False) + ['--project', str(self.home)],
             'invalid-project', None),
            ('endpoint file that does not parse', self.options(endpoint=False) + ['--endpoint', str(self.root / 'broken-endpoint.json')],
             'invalid-endpoint', None),
            ('endpoint file that does not exist', self.options(endpoint=False) + ['--endpoint', str(self.root / 'absent.json')],
             'invalid-endpoint', None),
            ('environment file that does not parse', self.options('--environment', self.root / 'broken-environment.json'),
             'invalid-environment-file', None),
            ('resource policy that does not validate', self.options('--resources', self.root / 'broken-resources.json'),
             'resource-policy-invalid', None),
            ('budget override out of range', self.options('--max-turns', 0), 'budget-override-invalid', None),
            ('agent profile that does not exist', self.options('--agent-profile', self.root / 'absent-profile.json'),
             'invalid-agent-profile', None),
            ('results directory inside the project', self.options(defaults=False) + ['--results-dir', str(self.project / 'out'),
                                                                                      '--lock-file', str(self.lease)],
             'evidence_destination_unavailable', None),
            ('lease inside the project', self.options(defaults=False) + ['--results-dir', str(self.results),
                                                                          '--lock-file', str(self.project / 'lease')],
             'path-inside-project', None),
            ('secret store inside the project', self.options('--secrets-dir', inside), 'secret-store-insecure', None),
            ('required path that the project lacks', self.options(plan=False) + ['--plan', str(self.root / 'needs-path.json')],
             'project-missing', None),
            ('stage directory that the project lacks', self.options(plan=False) + ['--plan', str(self.root / 'bad-cwd.json')],
             'project-missing', None),
            ('setup networking that is not allowed', self.options(plan=False) + ['--plan', str(self.root / 'setup-network.json')],
             'network-not-allowed', None),
            ('in-place project with a link', self.options('--in-place', project=False) + ['--project', str(self.root / 'linked-project')],
             'in-place-linked-entry', None),
            ('endpoint file with an indexed environment', self.options('--inference-env', 'local'), 'selection-conflict', None),
            ('root user id', self.options('--uid', 0), 'root-user-refused', None),
            ('negative user id', self.options('--uid', -1), 'root-user-refused', None),
            ('negative group id', self.options('--gid', -1), 'root-user-refused', None),
            ('process-exit event contract', self.options('--event-contract', 'process-exit'), 'unsupported-event-contract', None),
            ('chromium-userns with the core profile', self.options('--browser-sandbox-policy', 'chromium-userns'),
             'browser-policy-invalid', None),
            ('chromium-userns without sandboxing', self.options('--profile', 'browser', '--allow-browser-no-sandbox',
                                                                '--browser-sandbox-policy', 'chromium-userns'),
             'browser-policy-invalid', None),
            ('agent profile whose asset changed', self.options('--agent-profile', self.root / 'changed' / 'profile.json'),
             'invalid-agent-profile', lambda: self.changed_profile()),
            ('application credentials with --in-place', self.options('--in-place', plan=False) + ['--plan', str(self.root / 'credentials.json')],
             'application-credentials', None),
            ('application credential that names the inference key', self.options(plan=False) + ['--plan', str(self.root / 'credentials-key.json')],
             'application-credentials', None),
            ('host network without its permission', self.options('--network', 'host'), 'network-mode-refused', None),
            ('endpoint-only network with a loopback endpoint', self.options('--network', 'endpoint-only'), 'egress-route-unsupported',
             lambda: self.endpoint.write_text(json.dumps({**ENDPOINT, 'base_url': 'http://127.0.0.1:8000/v1'}))),
        ]

    def test_each_refusal_names_its_reason_in_both_formats_and_touches_nothing(self):
        for name, argv, reason, setup in self.cases():
            if setup:
                setup()
            for fmt in ('text', 'json'):
                with self.subTest(case=name, format=fmt):
                    self.refused(argv, reason, fmt)

    def test_a_scorer_file_that_cannot_be_read_is_refused_as_the_run_refuses_it(self):
        self.plan.write_text(json.dumps({**PLAN, 'checks': [{'name': 'oracle', 'argv': ['true'], 'scorer': SCORER}]}))
        for extra in ((), ('--dry-run',)):
            for fmt in ('text', 'json'):
                with self.subTest(extra=extra, format=fmt):
                    self.assertIn('Scorer asset cannot be read: artifact.py', self.refused(self.options(*extra), 'invalid-plan', fmt))
        (self.root / 'artifact.py').write_text('print(1)')
        self.assertEqual(self.invoke(self.options('--dry-run'), 'json')[0], 0)

    def test_no_run_directory_lease_or_home_file_exists_after_a_refusal(self):
        self.refused(self.options(plan=False) + ['--plan', str(self.root / 'absent.json')], 'invalid-plan')
        self.assertFalse(self.results.exists())
        self.assertFalse(self.lease.exists())
        self.assertEqual(list(self.home.iterdir()), [])


class HandOverTests(Fixture):
    """What the check read is what the run uses, and the check does not change what it hands over."""

    def checked(self, *extra):
        args = lab.parser().parse_args(self.options(*extra, '--environment', self.environment_file))
        with self.untouchable():
            admitted = lab.validate_run_args(args)
        return args, admitted

    def setUp(self):
        super().setUp()
        self.environment_file = self.root / 'environment.json'
        self.environment_file.write_text(json.dumps({'schema': 1, 'required_commands': [], 'probes': []}))

    def test_the_run_does_not_read_a_checked_file_again(self):
        args, admitted = self.checked('--max-turns', 7)
        for name in ('load_agent_profile', 'validate_plan', 'load_endpoint', 'load_environment'):
            self.assertTrue(hasattr(lab, name), name)
        with mock.patch.object(lab, 'load_agent_profile', side_effect=forbidden('load_agent_profile')), \
                mock.patch.object(lab, 'validate_plan', side_effect=forbidden('validate_plan')), \
                mock.patch.object(lab, 'load_endpoint', side_effect=forbidden('load_endpoint')), \
                mock.patch.object(lab, 'load_environment', side_effect=forbidden('load_environment')):
            profile = lab.profile_for_run(args)
            plan = lab.plan_for_run(args, args._loaded_plan[1], self.root, profile)
            endpoint = lab.endpoint_for_run(args)
            environment = lab.environment_for_run(args)
        self.assertEqual((profile['kind'], endpoint['model'], environment['probes']), ('builtin', 'fixture-model', []))
        # The plan is the one that was validated, before any command-line budget was applied to it.
        self.assertEqual(plan['agents'][0]['max_turns'], 24)
        self.assertEqual(admitted.plan['agents'][0]['max_turns'], 7)
        self.assertEqual(args._resource_request, admitted.policy)

    def test_a_caller_may_change_what_it_is_handed(self):
        args, _ = self.checked()
        for take, change in ((lab.profile_for_run, lambda value: value.update(id='changed')),
                             (lab.endpoint_for_run, lambda value: value.update(model='changed')),
                             (lab.environment_for_run, lambda value: value.update(probes=['changed']))):
            with self.subTest(take.__name__):
                before = take(args)
                change(take(args))
                self.assertEqual(take(args), before)
        change = lab.plan_for_run(args, args._loaded_plan[1], self.root, lab.profile_for_run(args))
        change['agents'][0]['name'] = 'changed'
        self.assertEqual(lab.plan_for_run(args, args._loaded_plan[1], self.root, lab.profile_for_run(args))['agents'][0]['name'], 'dev')
        self.assertEqual(lab.endpoint_for_run(args)['model'], 'fixture-model')
        self.assertEqual(lab.profile_for_run(args)['id'], 'builtin')

    def test_the_agent_profile_of_the_check_is_the_one_the_run_uses(self):
        shutil.copytree(ROOT / 'assets/profiles/fixture-lookup', self.root / 'profile')
        args, admitted = self.checked('--agent-profile', self.root / 'profile' / 'profile.json')
        shutil.rmtree(self.root / 'profile')  # a run that read the file again would not find it
        with mock.patch.object(lab, 'load_agent_profile', side_effect=forbidden('load_agent_profile')):
            profile = lab.profile_for_run(args)
            profile['id'] = 'changed'
            again = lab.profile_for_run(args)
        self.assertEqual((again['kind'], again['id']), ('fixture-lookup', admitted.profile['id']))
        self.assertEqual(again, admitted.profile)

    def test_the_scorer_files_of_the_check_are_the_ones_the_run_freezes(self):
        (self.root / 'artifact.py').write_text('print("as checked")')
        self.plan.write_text(json.dumps({**PLAN, 'checks': [{'name': 'oracle', 'argv': ['true'], 'scorer': SCORER}]}))
        args, admitted = self.checked()
        contract = admitted.plan['checks'][0]['scorer']
        (self.root / 'artifact.py').write_text('print("changed after the check")')
        frozen = scoring.freeze(contract, self.root / 'frozen', lab.scorer_contents(args, 0, contract))
        self.assertEqual((self.root / 'frozen' / 'artifact.py').read_text(), 'print("as checked")')
        self.assertEqual(frozen['assets'], {'artifact.py': hashlib.sha256(b'print("as checked")').hexdigest()})
        # A contract that is not the one checked, or a library caller that hands nothing over, reads the file now.
        self.assertIsNone(lab.scorer_contents(args, 0, {**contract, 'version': '2'}))
        self.assertIsNone(lab.scorer_contents(lab.parser().parse_args(self.options()), 0, contract))

    def test_a_library_caller_that_hands_nothing_over_reads_the_files(self):
        args = lab.parser().parse_args(self.options('--environment', self.environment_file))
        self.assertEqual(lab.endpoint_for_run(args)['model'], 'fixture-model')
        self.assertEqual(lab.environment_for_run(args)['schema'], 1)
        self.assertEqual(lab.profile_for_run(args)['kind'], 'builtin')
        self.assertEqual(lab.plan_for_run(args, PLAN, self.root, lab.profile_for_run(args))['name'], 'fixture')


class OptionOnlyRefusalTests(Fixture):
    """What the host check decides from the options alone is decided before the host is asked."""

    def test_the_dry_run_refuses_what_a_run_refuses_from_its_options(self):
        for extra, reason in ((('--uid', 0), 'root-user-refused'), (('--gid', -1), 'root-user-refused'),
                              (('--event-contract', 'process-exit'), 'unsupported-event-contract'),
                              (('--browser-sandbox-policy', 'chromium-userns'), 'browser-policy-invalid')):
            for fmt in ('text', 'json'):
                with self.subTest(extra=extra, format=fmt):
                    self.refused(self.options('--dry-run', *extra), reason, fmt)

    def test_a_platform_that_the_parser_lets_through_is_refused_before_the_host(self):
        # The parser limits --platform to two values; the check also covers a caller that sets another.
        args = lab.parser().parse_args(self.options())
        args.platform = 'linux/s390x'
        before = self.watched()
        with self.untouchable():
            with self.assertRaises(lab.LabError) as caught:
                lab.validate_run_args(args)
        self.assertEqual(caught.exception.reason, 'platform-unsupported')
        self.assertEqual(self.watched(), before)
        for platform in ('linux/arm64', 'linux/amd64', None):
            args.platform = platform
            with self.untouchable():
                self.assertIsNotNone(lab.validate_run_args(args).plan)

    def test_the_parser_still_rejects_an_unknown_platform_in_both_formats(self):
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                before = self.watched()
                with self.untouchable() as (out, err), self.assertRaises(SystemExit):
                    lab.parser().parse_args(self.options('--platform', 'linux/s390x'))
                self.assertEqual(self.watched(), before)

    def test_the_options_that_the_host_check_accepts_are_admitted(self):
        for extra in (('--uid', 1), ('--gid', 0), ('--platform', 'linux/arm64'), ('--platform', 'linux/amd64'),
                      ('--event-contract', 'settled'), ('--profile', 'browser', '--browser-sandbox-policy', 'chromium-userns',
                                                        '--platform', 'linux/arm64')):
            with self.subTest(extra=extra):
                args = lab.parser().parse_args(self.options(*extra))
                with self.untouchable():
                    self.assertIsNotNone(lab.validate_run_args(args).plan)

    def test_the_host_check_uses_the_same_functions(self):
        args = lab.parser().parse_args(self.options('--uid', 0, '--platform', 'linux/arm64'))
        with mock.patch.object(lab, 'docker_info', return_value={'OSType': 'linux', 'Architecture': 'aarch64'}), \
                mock.patch.object(lab, 'command', return_value=mock.Mock(stdout='[{"Endpoints": {}}]\n')):
            with self.assertRaises(lab.LabError) as caught:
                lab.require_host(args)
        self.assertEqual(caught.exception.reason, 'root-user-refused')
        args = lab.parser().parse_args(self.options())
        args.platform = 'linux/s390x'
        with mock.patch.object(lab, 'docker_info', return_value={'OSType': 'linux', 'Architecture': 'aarch64'}), \
                mock.patch.object(lab, 'command', return_value=mock.Mock(stdout='[{"Endpoints": {}}]\n')):
            with self.assertRaises(lab.LabError) as caught:
                lab.require_host(args)
        self.assertEqual(caught.exception.reason, 'platform-unsupported')


class AdmissionTextTests(Fixture):
    """A host admission or indexed-selection refusal prints what a run printed: BLOCKED and Remedy lines, phase admission."""

    def test_the_text_and_json_forms_are_the_ones_of_a_run(self):
        (self.root / 'resources.json').write_text('{"runtime": {"cpus": "many"}}')
        cases = (('resource-policy-invalid', self.options('--resources', self.root / 'resources.json'),
                  'BLOCKED [resource-policy-invalid] phase=admission: The resource policy or admission wait is invalid'),
                 ('selection-conflict', self.options('--inference-env', 'local'),
                  'BLOCKED [selection-conflict] phase=admission: Choose one explicit owner for each agent stage binding.'))
        for reason, argv, line in cases:
            with self.subTest(reason=reason):
                code, out, err = self.invoke(argv, 'text')
                self.assertEqual((code, err.splitlines()[0], len(err.splitlines())), (2, line, 2), err)
                self.assertTrue(err.splitlines()[1].startswith('Remedy: '))
                code, out, err = self.invoke(argv, 'json')
                failure = json.loads(err)
                self.assertEqual((failure['reason'], failure['phase'], failure['exit_code']), (reason, 'admission', 2))


class SubprocessTests(Fixture):
    """The same refusals through the real entry point, with no Docker on PATH."""

    def child(self, argv):
        empty = self.root / 'no-tools'
        empty.mkdir(exist_ok=True)
        env = {**os.environ, 'PYTHONPATH': str(ROOT / 'scripts'), 'PYTHONDONTWRITEBYTECODE': '1', 'PATH': str(empty)}
        return subprocess.run([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), *argv], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_a_refusal_is_the_same_through_the_command_line(self):
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                before = self.watched()
                result = self.child(['run', '--results-dir', str(self.results), '--lock-file', str(self.lease), '--format', fmt])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('run needs --project and one of --plan or --compiled-plan', result.stderr)
                self.assertEqual(json.loads(result.stdout)['status'], 'BLOCKED')
                self.assertEqual(self.watched(), before)

    def test_a_dry_run_through_the_command_line_needs_no_docker(self):
        before = self.watched()
        result = self.child(self.options('--dry-run', '--format', 'json'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(json.loads(result.stdout)['document_type'], 'run_dry_run')
        self.assertEqual(self.watched(), before)


class LegalRunTests(Fixture):
    """Every combination that a run accepts today is still admitted by the offline check."""

    def admitted(self, *extra, **layout):
        args = lab.parser().parse_args(self.options(*extra, **layout))
        args._explicit_options = {value for value in self.options(*extra, **layout) if value.startswith('--')}
        with self.untouchable():
            return lab.validate_run_args(args)

    def test_the_plain_run_with_each_way_of_naming_the_endpoint(self):
        for name, layout, extra in (('endpoint file', {}, ()), ('saved environment', dict(endpoint=False), ()),
                                    ('saved environment and a session', dict(endpoint=False), ('--session', 'conversation')),
                                    ('endpoint file and a session', {}, ('--session', 'conversation')),
                                    ('indexed environment with a schema-1 plan', dict(endpoint=False), ('--inference-env', 'local'))):
            with self.subTest(name):
                self.assertIsNotNone(self.admitted(*extra, **layout).plan)

    def test_the_bundled_plans_with_a_project_that_has_their_files(self):
        for plan in sorted((ROOT / 'assets').glob('*.plan.json')):
            raw = json.loads(plan.read_text())
            project = self.root / ('project-' + plan.stem)
            project.mkdir()
            for name in [*raw.get('required_paths', []), *raw.get('protected_paths', [])]:
                path = project / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.mkdir(exist_ok=True) if '.' not in path.name else path.write_text('x')
            with self.subTest(plan.name):
                args = lab.parser().parse_args(['run', '--project', str(project), '--plan', str(plan), '--endpoint', str(self.endpoint),
                                                '--results-dir', str(self.results), '--lock-file', str(self.lease),
                                                '--allow-setup-network', '--allow-check-network'])
                with self.untouchable():
                    self.assertEqual(lab.validate_run_args(args).plan['name'], raw['name'])

    def test_options_that_change_the_run_but_not_its_legality(self):
        (self.project / 'prompt.md').write_text('Read SPEC.md')
        self.plan.write_text(json.dumps({**PLAN, 'agents': [{'name': 'dev', 'prompt_file': 'prompt.md'}]}))
        (self.root / 'prompt.md').write_text('Read SPEC.md')
        for extra in (('--network', 'none'), ('--network', 'bridge'), ('--network', 'some-existing-network'),
                      ('--include', '.env.example'), ('--exclude', '*.log'), ('--max-project-mb', 5),
                      ('--resources', ROOT / 'assets/resources/low-impact.json'),
                      ('--max-turns', 5), ('--max-total-tokens', 1000), ('--agent-timeout-seconds', 60),
                      ('--platform', 'linux/arm64'), ('--platform', 'linux/amd64'), ('--profile', 'browser'),
                      ('--image', 'registry.invalid/pi:test'), ('--score-after-cancel',), ('--allow-setup-network',),
                      ('--agent-profile', ROOT / 'assets/profiles/builtin.json'),
                      ('--event-contract', 'settled'), ('--lock-wait-seconds', 5), ('--prompt-secret',),
                      ('--uid', 1), ('--gid', 0), ('--uid', 1000, '--gid', 1000),
                      ('--secrets-dir', self.secrets), ('--in-place',)):
            with self.subTest(extra):
                self.assertIsNotNone(self.admitted(*extra).plan)

    def test_the_fixture_profile_of_each_reviewed_release_is_admitted(self):
        shutil.copytree(ROOT / 'assets/profiles/fixture-lookup', self.root / 'profile')
        for name in ('profile.json', 'profile.pi-1.2.0.json', 'profile.pi-1.5.2.json'):
            with self.subTest(name):
                self.assertEqual(self.admitted('--agent-profile', self.root / 'profile' / name).profile['kind'], 'fixture-lookup')

    def test_application_credentials_that_a_run_can_honour_are_admitted(self):
        (self.root / 'plan-credentials.json').write_text(json.dumps({**PLAN, 'agents': [
            {**PLAN['agents'][0], 'application_secrets': {'PI_APP_TOKEN': 'APP_TOKEN'}}]}))
        self.plan = self.root / 'plan-credentials.json'
        self.assertEqual(self.admitted().plan['agents'][0]['application_secrets'], {'PI_APP_TOKEN': 'APP_TOKEN'})
        # Without an endpoint file the key variable is not known here: the run decides.
        self.assertIsNotNone(self.admitted(endpoint=False).plan)

    def test_a_plan_that_allows_what_it_asks_for(self):
        self.plan.write_text(json.dumps({**PLAN, 'setup': [{'name': 'deps', 'argv': ['true'], 'network': 'inherit'}],
                                         'checks': [{'name': 'oracle', 'argv': ['true'], 'network': 'inherit'}]}))
        self.assertEqual(len(self.admitted('--allow-setup-network', '--allow-check-network').plan['setup']), 1)

    def test_a_schema_2_plan_names_its_own_environments(self):
        self.plan.write_text(json.dumps({**PLAN, 'schema': 2, 'inference_bindings': {'dev': 'local'}}))
        args = lab.parser().parse_args(self.options('--session', 'conversation', endpoint=False))
        with self.untouchable():
            admitted = lab.validate_run_args(args)
        self.assertEqual(admitted.plan['schema'], 2)
        self.assertTrue(args._indexed_plan_selection)

    def test_the_plan_is_read_once_and_kept_for_the_run(self):
        args = lab.parser().parse_args(self.options())
        with self.untouchable():
            lab.validate_run_args(args)
        path, raw = args._loaded_plan
        self.assertEqual((path, raw['name']), (self.plan, 'fixture'))

    def test_a_compiled_plan_with_its_project(self):
        fixture = preparation_fixture.PreparationTests(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        compiled = Path(fixture.compile()['root']) / 'plan.json'
        args = lab.parser().parse_args(['run', '--compiled-plan', str(compiled), '--project', str(self.project),
                                        '--results-dir', str(self.results), '--lock-file', str(self.lease), '--session', 'conversation'])
        args._explicit_options = {'--compiled-plan', '--project', '--results-dir', '--lock-file', '--session'}
        with self.untouchable():
            admitted = lab.validate_run_args(args)
        self.assertEqual(admitted.compiled['plan']['document_type'], 'application_execution_plan')

    def test_the_library_route_keeps_its_own_behaviour(self):
        # run_suite is also called by experiments and parallel runs; only main() checks the command line.
        args = lab.parser().parse_args(['run', '--results-dir', str(self.results), '--lock-file', str(self.lease)])
        with mock.patch.object(lab, 'validate_run_args', side_effect=forbidden('validate_run_args')), \
                mock.patch.object(lab, '_execute_suite', side_effect=lab.LabError('run needs --project and --plan', 'invalid-arguments')), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lab.run_suite(args), 2)


class DryRunTests(Fixture):
    def dry(self, *extra, fmt='json', **layout):
        code, out, err = self.invoke(self.options('--dry-run', *extra, **layout), fmt)
        self.assertEqual(code, 0, err)
        if fmt == 'json':
            self.assertEqual(err, '')
        return json.loads(out), out, err

    def python_plan(self):
        plan = ROOT / 'assets/python-feature.plan.json'
        self.plan = plan
        self.project = self.root / 'python-project'
        shutil_copy(ROOT / 'examples/python-project', self.project)

    def test_the_bundled_python_plan_prints_its_plan_limits_and_stage_arguments(self):
        self.python_plan()
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                document, out, err = self.dry(fmt=fmt)
                self.assertEqual((document['schema'], document['document_type'], document['status']), (1, 'run_dry_run', 'DRY_RUN'))
                self.assertEqual([agent['name'] for agent in document['plan']['agents']], ['implementer', 'reviewer'])
                self.assertEqual(document['limits']['resources_requested']['memory'], '4g')
                self.assertEqual(document['limits']['stages']['implementer']['max_turns'], 30)
                kinds = [stage['kind'] for stage in document['stages']]
                self.assertEqual(kinds, ['image-probe', 'boundary', 'preflight', 'agent', 'agent', 'check'])
                for stage in document['stages']:
                    self.assertEqual(stage['docker_arguments'][:2], ['docker', 'run'])
                    self.assertIn('--read-only', stage['docker_arguments'])
                self.assertTrue(document['not_checked'])
                if fmt == 'json':
                    self.assertEqual(err, '')
                else:
                    self.assertIn('Dry run: nothing was started', err)

    def test_both_formats_print_the_same_document(self):
        self.python_plan()
        self.assertEqual(self.dry(fmt='text')[0], self.dry(fmt='json')[0])

    def test_no_stand_in_value_reaches_the_document(self):
        self.python_plan()
        _, out, _ = self.dry()
        for stand_in in run_preview.PLACEHOLDERS:
            self.assertNotIn(stand_in, out)
        for placeholder, _ in run_preview.PLACEHOLDERS.values():
            if placeholder in out:
                self.assertIn(placeholder, json.loads(out)['placeholders'])
        self.assertIn('<run-id>', out)
        self.assertIn('<image-id>', out)

    def test_the_arguments_come_from_the_function_a_real_run_uses(self):
        self.python_plan()
        with mock.patch.object(lab, 'docker_args', wraps=lab.docker_args) as spy:
            document, _, _ = self.dry()
        self.assertEqual(spy.call_count, len(document['stages']))
        built = [lab.docker_args(*call.args, **call.kwargs) for call in spy.call_args_list]
        runroot = Path(document['run']['run_directory'])
        for stage, argv in zip(document['stages'], built):
            logdir = runroot / stage['label']
            if stage['kind'] == 'image-probe':
                logdir = self.home / '.cache' / 'pi-agent-test-env' / 'probe-<random>' / 'logs'
            elif stage['kind'] == 'agent':
                logdir = logdir / 'segments' / '<segment-id>'
            launch = lab.docker_launch_arguments(run_preview.shown(argv), logdir)
            labelled = ownership_registry.with_launch_labels(launch, '<launch-id>', '<registry-id>')
            self.assertEqual(stage['docker_arguments'][:len(labelled) - 2], labelled[:len(labelled) - 2])
        agent = next(stage for stage in document['stages'] if stage['kind'] == 'agent')
        self.assertEqual(agent['docker_arguments'][-3:], ['agent', '--task', '/opt/pi-control/segments/<segment-id>/task.json'])
        self.assertIn('PI_LAB_STAGE_CONTEXT=/opt/pi-control/segments/<segment-id>/stage.json', agent['docker_arguments'])

    def test_each_stage_kind_gets_the_options_a_real_launch_adds(self):
        self.python_plan()
        document, _, _ = self.dry()
        stages = {stage['label']: stage['docker_arguments'] for stage in document['stages']}
        self.assertIn('PI_LAB_RUN_ID=<run-id>', stages['boundary'])
        self.assertIn('PI_LAB_ATTEMPT_ID=<attempt-id>', stages['boundary'])
        self.assertNotIn('PI_LAB_RUN_ID=<run-id>', stages['image-probe'])
        self.assertIn('PI_LAB_API_KEY', stages['preflight'])
        self.assertNotIn('PI_LAB_API_KEY=', stages['preflight'])
        self.assertIn('PI_LAB_API_KEY=', stages['boundary'])

    def test_a_scorer_check_mounts_its_frozen_scorer_read_only(self):
        project = self.root / 'scored'
        project.mkdir()
        for name in ('SPEC.md', 'artifact.txt'):
            (project / name).write_text('x')
        self.plan, self.project = ROOT / 'assets/artifact-scorer.plan.json', project
        document, _, _ = self.dry()
        scored = [stage for stage in document['stages'] if stage['kind'] == 'check' and stage['access'] == 'ro']
        self.assertTrue(scored)
        self.assertTrue(any('dst=/opt/pi-scorer,readonly' in item for item in scored[0]['docker_arguments']))

    def test_no_key_or_credential_value_is_printed_or_read(self):
        (self.secrets / 'APPLICATION_TOKEN').write_text(APPLICATION_CANARY + '\n')
        (self.secrets / 'APPLICATION_TOKEN').chmod(0o600)
        self.plan.write_text(json.dumps({**PLAN, 'agents': [{**PLAN['agents'][0],
                                                              'application_secrets': {'PI_APP_TOKEN': 'APPLICATION_TOKEN'}}]}))
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                document, out, err = self.dry(fmt=fmt)
                for canary in (CANARY, ENDPOINT_CANARY, APPLICATION_CANARY, ENV_CANARY):
                    self.assertNotIn(canary, out)
                    self.assertNotIn(canary, err)
                self.assertEqual(document['secrets']['inference_key_variable'], 'FIXTURE_ENDPOINT_API_KEY')
                self.assertEqual(document['secrets']['application_credentials'], {'dev': ['PI_APP_TOKEN']})
                agent = next(stage for stage in document['stages'] if stage['kind'] == 'agent')
                self.assertIn('PI_APP_TOKEN', agent['docker_arguments'])
                self.assertIn('PI_LAB_API_KEY', agent['docker_arguments'])
                self.assertEqual(document['endpoint']['api_key_env'], 'FIXTURE_ENDPOINT_API_KEY')

    def test_the_document_says_what_only_a_real_run_checks_about_the_host(self):
        document, _, _ = self.dry()
        text = ' '.join(document['not_checked'])
        for what in ('Docker Engine version', 'native ARM64', 'saved model environment', 'image'):
            self.assertIn(what, text)

    def test_a_template_that_holds_the_key_passes_the_dry_run_which_says_that_it_does_not_check_this(self):
        # Only a run that has taken the lease and read the key can tell; the dry run reads no key.
        self.endpoint.write_text(json.dumps({**ENDPOINT, 'model': '${PI_LAB_HOLDS_KEY_MODEL}'}))
        with mock.patch.dict(os.environ, {'PI_LAB_HOLDS_KEY_MODEL': ENDPOINT_CANARY}):
            document, out, err = self.dry()
        self.assertNotIn(ENDPOINT_CANARY, out + err)
        text = ' '.join(document['not_checked'])
        for what in ('template', 'the key itself', 'lease'):
            self.assertIn(what, text)

    def test_a_template_of_the_endpoint_file_is_shown_as_written(self):
        # A variable with a canary value inside a URL template: the value must not reach the document.
        template = 'http://example.invalid/${PI_LAB_ENVIRONMENT_CANARY}/v1'
        self.endpoint.write_text(json.dumps({**ENDPOINT, 'base_url': template, 'model': 'model-${PI_LAB_ENVIRONMENT_CANARY}'}))
        for fmt in ('text', 'json'):
            with self.subTest(format=fmt):
                document, out, err = self.dry(fmt=fmt)
                for canary in (CANARY, ENDPOINT_CANARY, APPLICATION_CANARY, ENV_CANARY):
                    self.assertNotIn(canary, out + err)
                view = document['endpoint']
                self.assertEqual((view['base_url'], view['host_base_url'], view['model']),
                                 (template, template, 'model-${PI_LAB_ENVIRONMENT_CANARY}'))
                self.assertEqual(view['templates']['fields'], ['base_url', 'host_base_url', 'model'])

    def test_a_plain_endpoint_has_no_template_note(self):
        document, _, _ = self.dry()
        self.assertNotIn('templates', document['endpoint'])

    def test_without_an_endpoint_file_the_saved_environment_is_left_to_the_run(self):
        document, _, _ = self.dry(endpoint=False)
        self.assertEqual(document['endpoint']['source'], 'saved environment')
        self.assertIsNone(document['secrets']['inference_key_variable'])

    def test_an_in_place_run_shows_the_project_as_the_workspace(self):
        document, _, _ = self.dry('--in-place')
        self.assertEqual(document['workspace']['mode'], 'IN_PLACE_ORIGINAL_FILES')
        self.assertEqual(document['workspace']['path'], str(self.project))
        mounts = [item for item in document['stages'][1]['docker_arguments'] if item.endswith('dst=/workspace,bind-recursive=disabled')]
        self.assertEqual(mounts, [f'type=bind,src={self.project},dst=/workspace,bind-recursive=disabled'])

    def test_overrides_and_the_requested_limits_are_shown(self):
        document, _, _ = self.dry('--max-turns', 7, '--memory', '2g', '--cpus', 1, '--platform', 'linux/arm64')
        self.assertEqual(document['limits']['budget_overrides'], {'max_turns': 7})
        self.assertEqual(document['plan']['agents'][0]['max_turns'], 7)
        self.assertEqual(document['limits']['resources_requested']['memory'], '2g')
        probe = document['stages'][0]['docker_arguments']
        self.assertEqual(probe[probe.index('--memory') + 1], '2048m')  # as the run spells it
        self.assertEqual(probe[probe.index('--platform') + 1], 'linux/arm64')
        self.assertIn('never above', document['limits']['resources_effective'])

    def test_setup_and_check_stages_follow_their_network_permission(self):
        self.plan.write_text(json.dumps({**PLAN, 'setup': [{'name': 'deps', 'argv': ['pip', 'install'], 'network': 'inherit'}]}))
        document, _, _ = self.dry('--allow-setup-network')
        setup = next(stage for stage in document['stages'] if stage['kind'] == 'setup')
        self.assertEqual((setup['network'], setup['command']), ('bridge', ['pip', 'install']))

    def test_every_bundled_plan_in_both_formats(self):
        expected_refusal = {'external.plan.json': 'selection-conflict', 'roles.plan.json': 'dry-run-unsupported'}
        plans = [*sorted((ROOT / 'assets').glob('*.plan.json')), *sorted((ROOT / 'examples').glob('*/*.plan.json'))]
        self.assertGreaterEqual(len(plans), 9)
        for plan in plans:
            raw = json.loads(plan.read_text())
            project = self.root / ('project-' + plan.parent.name + '-' + plan.stem)
            for name in [*raw.get('required_paths', []), *raw.get('protected_paths', [])]:
                path = project / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.mkdir(exist_ok=True) if '.' not in path.name else path.write_text('x')
            project.mkdir(exist_ok=True)
            for fmt in ('text', 'json'):
                with self.subTest(plan=str(plan.relative_to(ROOT)), format=fmt):
                    argv = ['run', '--project', str(project), '--plan', str(plan), '--endpoint', str(self.endpoint),
                            '--results-dir', str(self.results), '--lock-file', str(self.lease), '--dry-run',
                            '--allow-setup-network', '--allow-check-network']
                    if plan.name in expected_refusal:
                        argv.remove('--endpoint')
                        argv.remove(str(self.endpoint))
                        code, out, err = self.invoke(argv, fmt)
                        self.assertEqual(code, 2, err)
                        self.assertIn(expected_refusal[plan.name], err)
                        continue
                    code, out, err = self.invoke(argv, fmt)
                    self.assertEqual(code, 0, err)
                    document = json.loads(out)
                    self.assertEqual((document['document_type'], document['status']), ('run_dry_run', 'DRY_RUN'))
                    self.assertEqual([agent['name'] for agent in document['plan']['agents']], [agent.get('name', f'agent-{i + 1}')
                                                                                              for i, agent in enumerate(raw['agents'])])
                    self.assertEqual(len([s for s in document['stages'] if s['kind'] == 'agent']), len(raw['agents']))
                    self.assertEqual(len([s for s in document['stages'] if s['kind'] == 'check']), len(raw['checks']))


class UnsupportedDryRunTests(Fixture):
    """A run that cannot be shown offline is refused, never half shown."""

    def unsupported(self, *extra, **layout):
        message = self.refused(self.options('--dry-run', *extra, **layout), 'dry-run-unsupported')
        self.assertIn('--dry-run cannot show this run', message)
        return message

    def test_indexed_inference(self):
        self.assertIn('indexed inference', self.unsupported('--inference-env', 'local', endpoint=False))
        self.plan.write_text(json.dumps({**PLAN, 'schema': 2, 'inference_bindings': {'dev': 'local'}}))
        self.assertIn('indexed inference', self.unsupported(endpoint=False))

    def test_an_endpoint_only_network(self):
        self.endpoint.write_text(json.dumps({**ENDPOINT, 'base_url': 'http://models.example.invalid:8000/v1'}))
        self.assertIn('endpoint-only', self.unsupported('--network', 'endpoint-only'))

    def test_native_tool_budgets(self):
        self.plan.write_text(json.dumps({**PLAN, 'agents': [{**PLAN['agents'][0], 'max_tool_calls': 20, 'reporting_reserve_calls': 2, 'reporting_reserve_seconds': 60}]}))
        self.assertIn('native tool budgets', self.unsupported())

    def test_the_browser_sandbox_policy_with_its_own_profile(self):
        self.assertIn('browser sandbox policy', self.unsupported('--profile', 'browser', '--browser-sandbox-policy', 'chromium-userns',
                                                                 '--platform', 'linux/arm64'))

    def test_a_compiled_plan(self):
        fixture = preparation_fixture.PreparationTests(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        compiled = Path(fixture.compile()['root']) / 'plan.json'
        argv = ['run', '--compiled-plan', str(compiled), '--project', str(self.project), '--results-dir', str(self.results),
                '--lock-file', str(self.lease), '--session', 'conversation', '--dry-run']
        message = self.refused(argv, 'dry-run-unsupported')
        self.assertIn('compiled application plan', message)

    def test_a_refusal_still_comes_first_when_the_command_line_is_wrong(self):
        self.refused(self.options('--dry-run', project=False), 'invalid-arguments')
        self.refused(self.options('--dry-run', '--max-turns', 0), 'budget-override-invalid')


class HelpTests(unittest.TestCase):
    def test_only_run_has_the_option_and_it_states_its_default(self):
        commands = next(action for action in lab.parser()._actions if getattr(action, 'choices', None) and 'run' in action.choices).choices
        options = {name: [option for item in commands[name]._actions for option in item.option_strings] for name in ('run', 'smoke')}
        self.assertIn('--dry-run', options['run'])
        self.assertNotIn('--dry-run', options['smoke'])
        action = next(item for item in commands['run']._actions if '--dry-run' in item.option_strings)
        self.assertIs(action.default, False)
        self.assertIn('(default: off', action.help)


def shutil_copy(source, destination):
    shutil.copytree(source, destination)


if __name__ == '__main__':
    unittest.main()
