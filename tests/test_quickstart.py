"""`quickstart`: the seven steps, their order and arguments, the stop at the first failing step, the person's
confirmation, what a second invocation skips, and the JSON document.

Every step function is patched: no Docker, no image build, no model endpoint, no real run. HOME, the XDG and
PI_LAB_ directories and the current directory are temporary; the caller's XDG_ and PI_LAB_ variables are dropped."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
for _path in (ROOT / 'scripts', ROOT / 'runtime', Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import cli_defaults  # noqa: E402
import contract_fixture  # noqa: E402
from diagnostics import LabError  # noqa: E402
import lab_env  # noqa: E402
import pi_lab as lab  # noqa: E402
import quickstart  # noqa: E402
import release_contracts  # noqa: E402
import secret_store  # noqa: E402

NEWEST = release_contracts.RELEASES[-1]
LOW_IMPACT = str(ROOT / 'assets' / 'resources' / 'low-impact.json')
BASE = 'http://host.docker.internal:8000/v1'
HOST_ROUTE = 'http://127.0.0.1:8000/v1'
KEY = 'unit-test-key-' + 'x' * 32
STEP_NAMES = ['host', 'environment', 'key', 'image', 'preflight', 'smoke', 'run']


def run_result(status='PASS', code=0, stage=None, reason=None, checks='pass', run_dir='/runs/unit'):
    return {'schema': 2, 'document_type': 'run_result', 'status': status, 'exit_code': code, 'run_dir': run_dir,
            'infrastructure': {'status': 'ready', 'phase': 'agent', 'reason': None},
            'scoring': {'status': 'completed'}, 'task_result': {'status': checks},
            'verdict': {'outcome': 'pass' if code == 0 else 'turn_limit', 'phase': 'agent' if stage else None,
                        'stage': stage, 'reason': reason, 'exit_code': code}}


class Host:
    """The patched step functions, and the calls they saw in order."""

    def __init__(self, test):
        self.test = test
        self.calls = []
        self.models = ['unit-model']
        self.preflight_code = 0
        self.results = {'smoke': (0, run_result()), 'run': (0, run_result(run_dir='/runs/demo'))}
        self.image_error = None
        self.host_error = None

    def require_host(self, args):
        self.calls.append(('host', {'profile': args.profile, 'resources': args.resources}))
        if self.host_error:
            raise self.host_error
        args.platform = args.platform or 'linux/arm64'
        args.native_platform = 'linux/arm64'
        return {'docker_version': '27.0.0', 'native_platform': 'linux/arm64', 'selected_platform': args.platform}

    def discover(self, base_url, api_key_env, timeout=10.0, store=None):
        self.calls.append(('discover', {'base_url': base_url, 'api_key_env': api_key_env}))
        return {'base_url': base_url, 'api_key_env': api_key_env, 'models': [{'id': name} for name in self.models]}

    def save(self, args, validate, store, out, note):
        self.calls.append(('save', {'base_url': args.base_url, 'model': args.model, 'session': args.session,
                                    'no_auth': args.no_auth}))
        out({'saved': True, 'fingerprint': 'env:000000000000', 'host_gateway': False,
             'environment': {'base_url': args.base_url, 'model': args.model, 'api_key_env': 'PI_API_KEY',
                             'context_window': 32768, 'max_tokens': 10240},
             'defaults': {'max_tokens': {'value': 10240, 'source': 'fixture'}},
             'confirmed_for_session': args.session})
        return 0

    def ensure_image(self, args):
        self.calls.append(('image', {key: getattr(args, key) for key in
                                     ('image', 'policy', 'pi_version', 'profile', 'platform', 'resources')}))
        if self.image_error:
            raise self.image_error
        return {'schema': 1, 'document_type': 'image_receipt', 'action': 'built', 'reference': args.image,
                'release_contract': {'release': args.pi_version}}

    def preflight(self, args):
        self.calls.append(('preflight', self.runtime(args)))
        report = {'schema': 1, 'document_type': 'preflight_report', 'run_dir': '/runs/preflight'}
        if self.preflight_code:
            report.update(reason='endpoint-unreachable', remedy='Start the model server.')
        lab.emit_document(report)
        return self.preflight_code

    def run_suite(self, args, smoke=False):
        name = 'smoke' if smoke else 'run'
        self.calls.append((name, {**self.runtime(args), 'project': args.project, 'plan': args.plan}))
        code, result = self.results[name]
        lab.emit_document(result)
        return code

    @staticmethod
    def runtime(args):
        return {key: getattr(args, key) for key in ('image', 'profile', 'platform', 'resources', 'session')}

    def patches(self):
        @contextlib.contextmanager
        def no_lease(*args, **kwargs):
            yield None
        return [mock.patch.object(lab, 'require_host', side_effect=self.require_host),
                mock.patch.object(lab_env, 'discover', side_effect=self.discover),
                mock.patch.object(lab_env, 'save', side_effect=self.save),
                mock.patch.object(lab, 'ensure_image', side_effect=self.ensure_image),
                mock.patch.object(lab, 'preflight_only', side_effect=self.preflight),
                mock.patch.object(lab, 'run_suite', side_effect=self.run_suite),
                mock.patch.object(lab, 'admission_lock', side_effect=no_lease)]

    def names(self):
        return [name for name, _ in self.calls]


class QuickstartCase(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix='quickstart-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.directory, ignore_errors=True))
        home = self.directory / 'home'
        home.mkdir()
        self.environ = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(home),
                        'XDG_CONFIG_HOME': str(home / '.config'), 'XDG_STATE_HOME': str(home / '.local/state'),
                        'XDG_CACHE_HOME': str(home / '.cache'), 'XDG_DATA_HOME': str(home / '.local/share'),
                        'PI_LAB_CONFIG_DIR': str(home / 'config'), 'PI_LAB_STATE_DIR': str(home / 'state'),
                        'PI_LAB_SECRETS_DIR': str(home / 'secrets'), 'PYTHONDONTWRITEBYTECODE': '1',
                        'PI_API_KEY': KEY}
        patcher = mock.patch.dict(os.environ, self.environ, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        here = os.getcwd()
        work = self.directory / 'work'
        work.mkdir()
        os.chdir(work)
        self.addCleanup(os.chdir, here)
        terminal = mock.patch.object(secret_store, 'has_terminal', return_value=False)
        terminal.start()
        self.addCleanup(terminal.stop)
        self.host = Host(self)

    def quickstart(self, *argv, patches=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for patch in (self.host.patches() if patches is None else patches):
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = lab.cli(['quickstart', *argv])
        return code, out.getvalue(), err.getvalue()

    def defaults_file(self):
        return lab_env.config_dir() / cli_defaults.USER_FILE


class OrderTests(QuickstartCase):
    def test_the_steps_run_in_the_decided_order_with_the_decided_arguments(self):
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.host.names(), ['host', 'discover', 'save', 'image', 'preflight', 'smoke', 'run'])
        calls = dict(self.host.calls)
        self.assertEqual(calls['host'], {'profile': 'core', 'resources': LOW_IMPACT})
        # Discovery asks the host route; the container route is what is saved.
        self.assertEqual(calls['discover'], {'base_url': HOST_ROUTE, 'api_key_env': 'PI_API_KEY'})
        self.assertEqual({k: calls['save'][k] for k in ('base_url', 'model', 'no_auth')}, {'base_url': BASE, 'model': 'unit-model',
                                                                                         'no_auth': False})
        session = calls['save']['session']
        self.assertTrue(session)
        self.assertEqual(calls['image'], {'image': 'pi-agent-tests:core-' + NEWEST, 'policy': 'auto', 'pi_version': NEWEST,
                                          'profile': 'core', 'platform': 'linux/arm64', 'resources': LOW_IMPACT})
        runtime = {'image': 'pi-agent-tests:core-' + NEWEST, 'profile': 'core', 'platform': 'linux/arm64',
                   'resources': LOW_IMPACT, 'session': session}
        self.assertEqual(calls['preflight'], runtime)
        self.assertEqual(calls['smoke'], {**runtime, 'project': None, 'plan': None})
        self.assertEqual(calls['run'], {**runtime, 'project': str(ROOT / 'examples/python-project'),
                                        'plan': str(ROOT / 'assets/python-feature.plan.json')})
        lines = out.splitlines()
        self.assertEqual([line.split(':')[0] for line in lines[:7]], [f'{n}/7 {name}' for n, name in enumerate(STEP_NAMES, 1)])
        self.assertIn(f'export PI_LAB_SESSION={session}', lines)
        self.assertIn('Run directory: /runs/demo', lines)
        written = json.loads(self.defaults_file().read_text())
        self.assertEqual(written, {'schema': 1, 'image': 'pi-agent-tests:core-' + NEWEST, 'resources': 'bundled:low-impact',
                                   'host_gateway': False})
        self.assertEqual(stat.S_IMODE(self.defaults_file().stat().st_mode), 0o600)

    def test_a_given_project_and_plan_are_run_instead_of_the_demo(self):
        project = self.directory / 'project'
        project.mkdir()
        (project / 'pi-plan.json').write_text((ROOT / 'assets/python-feature.plan.json').read_text())
        for name in ('SPEC.md', 'slug.py'):
            (project / name).write_text('x\n')
        (project / 'tests').mkdir()
        (project / 'tests/test_slug.py').write_text('\n')
        code, _, err = self.quickstart('--base-url', BASE, '--yes', '--project', str(project),
                                       '--plan', str(project / 'pi-plan.json'))
        self.assertEqual(code, 0, err)
        self.assertEqual(dict(self.host.calls)['run']['project'], str(project))


class StopTests(QuickstartCase):
    """One test per step: the first failing step ends the command with its exit code, and nothing after it runs."""

    def assertStopped(self, code, out, err, step, exit_code, reason):
        self.assertEqual(code, exit_code, err)
        self.assertIn(f'{STEP_NAMES.index(step) + 1}/7 {step}: ', out)
        self.assertIn(f'[{reason}] phase={step}', err)
        self.assertIn('Remedy: ', err)
        self.assertFalse(self.defaults_file().exists())

    def test_host(self):
        self.host.host_error = LabError('Docker Engine 20.10.0 is older than 25.0', 'docker-too-old', 'Upgrade Docker.')
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'host', 2, 'docker-too-old')
        self.assertEqual(self.host.names(), ['host'])

    def test_a_failure_of_several_lines_is_printed_as_one(self):
        self.host.host_error = LabError('Déjà\xa0vu\n東京\u3000大阪\x1b[2J', 'docker-too-old', 'Upgrade\nDocker.')
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'host', 2, 'docker-too-old')
        self.assertIn('Déjà\xa0vu 東京\u3000大阪\\x1b[2J\nRemedy: Upgrade Docker.\n', err)

    def test_names_of_models_are_written_out(self):
        self.host.models = ['model\x1b[2J']
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertEqual(code, 0, err)
        self.assertIn('model model\\x1b[2J, confirmed', out)
        self.host.models = ['model a', 'model\xa0a']
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertIn('model a, model\\xa0a', err)
        self.assertNotIn('\x1b', out + err)
        code, out, err = self.quickstart('--base-url', BASE, '--yes', '--model', 'model\u3000a')
        self.assertIn('does not list the model model\\u3000a; it lists model a, model\\xa0a', err)

    def test_environment_without_a_saved_one_or_a_base_url(self):
        code, out, err = self.quickstart('--yes')
        self.assertStopped(code, out, err, 'environment', 10, 'environment-no-environment')
        self.assertEqual(self.host.names(), ['host'])

    def test_environment_with_several_models_and_no_model_lists_them(self):
        self.host.models = ['model-a', 'model-b']
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'environment', 2, 'invalid-arguments')
        self.assertIn('model-a, model-b', err)
        self.assertIn('--model', err)
        self.assertEqual(self.host.names(), ['host', 'discover'])

    def test_key(self):
        del os.environ['PI_API_KEY']
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'key', 3, 'missing-secret')
        self.assertIn('secrets set PI_API_KEY', err)
        self.assertIn('2/7 environment: ', out)
        self.assertEqual(self.host.names(), ['host', 'discover'])  # nothing saved without the key

    def test_image(self):
        # ensure-image refuses an image that breaks the image contract under every policy: quickstart stops with that
        # reason and remedy (SecondInvocationTests runs the real ensure-image into the same refusal).
        self.host.image_error = LabError('The image lets its user write /usr/local', 'image-contract-violated',
                                         lab.remedy('image-contract-violated'))
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'image', 2, 'image-contract-violated')
        self.assertIn('Remedy: ' + lab.remedy('image-contract-violated'), err)
        self.assertEqual(self.host.names(), ['host', 'discover', 'save', 'image'])

    def test_preflight(self):
        self.host.preflight_code = 2
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'preflight', 2, 'endpoint-unreachable')
        self.assertIn('Start the model server.', err)
        self.assertEqual(self.host.names()[-1], 'preflight')

    def test_smoke(self):
        self.host.results['smoke'] = (1, run_result('FAIL', 1, 'agent', 'agent_incomplete', checks='fail'))
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'smoke', 1, 'agent_incomplete')
        self.assertEqual(self.host.names()[-1], 'smoke')

    def test_run_says_which_stage_ended_it_and_that_the_checks_passed(self):
        self.host.results['run'] = (1, run_result('FAIL', 1, 'reviewer', 'turn_limit', run_dir='/runs/demo'))
        code, out, err = self.quickstart('--base-url', BASE, '--yes')
        self.assertStopped(code, out, err, 'run', 1, 'turn_limit')
        closing = [line for line in out.splitlines() if line.startswith('7/7 run: ')] + err.splitlines()[:1]
        self.assertIn('stage reviewer ended the run', ' '.join(closing))
        self.assertIn('the checks passed', ' '.join(closing))
        self.assertIn('status --run /runs/demo', err)


class ConfirmationTests(QuickstartCase):
    def refuse_every_side_effect(self):
        stop = AssertionError('called before the confirmation')
        return [mock.patch.object(lab, 'require_host', side_effect=stop), mock.patch.object(lab, 'docker_info', side_effect=stop),
                mock.patch.object(lab, 'command', side_effect=stop), mock.patch.object(lab_env, 'http_json', side_effect=stop),
                mock.patch.object(lab_env, 'discover', side_effect=stop), mock.patch.object(lab_env, 'save', side_effect=stop),
                mock.patch.object(lab_env, 'confirm_session', side_effect=stop), mock.patch.object(lab, 'ensure_image', side_effect=stop),
                mock.patch.object(lab, 'preflight_only', side_effect=stop), mock.patch.object(lab, 'run_suite', side_effect=stop)]

    def test_without_a_terminal_and_without_yes_it_exits_11_before_docker_or_the_model_and_prints_the_confirm_command(self):
        code, out, err = self.quickstart('--base-url', BASE, '--model', 'unit-model', patches=self.refuse_every_side_effect())
        self.assertEqual(code, 11, err)
        command = next(line for line in err.splitlines() if line.startswith('Confirm command: '))
        self.assertIn(f'quickstart --base-url {BASE} --model unit-model --yes', command)
        self.assertIn('pi_lab.py', command)
        self.assertIn('2/7 environment: BLOCKED (environment-needs-confirmation)', out)
        self.assertNotIn('1/7', out)
        self.assertFalse(lab_env.endpoint_path().exists())

    def test_a_saved_environment_not_confirmed_for_this_session_prints_env_confirm(self):
        lab_env.save_environment({'base_url': BASE, 'host_base_url': HOST_ROUTE, 'model': 'unit-model',
                                  'api_key_env': 'PI_API_KEY', 'context_window': 32768, 'max_tokens': 4096})
        os.environ['PI_LAB_SESSION'] = 'pl-unit'
        code, out, err = self.quickstart(patches=self.refuse_every_side_effect())
        self.assertEqual(code, 11, err)
        self.assertIn('Confirm command: python3 ', err)
        self.assertIn('env confirm --session pl-unit', err)

    def test_on_a_terminal_a_no_is_not_a_confirmation(self):
        with mock.patch.object(secret_store, 'has_terminal', return_value=True), \
                mock.patch.object(sys, 'stdin', io.StringIO('n\n')):
            code, out, err = self.quickstart('--base-url', BASE)
        self.assertEqual(code, 11, err)
        self.assertIn('Use the model server', err)
        self.assertEqual(self.host.names(), ['host', 'discover'])

    def test_on_a_terminal_a_yes_confirms_once(self):
        with mock.patch.object(secret_store, 'has_terminal', return_value=True), \
                mock.patch.object(sys, 'stdin', io.StringIO('y\n')):
            code, out, err = self.quickstart('--base-url', BASE)
        self.assertEqual(code, 0, err)
        self.assertEqual(err.count('Use the model server'), 1)


class FakeServer:
    """lab_env.http_json for a server that lists one model with its context and answers a chat request."""

    def __init__(self):
        self.chats = 0

    def __call__(self, url, key='', timeout=10.0, body=None):
        if url.endswith('/models'):
            return {'data': [{'id': 'unit-model', 'max_model_len': 32768}]}
        if url.endswith('/chat/completions'):
            self.chats += 1
            return {'choices': [{'message': {'content': 'OK'}}]}
        raise OSError('not served')


class SecondInvocationTests(QuickstartCase):
    """The real saved environment and the real ensure-image; only HTTP, the Docker host, the probe and the build are fakes."""

    def setUp(self):
        super().setUp()
        self.images = {}  # image name -> (release, platform), what the fake daemon holds
        self.builds = []
        self.writes = {}  # places that the image lets its user write, beyond the /tmp of a conforming image

    def probe(self, args, image):
        if self.images.get(image, (None, None))[1] != args.platform:
            raise LabError(f'Image not present locally: {image}', 'image-missing')
        release = self.images[image][0]
        entry = release_contracts.entry(release)
        validators = {field: [entry[field]['version']] if entry[field] else [] for field in release_contracts.VALIDATOR_PACKAGES}
        capabilities = contract_fixture.capabilities(pi=release, validators=validators)
        capabilities['image_contract'] = contract_fixture.observation(writes=self.writes)
        return {'id': 'sha256:' + release, 'reference': image, 'platform': args.platform, 'repo_digests': [],
                'capabilities': capabilities}

    def build(self, args, dockerfile, context, command):
        self.builds.append(args.image)
        self.images[args.image] = (args.pi_version, args.platform)
        return {'argv': ['fixture']}

    def patches(self, save=None, build=None):
        patched = [patch for patch in self.host.patches() if patch.attribute not in ('discover', 'save', 'ensure_image')]
        return patched + [mock.patch.object(lab_env, 'http_json', side_effect=FakeServer()),
                          mock.patch.object(lab, 'probe_image', side_effect=self.probe),
                          mock.patch.object(lab, 'limited_build', side_effect=build or self.build),
                          *([mock.patch.object(lab_env, 'save_environment', side_effect=save)] if save else [])]

    def first(self):
        code, out, err = self.quickstart('--base-url', BASE, '--yes', patches=self.patches())
        self.assertEqual(code, 0, err)
        self.assertEqual(self.builds, ['pi-agent-tests:core-' + NEWEST])
        export = next(line for line in out.splitlines() if line.startswith('export PI_LAB_SESSION='))
        os.environ['PI_LAB_SESSION'] = export.split('=', 1)[1]
        return out

    def test_a_second_invocation_after_a_success_neither_saves_an_environment_nor_builds_an_image(self):
        self.assertIn('context 32768, reply cap 10240 tokens', self.first())
        saved = mock.Mock(side_effect=AssertionError('the environment was saved again'))
        built = mock.Mock(side_effect=AssertionError('the image was built again'))
        for argv in ((), ('--base-url', BASE)):
            with self.subTest(argv=argv):
                code, out, err = self.quickstart(*argv, patches=self.patches(save=saved, build=built))
                self.assertEqual(code, 0, err)
                self.assertIn('2/7 environment: reused the saved environment', out)
                self.assertIn('4/7 image: reused pi-agent-tests:core-' + NEWEST, out)
        saved.assert_not_called()
        built.assert_not_called()

    def test_quickstart_reuses_an_explicit_cap_without_rewriting_the_environment(self):
        self.first()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = lab.main(['env', 'save', '--base-url', BASE, '--model', 'unit-model', '--context-window', '32768',
                             '--max-tokens', '4096', '--no-verify'])
        self.assertEqual(code, 0)
        endpoint = lab_env.endpoint_path()
        before = endpoint.read_bytes()
        code, out, err = self.quickstart('--base-url', BASE, patches=self.patches())
        self.assertEqual(code, 0, err)
        self.assertIn('context 32768, reply cap 4096 tokens', out)
        self.assertEqual(endpoint.read_bytes(), before)

    def test_a_saved_environment_that_this_session_has_not_confirmed_is_confirmed_not_saved(self):
        self.first()
        os.environ['PI_LAB_SESSION'] = 'pl-another-session'
        saved = mock.Mock(side_effect=AssertionError('the environment was saved again'))
        code, out, err = self.quickstart('--yes', patches=self.patches(save=saved))
        self.assertEqual(code, 0, err)
        self.assertIn('now confirmed for this session', out)
        saved.assert_not_called()

    def test_an_image_admitted_for_another_release_is_built(self):
        older = release_contracts.RELEASES[0]
        self.assertNotEqual(older, NEWEST)
        self.images['pi-agent-tests:core-' + NEWEST] = (older, 'linux/arm64')
        code, out, err = self.quickstart('--base-url', BASE, '--yes', patches=self.patches())
        self.assertEqual(code, 0, err)
        self.assertEqual(self.builds, ['pi-agent-tests:core-' + NEWEST])
        self.assertIn('4/7 image: built ', out)


    def test_an_image_that_breaks_the_image_contract_stops_the_image_step_and_is_not_built_over(self):
        self.images['pi-agent-tests:core-' + NEWEST] = (NEWEST, 'linux/arm64')
        self.writes = {'/usr/local': {'written': True, 'error': None}}
        code, out, err = self.quickstart('--base-url', BASE, '--yes', patches=self.patches())
        self.assertEqual(code, 2, err)
        self.assertIn('4/7 image: BLOCKED (image-contract-violated)', out)
        self.assertIn('[image-contract-violated] phase=image', err)
        self.assertIn('Remedy: ' + lab.remedy('image-contract-violated'), err)
        self.assertEqual(self.builds, [])
        self.assertEqual({name for name, _ in self.host.calls}, {'host'})  # step 1 and ensure-image; no preflight, smoke or run


class JsonTests(QuickstartCase):
    def document(self, *argv):
        code, out, err = self.quickstart(*argv, '--format', 'json')
        document = json.loads(out)  # exactly one document: anything else on stdout fails here
        return code, document, err

    def test_one_document_with_the_seven_steps_and_their_results(self):
        code, document, err = self.document('--base-url', BASE, '--yes')
        self.assertEqual(code, 0, err)
        self.assertEqual((document['document_type'], document['status'], document['exit_code']), ('quickstart_report', 'PASS', 0))
        self.assertEqual([step['name'] for step in document['steps']], STEP_NAMES)
        self.assertEqual([step['step'] for step in document['steps']], list(range(1, 8)))
        for step in document['steps']:
            self.assertEqual(step['status'], 'done', step)
            self.assertTrue(step['result'])
        detail = document['steps'][1]['detail']
        self.assertEqual((detail['context_window'], detail['max_tokens']), (32768, 10240))
        self.assertEqual(detail['defaults']['max_tokens']['value'], 10240)
        self.assertEqual(document['export'], f'export PI_LAB_SESSION={document["session"]}')
        self.assertEqual(err, '')

    def test_a_failure_keeps_the_document_and_puts_one_object_on_stderr(self):
        del os.environ['PI_API_KEY']
        code, document, err = self.document('--base-url', BASE, '--yes')
        self.assertEqual(code, 3)
        self.assertEqual([step['status'] for step in document['steps']],
                         ['done', 'waiting', 'failed', 'not-run', 'not-run', 'not-run', 'not-run'])
        self.assertEqual((document['status'], document['reason'], document['exit_code']), ('BLOCKED', 'missing-secret', 3))
        failure = json.loads(err)
        self.assertEqual((failure['reason'], failure['phase'], failure['exit_code']), ('missing-secret', 'key', 3))


class HelpTests(unittest.TestCase):
    def test_the_help_says_the_session_the_results_and_what_is_saved(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            lab.parser().parse_args(['quickstart', '--help'])
        text = ' '.join(out.getvalue().split())
        self.assertIn('Uses the session in PI_LAB_SESSION, or a new one that it prints.', text)
        self.assertIn('Results go to the results_dir that `defaults show` prints.', text)
        self.assertIn('After a passing run it saves image, resources and host_gateway to the user defaults file', text)


class UserDefaultsTests(QuickstartCase):
    def test_other_keys_and_the_mode_are_kept(self):
        path = self.defaults_file()
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'schema': 1, 'network': 'none', 'exclude': ['*.log'], 'image': 'old:tag'}))
        path.chmod(0o640)
        quickstart.merge_user_defaults({'image': 'new:tag', 'resources': LOW_IMPACT, 'host_gateway': True})
        self.assertEqual(json.loads(path.read_text()), {'schema': 1, 'network': 'none', 'exclude': ['*.log'],
                                                        'image': 'new:tag', 'resources': LOW_IMPACT, 'host_gateway': True})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertEqual([entry.name for entry in path.parent.iterdir()], [path.name])

    def test_a_damaged_file_is_refused_with_its_path_and_left_as_it_is(self):
        path = self.defaults_file()
        path.parent.mkdir(parents=True)
        for damaged in ('{"schema": 1, "image": ', '{"schema": 1, "colour": "red"}', '[1, 2]'):
            path.write_text(damaged)
            with self.subTest(damaged=damaged), self.assertRaises(LabError) as caught:
                quickstart.merge_user_defaults({'image': 'new:tag'})
            self.assertEqual(caught.exception.reason, 'invalid-defaults')
            self.assertIn(str(path), str(caught.exception))
            self.assertEqual(path.read_text(), damaged)

    def test_a_link_in_its_place_is_refused(self):
        path = self.defaults_file()
        path.parent.mkdir(parents=True)
        real = self.directory / 'real.json'
        real.write_text('{"schema": 1}')
        path.symlink_to(real)
        with self.assertRaises(LabError):
            quickstart.merge_user_defaults({'image': 'new:tag'})
        self.assertTrue(path.is_symlink())
        self.assertEqual(real.read_text(), '{"schema": 1}')


class DemoPlanTests(unittest.TestCase):
    def test_the_reviewer_of_the_first_run_has_at_least_the_turns_of_the_implementer(self):
        # It reads everything the implementer changed; with fewer turns a passing change ended the run as FAIL.
        plan = json.loads((ROOT / 'assets/python-feature.plan.json').read_text())
        turns = {agent['name']: agent['max_turns'] for agent in plan['agents']}
        self.assertGreaterEqual(turns['reviewer'], turns['implementer'])


if __name__ == '__main__':
    unittest.main()
