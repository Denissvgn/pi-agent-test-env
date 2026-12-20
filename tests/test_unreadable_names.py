"""A name that cannot be examined is there: the tool does not pass it over for the other name, and doctor still reports.

The choice between `pi-agent-test-env` and the earlier `pi-agentic-development` (state, runs directory, lease,
configuration, secrets) takes a name as absent only when it is certainly missing. Python before 3.14 raised
PermissionError from Path.exists() for a folder below an unreadable one, and 3.14 answers False; both made the tool take
the other name. Each scenario runs the real command line (status, runs list, run, env status, env save, doctor) with the
fake docker and a temporary HOME, chmod 0 on one directory, and looks at what the commands did to the other one.
"""
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / 'skill' / 'scripts'))
import fake_docker  # noqa: E402
import lab_env  # noqa: E402
import secret_store  # noqa: E402

ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
SAVE = ['--base-url', ENDPOINT['base_url'], '--model', 'fixture-model', '--context-window', '8192', '--max-tokens', '1024',
        '--api-key-env', 'FIXTURE_ENDPOINT_API_KEY', '--no-verify']
SENTINELS = ('OLDRUN', 'EARLIER-MODEL')


def snapshot(root: Path):
    if not root.exists():
        return None
    found = {}
    for path in sorted(root.rglob('*')):
        info = path.lstat()
        found[str(path.relative_to(root))] = (stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns)
    return found


class CertainlyMissingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-missing-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_only_a_name_that_is_certainly_missing_is_missing(self):
        (self.root / 'file').write_text('x')
        (self.root / 'here').mkdir()
        (self.root / 'loop').symlink_to(self.root / 'loop')
        self.assertTrue(lab_env.certainly_missing(self.root / 'absent'))
        self.assertTrue(lab_env.certainly_missing(self.root / 'file' / 'below-a-file'))
        self.assertTrue(lab_env.certainly_missing(self.root / 'dangling-target'))
        self.assertFalse(lab_env.certainly_missing(self.root / 'here'))
        self.assertFalse(lab_env.certainly_missing(self.root / 'loop'), 'a link loop cannot be examined: it is there')

    @unittest.skipIf(os.geteuid() == 0, 'root reads any directory')
    def test_a_folder_below_an_unreadable_one_is_there(self):
        (self.root / 'locked/inner').mkdir(parents=True)
        os.chmod(self.root / 'locked', 0)
        self.addCleanup(os.chmod, self.root / 'locked', 0o755)
        self.assertFalse(lab_env.certainly_missing(self.root / 'locked/inner'))
        self.assertFalse(lab_env.certainly_missing(self.root / 'locked/never-made'), 'it cannot be told, so it is not "missing"')

    @unittest.skipIf(os.geteuid() == 0, 'root reads any directory')
    def test_every_place_that_chooses_keeps_the_current_name_when_it_cannot_be_examined(self):
        home = self.root / 'home'
        state, config = home / '.local/state', home / '.config'
        for path in (state / 'pi-agentic-development/runs', state / 'pi-agent-test-env/runs',
                     config / 'pi-agentic-development/environment', config / 'pi-agent-test-env/environment',
                     config / 'pi-agentic-development/secrets', config / 'pi-agent-test-env/secrets'):
            path.mkdir(parents=True)
        for locked in (state / 'pi-agent-test-env', config / 'pi-agent-test-env'):
            os.chmod(locked, 0)
            self.addCleanup(os.chmod, locked, 0o755)
        import pi_lab
        from unittest import mock
        with mock.patch.dict(os.environ, {'HOME': str(home)}):
            for name in ('XDG_CONFIG_HOME', 'PI_LAB_STATE_DIR', 'PI_LAB_CONFIG_DIR', 'PI_LAB_SECRETS_DIR'):
                os.environ.pop(name, None)
            self.assertEqual(lab_env.state_dir(), state / 'pi-agent-test-env')
            self.assertEqual(lab_env.config_dir(), config / 'pi-agent-test-env/environment')
            self.assertEqual(Path(pi_lab.default_runs_dir()), state / 'pi-agent-test-env/runs')
            self.assertEqual(Path(pi_lab.host_lock_file()), state / 'pi-agent-test-env/operation.lock')
            self.assertEqual(secret_store.default_store(), config / 'pi-agent-test-env/secrets')

    @unittest.skipIf(os.geteuid() == 0, 'root reads any directory')
    def test_a_secret_store_that_cannot_be_read_is_reported_not_taken_for_a_missing_key(self):
        store = self.root / 'store'
        store.mkdir(mode=0o700)
        (store / 'FIXTURE_KEY').write_text('invented-key-value')
        os.chmod(store / 'FIXTURE_KEY', 0o600)
        self.assertEqual(secret_store.read_secret('ABSENT_KEY', store), '', 'control: a key that is not there is empty')
        self.assertEqual(secret_store.status('ABSENT_KEY', store)['store_ok'], None)
        os.chmod(store, 0)
        self.addCleanup(os.chmod, store, 0o755)
        with self.assertRaisesRegex(secret_store.SecretError, 'cannot be read'):
            secret_store.read_secret('FIXTURE_KEY', store)
        report = secret_store.status('FIXTURE_KEY', store)  # no exception on any Python
        self.assertFalse(report['store_ok'])
        self.assertIn('cannot be read', report['store_error'])

    def test_the_earlier_name_is_chosen_only_when_the_current_one_is_certainly_missing(self):
        home = self.root / 'home'
        (home / '.local/state/pi-agentic-development/runs').mkdir(parents=True)
        (home / '.config/pi-agentic-development/secrets').mkdir(parents=True)
        import pi_lab
        from unittest import mock
        with mock.patch.dict(os.environ, {'HOME': str(home)}):
            for name in ('XDG_CONFIG_HOME', 'PI_LAB_STATE_DIR', 'PI_LAB_CONFIG_DIR', 'PI_LAB_SECRETS_DIR'):
                os.environ.pop(name, None)
            self.assertEqual(lab_env.state_dir(), home / '.local/state/pi-agentic-development')
            self.assertEqual(Path(pi_lab.default_runs_dir()), home / '.local/state/pi-agentic-development/runs')
            self.assertEqual(secret_store.default_store(), home / '.config/pi-agentic-development/secrets')


@unittest.skipIf(os.geteuid() == 0, 'root reads any directory')
class UnreadableDirectoryCommandTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-unreadable-names-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        (self.home / '.local/state').mkdir(parents=True)
        (self.root / 'project').mkdir()
        (self.root / 'project/SPEC.md').write_text('specification')
        (self.root / 'plan.json').write_text(json.dumps(PLAN))
        (self.root / 'endpoint.json').write_text(json.dumps(ENDPOINT))
        _, _, self.environment = fake_docker.install(self.root)
        self.environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
        self.earlier = self.home / '.local/state/pi-agentic-development'
        self.current = self.home / '.local/state/pi-agent-test-env'

    def earlier_state(self):
        (self.earlier / 'runs/OLDRUN').mkdir(parents=True)
        (self.earlier / 'sessions').mkdir()

    def config(self, name, model):
        directory = self.home / '.config' / name / 'environment'
        directory.mkdir(parents=True, mode=0o700)
        (directory / 'endpoint.json').write_text(json.dumps({**ENDPOINT, 'model': model}))
        (directory / 'environment.json').write_text('{}')

    def commands(self):
        return {'status': ['status'], 'runs list': ['runs', 'list'],
                'run': ['run', '--project', self.root / 'project', '--plan', self.root / 'plan.json', '--endpoint', self.root / 'endpoint.json'],
                'env status': ['env', 'status', '--session', 's1'], 'env save': ['env', 'save', *SAVE, '--session', 's2'],
                'doctor': ['doctor', '--skip-network', '--format', 'json']}

    def check(self, locked, other=None, variables=None, created=None):
        """Lock `locked`, run every command; the other directory is read by none, changed by none, and `created` is not made."""
        before = snapshot(other) if other is not None else None
        for path in locked:
            os.chmod(path, 0)
            self.addCleanup(os.chmod, path, 0o755)
        try:
            for name, argv in self.commands().items():
                with self.subTest(command=name):
                    done = fake_docker.run_command_line(argv, home=self.home, environment={**self.environment, **(variables or {})}, timeout=150)
                    text = done.stdout + done.stderr
                    self.assertNotIn('Traceback', text)
                    for sentinel in SENTINELS:
                        self.assertNotIn(sentinel, text, 'the command read the other name')
                    if name == 'doctor':
                        self.assertIn('checks', json.loads(done.stdout), done.stdout[-300:] + done.stderr[-300:])
        finally:
            for path in locked:
                os.chmod(path, 0o755)
        if other is not None:
            self.assertEqual(snapshot(other), before, 'a command wrote into the other name')
        for path in created or ():
            self.assertFalse(path.exists(), f'{path} was created')

    def test_the_current_state_directory_cannot_be_read_and_the_earlier_one_exists(self):
        self.earlier_state()
        (self.current / 'runs').mkdir(parents=True)
        self.check([self.current], other=self.earlier)

    def test_the_current_state_directory_cannot_be_read_and_there_is_no_earlier_one(self):
        (self.current / 'runs').mkdir(parents=True)
        self.check([self.current], created=[self.earlier])

    def test_the_earlier_state_directory_cannot_be_read_and_the_current_one_is_not_made(self):
        self.earlier_state()
        self.check([self.earlier], created=[self.current])

    def test_the_current_configuration_cannot_be_read_and_the_earlier_one_holds_another_environment(self):
        self.config('pi-agentic-development', 'EARLIER-MODEL')
        self.config('pi-agent-test-env', 'CURRENT')
        self.check([self.home / '.config/pi-agent-test-env/environment'], other=self.home / '.config/pi-agentic-development')

    def test_the_config_folder_cannot_be_read_while_the_directory_is_named(self):
        named = self.root / 'named'
        named.mkdir()
        self.config('pi-agent-test-env', 'CURRENT')
        self.check([self.home / '.config'], variables={'PI_LAB_CONFIG_DIR': str(named)})


if __name__ == '__main__':
    unittest.main()
