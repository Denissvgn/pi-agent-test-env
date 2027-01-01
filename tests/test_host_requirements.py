"""A host or a plan that cannot work is refused at the start, with the reason and the remedy.

The commands run as real processes with a fake `docker` first on PATH. It answers `info`, `context` and
`version` from a description of the engine, writes down every call, and refuses everything else, so a container,
an image request or a build that starts is seen. No Docker is called.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
PI_LAB = ROOT / 'scripts' / 'pi_lab.py'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import application_client  # noqa: E402
import contract_fixture  # noqa: E402
import browser_security  # noqa: E402
import host_support  # noqa: E402
import indexed_contract  # noqa: E402
import indexed_execution  # noqa: E402
import native_budget_execution  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import resources  # noqa: E402

FAKE_DOCKER = '''#!{python}
import json, sys
state = json.load(open({state!r}))
argv = sys.argv[1:]
with open({state!r} + '.calls', 'a') as log: log.write(json.dumps(argv) + '\\n')
if argv[:1] == ['info'] and state.get('info_error'):
    sys.stderr.write(state['info_error']); sys.exit(125)
if argv == ['info', '--format', '{{{{json .}}}}']: print(json.dumps(state['info']))
elif argv == ['info', '--format', '{{{{.ID}}}}']: print(state['info']['ID'])
elif argv == ['context', 'show']: print('default')
elif argv[:2] == ['context', 'inspect']: print(json.dumps([{{'Endpoints': {{'docker': {{'Host': state.get('host', 'unix:///var/run/docker.sock')}}}}}}]))
elif argv[:1] == ['version']: print(json.dumps(state.get('server', {{'Components': [{{'Name': 'Engine'}}]}})))
elif argv[:2] == ['image', 'inspect'] and state.get('image_error'): sys.stderr.write(state['image_error']); sys.exit(1)
elif argv[:2] == ['image', 'inspect']:
    print(json.dumps([{{'Id': 'sha256:' + 'a' * 64, 'Os': 'linux', 'Architecture': 'arm64', 'Config': {{}}}}]) if '--format' not in argv else 'arm64')
elif argv[:1] == ['run'] and 'run_error' in state:
    if state.get('child_started'): open(argv[argv.index('--cidfile') + 1], 'w').write('a' * 64)
    sys.stderr.write(state['run_error']); sys.exit(125)
elif argv[:1] == ['ps']: pass
elif argv[:2] in (['container', 'inspect'],) or argv[:1] in (['rm'], ['inspect']): sys.stderr.write('No such container: ' + argv[-1]); sys.exit(1)
else: sys.stderr.write('unexpected fixture docker command'); sys.exit(64)
'''
ENGINE = {'ID': 'fixture-daemon', 'OSType': 'linux', 'Architecture': 'aarch64', 'ServerVersion': '27.3.1',
          'NCPU': 8, 'MemTotal': 16 * 1024 ** 3, 'SecurityOptions': ['name=seccomp,profile=builtin', 'name=cgroupns']}
# The shape of `podman info --format '{{json .}}'`, and of a Docker client that asks Podman's compatible API.
PODMAN_SHIM = {'host': {'arch': 'arm64', 'buildahVersion': '1.37.3', 'os': 'linux'}, 'store': {}, 'registries': {},
               'version': {'APIVersion': '5.2.3', 'Version': '5.2.3'}}
PODMAN_SERVER = {'Version': '5.2.3', 'Components': [{'Name': 'Podman Engine', 'Version': '5.2.3'}, {'Name': 'Conmon'}]}
OLD = '24.0.7'
PLAN = {'schema': 1, 'name': 'fixture', 'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
BUDGETED = {**PLAN, 'agents': [{**PLAN['agents'][0], 'max_tool_calls': 5, 'reporting_reserve_calls': 1, 'reporting_reserve_seconds': 60}]}
UPGRADE = 'Upgrade Docker Engine or Docker Desktop to 25.0 or later'


class Host(unittest.TestCase):
    """A private home, project, plan and lease, with the fake docker first on PATH."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / 'docker.json'
        binary = self.root / 'bin' / 'docker'
        binary.parent.mkdir()
        binary.write_text(FAKE_DOCKER.format(python=sys.executable, state=str(self.state)))
        binary.chmod(0o755)
        for name in ('home', 'project', 'secrets'):
            (self.root / name).mkdir(mode=0o700)
        (self.root / 'project' / 'code.py').write_text('pass')
        self.write('plan.json', PLAN)
        self.write('budgeted.json', BUDGETED)
        self.write('endpoint.json', {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
                                     'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'})
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith(('PI_APP_', 'PI_LAB_', 'DOCKER_'))}
        self.environment.update(HOME=str(self.root / 'home'), PATH=f'{binary.parent}:/usr/bin:/bin', PYTHONDONTWRITEBYTECODE='1',
                                PI_LAB_SECRETS_DIR=str(self.root / 'secrets'), FIXTURE_ENDPOINT_API_KEY='fixture-key-value')
        self.engine()

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value))

    def engine(self, info=None, *, replace=None, **state):
        """Describe the engine: fields that differ from a good ARM64 one, or a whole other `docker info`."""
        described = replace if replace is not None else {k: v for k, v in {**ENGINE, **(info or {})}.items() if v is not None}
        self.state.write_text(json.dumps({'info': described, **state}))
        Path(str(self.state) + '.calls').write_text('')

    def calls(self):
        return [json.loads(line) for line in Path(str(self.state) + '.calls').read_text().splitlines()]

    def command(self, *argv):
        return subprocess.run([sys.executable, str(PI_LAB), *argv], env=self.environment, cwd=self.root,
                              capture_output=True, text=True, timeout=60)

    def run_command(self, *extra, plan='plan.json'):
        return self.command('run', '--project', 'project', '--plan', plan, '--endpoint', 'endpoint.json',
                            '--results-dir', 'results', '--lock-file', str(self.root / 'lease'), *extra)

    def ensure(self, *extra):
        return self.command('ensure-image', '--policy', 'auto', '--pi-version', '1.5.2', '--lock-file', str(self.root / 'lease'), *extra)

    def doctor(self, *extra):
        done = self.command('doctor', '--skip-network', '--endpoint', 'endpoint.json', '--lock-file', str(self.root / 'lease'), *extra)
        return done, {row['check']: row for row in json.loads(done.stdout)['checks']}

    def nothing_started(self):
        """Only questions about the engine were asked: no container, image, network or build command."""
        self.assertEqual({call[0] for call in self.calls()} - {'info', 'context', 'version'}, set(), self.calls())


class EngineVersionTests(Host):
    def test_an_old_engine_blocks_run_smoke_preflight_ensure_image_and_browser_check(self):
        lease = ('--lock-file', str(self.root / 'lease'))
        commands = {
            'run': lambda: self.run_command(),
            'smoke': lambda: self.command('smoke', '--endpoint', 'endpoint.json', '--results-dir', 'results', *lease),
            'preflight': lambda: self.command('preflight', '--endpoint', 'endpoint.json', '--results-dir', 'results', *lease),
            'ensure-image': lambda: self.ensure(),
            'browser-check': lambda: self.command('browser-check', '--image', 'fixture', '--profile', 'browser', '--results-dir', 'results', *lease)}
        for name, command in commands.items():
            with self.subTest(command=name):
                self.engine({'ServerVersion': OLD})
                done = command()
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn('BLOCKED [docker-too-old]', done.stderr)
                self.assertIn("'24.0.7' is older than 25.0", done.stderr)
                self.assertIn('Remedy: ' + UPGRADE, done.stderr)
                self.nothing_started()

    def test_the_sealed_result_of_a_blocked_run_names_the_engine(self):
        self.engine({'ServerVersion': OLD})
        result = json.loads(self.run_command().stdout)
        self.assertEqual((result['status'], result['infrastructure']['reason'], result['infrastructure']['phase'],
                          result['verdict']['attribution']), ('BLOCKED', 'docker-too-old', 'host', 'infrastructure'))

    def test_doctor_reports_the_old_engine_once_and_does_not_crash(self):
        self.engine({'ServerVersion': OLD})
        for extra in ((), ('--probe-image',)):
            with self.subTest(extra=extra):
                done, rows = self.doctor(*extra)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual((rows['docker']['status'], rows['docker-version']['status']), ('ok', 'fail'))
                self.assertEqual(rows['docker-version']['reason'], 'docker-too-old')
                self.assertTrue(rows['docker-version']['remedy'].startswith(UPGRADE))
                self.assertIn('docker-context', rows)
                if extra:
                    self.assertEqual(rows['image-probe']['reason'], 'docker-too-old')
                self.assertFalse([call for call in self.calls() if call[0] in ('run', 'create', 'build', 'buildx', 'pull')])

    def test_json_format_prints_one_failure_object_and_one_document(self):
        self.engine({'ServerVersion': OLD})
        done = self.ensure('--format', 'json')
        self.assertEqual((json.loads(done.stderr)['reason'], json.loads(done.stdout)['reason']), ('docker-too-old', 'docker-too-old'))

    def test_the_version_is_compared_by_numbers_whatever_its_suffix(self):
        for text, too_old in {'25.0.0': False, '25.0.3': False, '27.3.1-rd': False, '25.0.0-rc.1': False, '28.0.0+dfsg': False,
                              '100.1': False, 'v26.1.4': False, '25.0.14m1': False, OLD: True, '24.9': True, '9.0.1': True,
                              '20.10.24+dfsg1': True, '1.13.1': True}.items():
            with self.subTest(version=text):
                self.assertIsNotNone(host_support.engine_version(text))
                self.assertIs(host_support.engine_too_old(text), too_old)

    def test_a_version_that_proves_nothing_is_admitted_and_named(self):
        for version in (None, '', 'library-import', '0.0.0-dev', '0.0.0-20260101000000-abc', 'dev', '25', 7):
            with self.subTest(version=version):
                self.assertIsNone(host_support.engine_version(version))
                self.assertFalse(host_support.engine_too_old(version))
        for version in (None, 'library-import', '0.0.0-dev'):
            with self.subTest(command='run', version=version):
                self.engine({'ServerVersion': version}, image_error='Error: No such image: fixture')
                done = self.run_command()
                self.assertIn('BLOCKED [image-missing]', done.stderr)  # the next check, so the engine was admitted
                self.assertIn('cannot be compared with the minimum, 25.0', done.stderr)
                done, rows = self.doctor()
                self.assertEqual((rows['docker-version']['status'], 'reason' in rows['docker-version']), ('warn', False))

    def test_a_good_engine_is_admitted_without_a_word_or_a_further_question(self):
        self.engine(image_error='Error: No such image: fixture')
        done = self.run_command()
        self.assertIn('BLOCKED [image-missing]', done.stderr)
        self.assertNotIn('compared', done.stderr)
        self.assertNotIn('version', {call[0] for call in self.calls()})
        done, rows = self.doctor()
        self.assertEqual((rows['docker-version']['status'], rows['platform-capabilities']['status']), ('ok', 'ok'))

    def test_doctor_without_docker_skips_the_new_checks(self):
        self.engine(info_error='Cannot connect to the Docker daemon. Is the docker daemon running?')
        _, rows = self.doctor()
        self.assertEqual(rows['docker']['reason'], 'docker-daemon-unavailable')
        self.assertEqual({rows[name]['status'] for name in ('docker-version', 'platform-capabilities', 'docker-seccomp', 'docker-vsock')},
                         {'skip'})


class SeccompTests(Host):
    """What the daemon says about its seccomp profile: named by doctor and before a run, and never its path."""

    PATH = '/etc/docker/fixture,profile.json'
    ANSWERS = {'builtin': ['name=apparmor', 'name=seccomp,profile=builtin'], 'unconfined': ['name=seccomp,profile=unconfined', 'name=cgroupns'],
               'own': ['name=seccomp,profile=' + PATH], 'none': ['name=apparmor', 'name=cgroupns'], 'unknown': 'text'}

    def answered(self, options, **info):
        self.engine({'SecurityOptions': options, **info}, image_error='Error: No such image: fixture')

    def test_each_answer_has_one_meaning(self):
        for expected, options in self.ANSWERS.items():
            self.assertEqual(host_support.seccomp_profile({'SecurityOptions': options}), expected)
        for expected, info in (('none', {'SecurityOptions': None}), ('none', {'SecurityOptions': []}), ('unknown', {}), ('unknown', None),
                               ('unknown', {'SecurityOptions': [7]}), ('unknown', {'SecurityOptions': ['name=seccomp']}),
                               ('none', {'SecurityOptions': ['name=seccomp-other,profile=builtin']})):
            self.assertEqual(host_support.seccomp_profile(info), expected, info)

    def test_doctor_and_a_run_name_every_other_answer_than_the_default(self):
        for state, options in self.ANSWERS.items():
            with self.subTest(state=state):
                self.answered(options)
                done, rows = self.doctor()
                row = rows['docker-seccomp']
                self.assertEqual((row['status'], row['detail']), ('ok' if state == 'builtin' else 'warn', host_support.SECCOMP_TEXT[state]))
                ran = self.run_command()
                self.assertIn('BLOCKED [image-missing]', ran.stderr)  # the next check: no answer stops a run on a bridge
                self.assertEqual(ran.stderr.count('Note: ' + host_support.SECCOMP_TEXT[state] + '.'), int(state in ('unconfined', 'own', 'none')))
                self.assertEqual(ran.stderr.count('seccomp'), ran.stderr.count(host_support.SECCOMP_TEXT[state]) * host_support.SECCOMP_TEXT[state].count('seccomp'))
                for text in (done.stdout, done.stderr, ran.stdout, ran.stderr):
                    self.assertNotIn('fixture,profile', text)

    def test_a_command_that_looks_at_the_host_twice_prints_the_note_once(self):
        args = argparse.Namespace(native_platform='linux/arm64', network='bridge')
        with mock.patch.dict(lab.OUTPUT, kernel_filters=False), mock.patch.object(lab, 'note') as note:
            for _ in range(2):
                lab.note_kernel_filters(args, {'SecurityOptions': self.ANSWERS['unconfined']})
        note.assert_called_once()

    def test_only_endpoint_only_is_refused_and_only_without_seccomp(self):
        for state, options in self.ANSWERS.items():
            with self.subTest(state=state):
                self.answered(options)
                done = self.run_command('--network', 'endpoint-only')
                self.assertEqual(done.returncode, 2)
                self.assertIn('BLOCKED [egress-not-contained]' if state == 'none' else 'BLOCKED [image-missing]', done.stderr)
                if state == 'none':
                    self.assertIn('reports no seccomp support', done.stderr)
                    self.nothing_started()

    def test_the_proof_of_doctor_is_refused_without_seccomp(self):
        self.answered(self.ANSWERS['none'])
        _, rows = self.doctor('--egress-proof', '--image', 'fixture')
        self.assertEqual((rows['egress-containment']['status'], rows['egress-containment']['reason']), ('fail', 'egress-not-contained'))
        self.assertIn('kernel supports seccomp', rows['egress-containment']['remedy'])
        self.assertFalse([call for call in self.calls() if call[0] in ('run', 'create', 'network')])
        # The image probe of the same command is not part of the mode.
        _, rows = self.doctor('--egress-proof', '--probe-image', '--image', 'fixture')
        self.assertNotEqual(rows['image-probe'].get('reason'), 'egress-not-contained')

    def test_an_amd64_engine_is_named_unless_it_is_new_enough_and_has_a_policy(self):
        seccomp = 'name=seccomp,profile=builtin'
        cases = [('29.8.0', ['name=apparmor', seccomp], []), ('29.10.1', ['name=apparmor,profile=default', seccomp], []),
                 ('30.0.0', [seccomp, 'name=selinux'], []), ('29.7.2', ['name=apparmor', seccomp], ['is older']),
                 ('28.0.4', [seccomp], ['is older', 'reports neither']), ('29.8.0', [seccomp], ['reports neither']),
                 ('29.10.1', ['name=apparmor,profile=unconfined', seccomp], ['reports neither']),
                 ('29.10.1', ['name=apparmor,profile=/etc/docker/fixture', seccomp], ['reports neither']),
                 ('library-import', ['name=apparmor', seccomp], ['is not known']), ('29.8.0', None, ['reports neither'])]
        for version, options, parts in cases:
            with self.subTest(version=version, options=options):
                info = {'ServerVersion': version, 'SecurityOptions': options}
                gap = host_support.vsock_gap(info, 'linux/amd64')
                self.assertEqual(bool(gap), bool(parts))
                self.assertEqual([part for part in ('is older', 'is not known', 'reports neither') if part in gap], parts)
                self.assertNotIn('/etc/', gap)
                self.assertEqual(host_support.vsock_gap(info, 'linux/arm64'), '')

    def test_doctor_names_the_amd64_gap_and_a_run_only_with_endpoint_only(self):
        for version, options, status in (('28.0.4', ['name=apparmor', 'name=seccomp,profile=builtin'], 'warn'),
                                         ('29.8.0', ['name=apparmor', 'name=seccomp,profile=builtin'], 'ok')):
            with self.subTest(version=version):
                self.answered(options, Architecture='x86_64', ServerVersion=version)
                row = self.doctor()[1]['docker-vsock']
                self.assertEqual(row['status'], status)
                self.assertIn(host_support.VSOCK_UNSEEN, row['detail'])
                self.assertNotIn('AF_VSOCK', self.run_command().stderr)
                done = self.run_command('--network', 'endpoint-only')
                self.assertEqual(done.stderr.count('AF_VSOCK'), int(status == 'warn'))
                self.assertIn('BLOCKED [image-missing]', done.stderr)
        self.engine()
        self.assertEqual(self.doctor()[1]['docker-vsock']['status'], 'ok')
        self.assertNotIn('AF_VSOCK', self.run_command('--network', 'endpoint-only').stderr)


class EnsureImageTests(Host):
    def test_an_engine_failure_during_the_probe_starts_no_build(self):
        cases = {
            'docker-daemon-unavailable': {'image_error': 'Cannot connect to the Docker daemon at unix:///var/run/docker.sock.'},
            'docker-permission-denied': {'image_error': 'permission denied while trying to connect'},
            'docker-too-old': {'run_error': "docker: invalid argument \"type=bind\" for \"--mount\" flag: unexpected key 'bind-recursive'"},
            'docker-error': {'run_error': 'docker: Error response from daemon: requested runtime is unavailable.'},
        }
        for reason, state in cases.items():
            with self.subTest(reason=reason):
                self.engine(**state)
                done = self.ensure('--reuse', 'another-candidate')
                self.assertEqual(done.returncode, 2)
                self.assertIn(f'BLOCKED [{reason}]', done.stderr)
                self.assertFalse([call for call in self.calls() if call[0] in ('buildx', 'build', 'pull')])
                self.assertFalse([call for call in self.calls() if 'another-candidate' in call])

    def test_a_docker_command_that_fails_or_times_out_at_a_candidate_starts_no_build(self):
        receipt = {'id': 'sha256:' + 'a' * 64, 'capabilities': contract_fixture.capabilities()}
        refused = argparse.Namespace(returncode=1, stdout='', stderr='synthetic refusal of the daemon')
        unnamed = argparse.Namespace(returncode=1, stdout='', stderr='Error: No such image: wanted')
        cases = {'a silent inspect': (['docker', 'image', 'inspect', 'first'], subprocess.TimeoutExpired('docker', 30), None),
                 'a failed start': (['docker', 'image', 'inspect', 'first'], OSError('synthetic start failure'), None),
                 'a refused tag': (['docker', 'image', 'tag', receipt['id'], 'wanted'], [unnamed, refused], receipt)}
        for name, (argv, answer, probed) in cases.items():
            with self.subTest(case=name), contextlib.ExitStack() as stack:
                args = lab.parser().parse_args(['ensure-image', '--policy', 'auto', '--pi-version', '1.5.2', '--image', 'first',
                                                '--reuse', 'second'])
                stack.enter_context(mock.patch.object(lab, 'require_host', return_value={}))
                if probed:  # the first candidate is suitable, and only naming it as the wanted image fails
                    args.image, args.reuse = 'wanted', ['second']
                    stack.enter_context(mock.patch.object(lab, 'probe_image', side_effect=[lab.LabError('not here', 'image-missing'), probed]))
                    stack.enter_context(mock.patch.object(lab, 'admit_image', return_value={'release': '1.5.2'}))
                docker = stack.enter_context(mock.patch.object(lab.subprocess, 'run', side_effect=answer))
                build = stack.enter_context(mock.patch.object(lab, 'limited_build', side_effect=AssertionError('a build started')))
                with self.assertRaises(lab.LabError) as caught:
                    lab.ensure_image(args)
                self.assertEqual(caught.exception.reason, 'command-failed')
                asked = [['docker', 'image', 'inspect', 'wanted']] if probed else []  # what has the name already
                self.assertEqual([call.args[0] for call in docker.call_args_list], [*asked, argv])
                build.assert_not_called()

    def test_a_remote_engine_starts_no_build(self):
        self.engine(host='ssh://builder.invalid')
        done = self.ensure()
        self.assertIn('BLOCKED [docker-remote]', done.stderr)
        self.nothing_started()

    def test_an_image_failure_still_tries_the_next_candidate_and_then_builds(self):
        for state in ({'image_error': 'Error: No such image: fixture'},
                      {'run_error': 'Synthetic image probe failed', 'child_started': True}):
            with self.subTest(state=state):
                self.engine(**state)
                done = self.ensure('--reuse', 'another-candidate')
                self.assertEqual(done.returncode, 2)  # the fixture refuses buildx
                calls = self.calls()
                self.assertTrue([call for call in calls if 'another-candidate' in call])
                self.assertIn(['buildx', 'version'], calls)


class PodmanTests(Host):
    def test_podman_is_named_behind_the_shim_behind_a_docker_client_and_when_it_fails(self):
        message = 'Cannot connect to Podman. Please verify your connection to the Linux system\nError: unable to connect\n'
        for name, state in {'shim': {'replace': PODMAN_SHIM},
                            'compatible API': {'info': {'ServerVersion': '5.2.3'}, 'server': PODMAN_SERVER},
                            'compatible API without a version': {'info': {'ServerVersion': None}, 'server': PODMAN_SERVER},
                            'stopped machine': {'info_error': message}}.items():
            with self.subTest(sign=name):
                self.engine(**state)
                for done in (self.run_command(), self.ensure()):
                    self.assertEqual(done.returncode, 2)
                    self.assertIn('BLOCKED [unsupported-engine]', done.stderr)
                    self.assertIn('Podman', done.stderr)
                self.nothing_started()
                done, rows = self.doctor('--probe-image')
                self.assertEqual(done.returncode, 2)
                self.assertEqual((rows['docker']['status'], rows['docker']['reason']), ('fail', 'unsupported-engine'))
                self.assertEqual({rows[check]['status'] for check in ('docker-version', 'platform-capabilities', 'image')}, {'skip'})

    def test_a_name_alone_is_no_sign_of_podman(self):
        self.engine({'Name': 'podman-host'}, host='unix:///run/user/1000/podman/podman.sock',
                    image_error='Error: No such image: fixture')
        self.assertIn('BLOCKED [image-missing]', self.run_command().stderr)
        self.engine(info_error='Cannot connect to the Docker daemon at unix:///run/podman/podman.sock. Is the docker daemon running?')
        self.assertIn('BLOCKED [docker-daemon-unavailable]', self.run_command().stderr)
        self.assertFalse(host_support.podman_info({**PODMAN_SHIM, 'OSType': 'linux'}))
        for text in ('', 'null', '[]', '{"Components": null}', '{"Components": [{"Name": "Engine"}]}', 'not JSON'):
            self.assertFalse(host_support.podman_components(text))


class PlatformTests(Host):
    AMD64 = {'Architecture': 'x86_64'}

    def test_a_native_budget_is_refused_on_amd64_before_anything_starts(self):
        for extra in ((), ('--platform', 'linux/arm64'), ('--platform', 'linux/amd64')):
            with self.subTest(extra=extra):
                self.engine(self.AMD64)
                done = self.run_command(*extra, plan='budgeted.json')
                self.assertEqual(done.returncode, 2)
                self.assertIn('BLOCKED [feature-requires-arm64]', done.stderr)
                self.assertIn('max_tool_calls', done.stderr)
                self.assertIn('this daemon is linux/amd64', done.stderr)
                result = json.loads(done.stdout)
                self.assertEqual((result['infrastructure']['reason'], result['infrastructure']['phase'], result['verdict']['attribution']),
                                 ('feature-requires-arm64', 'host', 'configuration'))
                self.nothing_started()

    def test_the_browser_policy_is_refused_on_amd64_for_run_and_smoke(self):
        options = ('--profile', 'browser', '--browser-sandbox-policy', 'chromium-userns')
        for command in (lambda: self.run_command(*options),
                        lambda: self.command('smoke', '--endpoint', 'endpoint.json', '--results-dir', 'results',
                                             '--lock-file', str(self.root / 'lease'), *options)):
            self.engine(self.AMD64)
            self.assertIn('BLOCKED [feature-requires-arm64]', command().stderr)
            self.nothing_started()

    def test_other_plans_run_on_amd64_and_a_budget_runs_on_arm64(self):
        missing = 'Error: No such image: fixture'
        self.engine(self.AMD64, image_error=missing)
        self.assertIn('BLOCKED [image-missing]', self.run_command().stderr)
        self.engine(image_error=missing)
        self.assertIn('BLOCKED [image-missing]', self.run_command(plan='budgeted.json').stderr)

    def test_the_daemon_decides_and_not_the_machine_of_the_client(self):
        for machine, daemon, refused in (('arm64', 'x86_64', True), ('x86_64', 'aarch64', False)):
            args = argparse.Namespace(native_platform=None, compiled_plan='plan')
            with mock.patch.object(lab.platform, 'machine', return_value=machine):
                args.native_platform = lab.daemon_platform({'Architecture': daemon})
            with self.subTest(machine=machine, daemon=daemon), \
                    (self.assertRaises(lab.LabError) if refused else contextlib.nullcontext()):
                lab.require_platform_features(args, lab.required_features(args))

    def test_validate_plan_warns_without_docker_and_keeps_its_document(self):
        self.engine(self.AMD64)
        plain = self.command('validate-plan', '--plan', 'plan.json')
        warned = self.command('validate-plan', '--plan', 'budgeted.json')
        self.assertEqual((plain.returncode, plain.stderr), (0, ''))
        self.assertEqual(warned.returncode, 0)
        self.assertEqual(warned.stdout, plain.stdout)
        self.assertEqual(len(warned.stderr.splitlines()), 1)
        for part in ('Warning: ', 'max_tool_calls', 'linux/arm64', 'feature-requires-arm64'):
            self.assertIn(part, warned.stderr)
        self.assertEqual(self.calls(), [])

    def test_doctor_lists_what_the_platform_offers(self):
        self.engine(self.AMD64)
        _, rows = self.doctor()
        row = rows['platform-capabilities']
        self.assertEqual((row['status'], row['platform'], row['available']), ('warn', 'linux/amd64', []))
        self.assertEqual(row['unavailable'], sorted(host_support.ARM64_FEATURES))
        self.engine()
        _, rows = self.doctor()
        self.assertEqual((rows['platform-capabilities']['available'], rows['platform-capabilities']['unavailable']),
                         (sorted(host_support.ARM64_FEATURES), []))


class Passed(Exception):
    """The late refusal let the call through to the next step."""


class LateRefusalTests(unittest.TestCase):
    """The refusals deeper in the runner stay, and say what platform_capabilities says."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / 'workspace').mkdir()

    def native_budget(self, args):
        task = {'name': 'dev', 'tools': ['read'], 'max_tool_calls': 5}
        args.observed_pi_version = '1.5.2'
        with mock.patch.object(native_budget_execution.controls, 'read', side_effect=Passed):
            native_budget_execution.Coordinator(lab, args, 'image', self.root, self.root / 'workspace', {}, task, {}, [])

    def compiled_plan(self, args):
        authority = object.__new__(application_client.Authority)
        authority._launched, authority._grants = False, [object()]
        registry = mock.Mock()
        type(registry).daemon = mock.PropertyMock(side_effect=Passed)
        with mock.patch.object(application_client.Authority, 'revalidate'), \
                mock.patch.object(application_client.Authority, 'ensure_snapshot_clean'):
            application_client.OwnedHelper.start(authority, lab=lab, args=args, registry=registry, allocator=None, participant_resources=None)

    def indexed_budget(self, args):
        policy = {**resources.DEFAULTS, 'runtime': {'cpus': 1, 'memory': '1024m', 'pids_limit': 256, 'jobs': 1}}
        fake = mock.Mock()  # its require_platform_features lets everything pass: the second line is on trial
        fake.requested_policy.return_value = policy
        type(args).resource_report = mock.PropertyMock(side_effect=Passed)
        indexed_execution.capacity(args, fake, native=True)

    def chromium(self, args):
        args.profile, args.browser_sandbox_policy = 'browser', 'chromium-userns'
        browser_security.for_args(args)
        raise Passed

    def test_each_late_refusal_agrees_with_the_one_list(self):
        cases = {host_support.NATIVE_BUDGETS: (self.native_budget, native_budget_execution.NativeExecutionError),
                 host_support.COMPILED_PLAN: (self.compiled_plan, application_client.ClientError),
                 host_support.INDEXED_BUDGETS: (self.indexed_budget, indexed_contract.IndexedError),
                 host_support.CHROMIUM_USERNS: (self.chromium, browser_security.BrowserPolicySelectionError)}
        self.assertEqual(set(cases), set(host_support.ARM64_FEATURES))
        for native in ('linux/arm64', 'linux/amd64', 'linux/riscv64'):
            offered = host_support.platform_capabilities(native)
            for feature, (call, refusal) in cases.items():
                for selected in ('linux/arm64', native):
                    with self.subTest(feature=feature, native=native, selected=selected):
                        # A new class for each call: the indexed case puts a property on it.
                        args = type('Arguments', (argparse.Namespace,), {})(platform=selected, native_platform=native, in_place=False)
                        with self.assertRaises(Passed if feature in offered else refusal):
                            call(args)

    def test_indexed_admission_asks_the_list_right_after_the_host_check(self):
        for selected in (None, 'linux/arm64', 'linux/amd64'):
            with self.subTest(selected=selected):
                steps = []
                fake = mock.Mock(require_platform_features=lab.require_platform_features)
                fake.requested_policy.return_value = {**resources.DEFAULTS, 'runtime': {'cpus': 1, 'memory': '1024m', 'pids_limit': 256, 'jobs': 1}}
                args = argparse.Namespace(platform=selected)

                def host(value):
                    steps.append('host')
                    value.native_platform = 'linux/amd64'
                fake.require_host.side_effect = host
                with self.assertRaises(lab.LabError) as caught:
                    indexed_execution.capacity(args, fake, native=True)
                self.assertEqual((caught.exception.reason, steps), ('feature-requires-arm64', ['host']))
                fake.docker_info.assert_not_called()


class WindowsTests(unittest.TestCase):
    # The interpreter of a Windows host, as far as the program can see it: the platform name, and no fcntl.
    # The standard library is loaded first, because it too reads the platform name.
    START = ('import argparse,collections,copy,datetime,fnmatch,functools,hashlib,platform,runpy,shutil,signal,subprocess,sys,'
             'tempfile,threading,traceback,urllib.parse,uuid\n'
             'sys.platform=sys.argv[1];sys.modules["fcntl"]=None;script=sys.argv[2];sys.argv=sys.argv[2:]\n'
             'sys.path.insert(0,__import__("os").path.dirname(script));runpy.run_path(script,run_name="__main__")\n')

    def start(self, platform, *argv):
        with tempfile.TemporaryDirectory() as home:
            return subprocess.run([sys.executable, '-c', self.START, platform, str(PI_LAB), *argv], capture_output=True, text=True,
                                  timeout=60, env={**{k: v for k, v in os.environ.items() if not k.startswith('XDG_')}, 'HOME': home, 'PATH': '/usr/bin:/bin',
                                       'PYTHONDONTWRITEBYTECODE': '1'})

    def test_every_command_is_refused_with_one_line_that_names_wsl(self):
        for argv in (('--help',), ('--version',), (), ('run', '--help'), ('doctor',), ('no-such-command',), ('validate-plan', '--plan', 'x')):
            with self.subTest(argv=argv):
                done = self.start('win32', *argv)
                self.assertEqual((done.returncode, done.stdout), (2, ''))
                self.assertEqual(len(done.stderr.splitlines()), 1, done.stderr)
                self.assertNotIn('Traceback', done.stderr)
                self.assertIn('native Windows is not supported', done.stderr)
                self.assertIn('WSL 2', done.stderr)

    def test_json_format_gets_the_failure_object_on_one_line(self):
        for argv in (('doctor', '--format', 'json'), ('run', '--format=json')):
            with self.subTest(argv=argv):
                done = self.start('win32', *argv)
                self.assertEqual((done.returncode, done.stdout, len(done.stderr.splitlines())), (2, '', 1))
                failure = json.loads(done.stderr)
                self.assertEqual(set(failure), {'status', 'reason', 'phase', 'message', 'remedy', 'exit_code'})
                self.assertEqual((failure['status'], failure['exit_code']), ('BLOCKED', 2))
                self.assertIn(failure['reason'], reasons.CODES)

    def test_cygwin_and_wsl_are_not_native_windows(self):
        for platform in ('cygwin', 'linux', 'darwin'):
            self.assertIsNone(host_support.refuse_native_windows(platform, ['doctor']))
        done = self.start('cygwin', '--help')
        self.assertIn('fcntl', done.stderr)  # the refusal let it pass; this fixture has no fcntl


class ReasonTests(unittest.TestCase):
    def test_the_new_codes_have_the_fault_and_remedy_the_messages_promise(self):
        self.assertEqual({code: reasons.attribution(code) for code in ('docker-too-old', 'unsupported-engine', 'feature-requires-arm64')},
                         {'docker-too-old': 'infrastructure', 'unsupported-engine': 'infrastructure', 'feature-requires-arm64': 'configuration'})
        self.assertTrue(reasons.remedy('docker-too-old').startswith(UPGRADE))
        self.assertIn(host_support.MINIMUM_ENGINE_TEXT, reasons.meaning('docker-too-old'))
        # An old command in front of a new engine gets the same reason, so the remedy names both.
        self.assertIn('`docker` command', reasons.remedy('docker-too-old'))
        self.assertLessEqual(lab.ENGINE_REASONS, reasons.CODES)

    def test_a_compiled_plan_warns_offline(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            lab.warn_platform_features({host_support.COMPILED_PLAN})
            lab.warn_platform_features(set())
        self.assertEqual(len(errors.getvalue().splitlines()), 1)
        self.assertIn('compiled application plan', errors.getvalue())


if __name__ == '__main__':
    unittest.main()
