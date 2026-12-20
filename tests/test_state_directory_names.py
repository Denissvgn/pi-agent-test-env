"""The advice about the two per-user state directories is true when it is followed, and the rename it forbids is shown to block runs.

Each test runs the real command line with the fake docker first on PATH (tests/fake_docker.py) and a
temporary HOME. Nothing of this machine is read or changed. The registry and the run records hold absolute
paths, so a directory renamed after a run blocks the next run; the control of each test is the same
sequence without the rename.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / 'skill' / 'scripts'))
import fake_docker  # noqa: E402
import reasons  # noqa: E402

PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
SAVE_FLAGS = ['--base-url', ENDPOINT['base_url'], '--model', 'fixture-model', '--context-window', '8192',
              '--max-tokens', '1024', '--api-key-env', 'FIXTURE_ENDPOINT_API_KEY', '--no-verify']


class StateDirectoryNameTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-state-names-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        (self.home / '.local/state').mkdir(parents=True)
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        _, _, self.environment = fake_docker.install(self.root)
        self.environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
        (self.root / 'plan.json').write_text(json.dumps(PLAN))
        (self.root / 'endpoint.json').write_text(json.dumps(ENDPOINT))
        self.earlier = self.home / '.local/state/pi-agentic-development'
        self.current = self.home / '.local/state/pi-agent-test-env'

    def command(self, *argv, **variables):
        environment = {**self.environment, **variables}
        return fake_docker.run_command_line(list(argv), home=self.home, environment=environment, timeout=150)

    def run_plan(self, *extra, **variables):
        """A real `run` with the shared default lease, so the lease and the registry follow the state directory."""
        if '--results-dir' not in extra:
            # Without it, a run creates the current-name runs directory, which changes what the next run sees.
            extra = ('--results-dir', self.root / 'results', *extra)
        return self.command('run', '--project', self.project, '--plan', self.root / 'plan.json',
                            '--endpoint', self.root / 'endpoint.json', *extra, **variables)

    def registries(self):
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob('operation.lock.registry'))

    def test_renaming_the_earlier_directory_after_a_run_blocks_the_next_run(self):
        # The reproduction of the defect: the advice used to say to rename the earlier directory.
        self.earlier.mkdir(parents=True)
        self.assertEqual(self.run_plan().returncode, 0)
        self.earlier.rename(self.current)
        blocked = self.run_plan()
        self.assertEqual(blocked.returncode, 2, blocked.stdout[-300:])
        self.assertEqual(json.loads(blocked.stdout)['infrastructure']['reason'], 'host-registry-unsafe')

    def test_without_the_rename_the_next_run_passes(self):
        # Control: the same two runs with no rename.
        self.earlier.mkdir(parents=True)
        self.assertEqual(self.run_plan().returncode, 0)
        self.assertEqual(self.run_plan().returncode, 0)

    def test_only_the_earlier_name_works_as_it_is(self):
        # "Nothing needs doing": runs pass, and the current name is not created by an explicit results directory.
        self.earlier.mkdir(parents=True)
        results = self.root / 'results'
        self.assertEqual(self.run_plan('--results-dir', results).returncode, 0)
        self.assertFalse(self.current.exists())

    def test_creating_the_current_name_by_hand_starts_an_empty_registry(self):
        # Why the text says not to create it: the next run registers in a new, empty directory of the current name.
        self.earlier.mkdir(parents=True)
        self.assertEqual(self.run_plan().returncode, 0)
        self.assertEqual(self.registries(), ['.local/state/pi-agentic-development/operation.lock.registry'])
        self.current.mkdir()
        self.assertEqual(self.run_plan().returncode, 0)
        self.assertIn('.local/state/pi-agent-test-env/operation.lock.registry', self.registries())

    def test_older_runs_are_reached_with_results_dir_when_both_names_exist(self):
        self.earlier.mkdir(parents=True)
        older = self.earlier / 'runs'
        self.assertEqual(self.run_plan('--results-dir', older).returncode, 0)
        run_dirs = [p for p in older.iterdir() if p.is_dir() and p.name != 'latest']
        self.assertEqual(len(run_dirs), 1)
        self.current.mkdir()
        status = self.command('status', '--run', run_dirs[0], '--results-dir', older)
        self.assertEqual(status.returncode, 0, status.stdout[-300:] + status.stderr[-300:])

    def test_pi_lab_state_dir_moves_sessions_and_neither_runs_nor_the_lease(self):
        # Both names exist; PI_LAB_STATE_DIR names the earlier directory.
        self.earlier.mkdir(parents=True)
        self.current.mkdir()
        session = 'pl-state-names-1'
        saved = self.command('env', 'save', *SAVE_FLAGS, '--session', session, PI_LAB_STATE_DIR=str(self.earlier))
        self.assertEqual(saved.returncode, 0, saved.stderr[-300:])
        self.assertTrue((self.earlier / 'sessions' / f'{session}.json').is_file())
        self.assertFalse((self.current / 'sessions' / f'{session}.json').exists())
        doctor = self.command('doctor', '--skip-network', '--format', 'json', PI_LAB_STATE_DIR=str(self.earlier))
        rows = {row['check']: row for row in json.loads(doctor.stdout)['checks']}
        self.assertIn(str(self.current / 'operation.lock'), rows['host-lock']['detail'])
        self.assertNotIn(str(self.earlier / 'operation.lock'), rows['host-lock']['detail'])

    def test_without_the_variable_the_session_is_in_the_current_directory(self):
        # Control for the session sentence: the same save with no PI_LAB_STATE_DIR.
        self.earlier.mkdir(parents=True)
        self.current.mkdir()
        session = 'pl-state-names-2'
        saved = self.command('env', 'save', *SAVE_FLAGS, '--session', session)
        self.assertEqual(saved.returncode, 0, saved.stderr[-300:])
        self.assertTrue((self.current / 'sessions' / f'{session}.json').is_file())
        self.assertFalse((self.earlier / 'sessions' / f'{session}.json').exists())

    def test_a_run_without_results_dir_creates_the_current_runs_directory(self):
        # The default results directory is the current name, so after one such run both names exist.
        self.earlier.mkdir(parents=True)
        result = self.command('run', '--project', self.project, '--plan', self.root / 'plan.json',
                              '--endpoint', self.root / 'endpoint.json')
        self.assertEqual(result.returncode, 0, result.stdout[-300:])
        self.assertTrue((self.current / 'runs').is_dir())

    def test_the_remedy_never_tells_anyone_to_move_or_rename_a_directory(self):
        remedy = reasons.remedy('state-directory-earlier-name')
        self.assertIn('Do not rename, move or delete either directory', remedy)
        self.assertNotRegex(remedy, r'(?i)\bmv\b|move the earlier|rename the earlier|to the current name')


if __name__ == '__main__':
    unittest.main()
