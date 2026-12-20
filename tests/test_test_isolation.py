"""The helper that starts pi_lab.py for tests (tests/fake_docker.py) writes nothing into the caller's XDG directories.

A caller who has XDG_CONFIG_HOME set (the saved environment and the secret store are looked for there before the
home directory) must not find a dummy environment of a test in it, and a test must not find the caller's real one.
Each test points the three XDG variables of the caller at a directory of its own, runs `env save`, `run` and `doctor`
through the helper, and looks at that directory. The control passes one of them on purpose and sees it written.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import fake_docker  # noqa: E402

PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
SAVE = ['--base-url', ENDPOINT['base_url'], '--model', 'fixture-model', '--context-window', '8192', '--max-tokens', '1024',
        '--api-key-env', 'FIXTURE_ENDPOINT_API_KEY', '--no-verify']
XDG = ('XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME')


def names(root: Path) -> list:
    return sorted(str(path.relative_to(root)) for path in root.rglob('*'))


class HelperIsolationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-test-isolation-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.callers = {name: self.root / 'caller' / name.lower() for name in XDG}
        for path in self.callers.values():
            path.mkdir(parents=True)
        self.home = self.root / 'home'
        self.home.mkdir()
        (self.root / 'project').mkdir()
        (self.root / 'project/SPEC.md').write_text('specification')
        (self.root / 'plan.json').write_text(json.dumps(PLAN))
        (self.root / 'endpoint.json').write_text(json.dumps(ENDPOINT))
        _, _, self.environment = fake_docker.install(self.root)
        self.environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
        patcher = mock.patch.dict(os.environ, {name: str(path) for name, path in self.callers.items()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def command(self, *argv, **variables):
        return fake_docker.run_command_line(list(argv), home=self.home, environment={**self.environment, **variables}, timeout=150)

    def commands(self, **variables):
        saved = self.command('env', 'save', *SAVE, '--session', 'isolation', **variables)
        ran = self.command('run', '--project', self.root / 'project', '--plan', self.root / 'plan.json',
                           '--endpoint', self.root / 'endpoint.json', '--results-dir', self.root / 'results', **variables)
        doctor = self.command('doctor', '--skip-network', '--format', 'json', '--lock-file', self.root / 'lease', **variables)
        return saved, ran, doctor

    def test_env_save_run_and_doctor_write_nothing_into_the_callers_xdg_directories(self):
        saved, ran, doctor = self.commands()
        self.assertEqual((saved.returncode, ran.returncode), (0, 0), saved.stderr[-200:] + ran.stdout[-200:])
        self.assertIn('checks', json.loads(doctor.stdout))
        for name, path in self.callers.items():
            with self.subTest(variable=name):
                self.assertEqual(names(path), [], 'the helper let a command write into the directory of the caller')
        self.assertTrue((self.home / '.config/pi-agent-test-env/environment/environment.json').is_file(),
                        'it went into the private home instead')

    def test_a_test_that_passes_a_directory_on_purpose_sees_it_used(self):
        # The control: the variable reaches the command when the test names it, so the empty directories above mean something.
        chosen = self.root / 'chosen'
        saved, ran, doctor = self.commands(XDG_CONFIG_HOME=str(chosen))
        self.assertEqual(saved.returncode, 0, saved.stderr[-200:])
        self.assertTrue((chosen / 'pi-agent-test-env/environment/environment.json').is_file())
        self.assertEqual(names(self.callers['XDG_CONFIG_HOME']), [])


if __name__ == '__main__':
    unittest.main()
