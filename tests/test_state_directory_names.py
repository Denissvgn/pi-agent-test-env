"""The advice about the two per-user directory names is true when it is followed, and what it forbids is shown to do harm.

Each test runs the real command line with the fake docker first on PATH (tests/fake_docker.py) and a
temporary HOME. Nothing of this machine is read or changed. Three situations of the state directory are
told apart, and each has a control that does what the advice says not to do (or nothing at all):

* only the earlier name, with a runs directory in it: runs stay there, nothing needs doing;
* only the earlier name, without one: the first run without --results-dir creates the current-name runs
  directory and the lease, the host registry and the sessions switch; creating the earlier runs directory
  (mode 0700, as the tool does) or always passing --results-dir keeps all three;
* both names: the current one is in use; an older run is read by the path of its directory, an older session
  with PI_LAB_STATE_DIR.

The registry and the run records hold absolute paths, so a directory renamed after a run blocks the next
run; the control of that test is the same sequence without the rename.
"""
import http.server
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / 'skill' / 'scripts'))
import fake_docker  # noqa: E402
import reasons  # noqa: E402
import numeric_server

PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
SAVE_FLAGS = ['--base-url', ENDPOINT['base_url'], '--model', 'fixture-model', '--context-window', '8192',
              '--max-tokens', '1024', '--api-key-env', 'FIXTURE_ENDPOINT_API_KEY', '--no-verify']
SESSION = 'pl-state-names'


class Workspace:
    """A temporary HOME, a project, a plan and a fake docker; every command runs with these only."""

    def __init__(self, root: Path):
        self.root = root
        self.home = root / 'home'
        (self.home / '.local/state').mkdir(parents=True)
        self.project = root / 'project'
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        _, self.docker_state, self.environment = fake_docker.install(root)
        self.environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
        (root / 'plan.json').write_text(json.dumps(PLAN))
        (root / 'endpoint.json').write_text(json.dumps(ENDPOINT))
        self.earlier = self.home / '.local/state/pi-agentic-development'
        self.current = self.home / '.local/state/pi-agent-test-env'
        self.earlier_config = self.home / '.config/pi-agentic-development/environment'
        self.current_config = self.home / '.config/pi-agent-test-env/environment'

    def command(self, *argv, **variables):
        return fake_docker.run_command_line(list(argv), home=self.home, environment={**self.environment, **variables}, timeout=150)

    def run_plan(self, *extra, **variables):
        """A real `run` with the shared default lease and, unless --results-dir is given, the default results directory."""
        return self.command('run', '--project', self.project, '--plan', self.root / 'plan.json',
                            '--endpoint', self.root / 'endpoint.json', *extra, **variables)

    def save_environment(self, base_url=None, **variables):
        flags = list(SAVE_FLAGS)
        if base_url:  # a loopback address is not reachable from a container: the container uses the host name, this host the loopback
            flags[flags.index(ENDPOINT['base_url'])] = base_url.replace('127.0.0.1', 'host.docker.internal')
            flags += ['--host-base-url', base_url, '--host-gateway']
        done = self.command('env', 'save', *flags, '--session', SESSION, **variables)
        assert done.returncode == 0, done.stderr[-300:]

    def environment_status(self, **variables) -> int:
        return self.command('env', 'status', '--session', SESSION, **variables).returncode

    def doctor_row(self, **variables) -> dict:
        done = self.command('doctor', '--skip-network', '--format', 'json', '--lock-file', self.root / 'lease', **variables)
        return {row['check']: row for row in json.loads(done.stdout)['checks']}['state-directory']

    def where(self) -> dict:
        """For each name: whether it has the lease, how many registry records, the session record, and the run directories."""
        found = {}
        for label, base in (('earlier', self.earlier), ('current', self.current)):
            registry = base / 'operation.lock.registry'
            runs = base / 'runs'
            found[label] = {
                'lease': (base / 'operation.lock').exists(),
                'records': len(list(registry.glob('*.json'))) if registry.exists() else 0,
                'session': (base / 'sessions' / f'{SESSION}.json').exists(),
                'runs': len([p for p in runs.iterdir() if p.name != 'latest']) if runs.exists() else None}
        return found

    def modes(self, base: Path) -> dict:
        names = ('runs', 'operation.lock', 'operation.lock.registry', 'sessions')
        return {name: stat.S_IMODE((base / name).stat().st_mode) for name in names if (base / name).exists()}


class ModelsHandler(http.server.BaseHTTPRequestHandler):
    """A model server on the loopback address that lists one model: all that `preflight` asks of it."""

    def do_GET(self):
        body = json.dumps({'object': 'list', 'data': [{'id': 'fixture-model'}]}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *arguments):
        pass


class StateDirectoryNameTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-state-names-')
        self.addCleanup(temporary.cleanup)
        self.w = Workspace(Path(temporary.name).resolve())

    def models_server(self) -> str:
        server = numeric_server.NumericHTTPServer(('127.0.0.1', 0), ModelsHandler)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_address[1]}/v1'

    def earlier_only_with_a_saved_session(self, base_url=None):
        self.w.earlier.mkdir(parents=True, mode=0o700)
        self.w.save_environment(base_url)
        self.baseline = self.w.environment_status()  # what `env status` says about the saved session while it is in sight
        self.assertIn(self.baseline, (0, 12))
        self.assertTrue((self.w.earlier / 'sessions' / f'{SESSION}.json').is_file())

    # -- the rename the advice used to give

    def test_renaming_the_earlier_directory_after_a_run_blocks_the_next_run(self):
        # The reproduction of the defect: the advice used to say to rename the earlier directory.
        self.w.earlier.mkdir(parents=True)
        results = ('--results-dir', self.w.root / 'results')
        self.assertEqual(self.w.run_plan(*results).returncode, 0)
        self.w.earlier.rename(self.w.current)
        blocked = self.w.run_plan(*results)
        self.assertEqual(blocked.returncode, 2, blocked.stdout[-300:])
        self.assertEqual(json.loads(blocked.stdout)['infrastructure']['reason'], 'host-registry-unsafe')

    def test_without_the_rename_the_next_run_passes(self):
        # Control: the same two runs with no rename.
        self.w.earlier.mkdir(parents=True)
        results = ('--results-dir', self.w.root / 'results')
        self.assertEqual(self.w.run_plan(*results).returncode, 0)
        self.assertEqual(self.w.run_plan(*results).returncode, 0)

    def test_the_remedy_never_tells_anyone_to_move_or_rename_a_directory(self):
        remedy = reasons.remedy('state-directory-earlier-name')
        self.assertIn('Never rename, move or delete either directory', remedy)
        self.assertNotRegex(remedy, r'(?i)\bmv\b|move the earlier|rename the earlier|to the current name')

    # -- only the earlier name

    def test_with_a_runs_directory_the_earlier_name_stays_in_effect_through_runs(self):
        # "Nothing needs doing": default runs, no --results-dir, twice; lease, registry, sessions and runs stay.
        self.earlier_only_with_a_saved_session()
        (self.w.earlier / 'runs').mkdir(mode=0o700)
        for _ in range(2):
            done = self.w.run_plan()
            self.assertEqual(done.returncode, 0, done.stdout[-300:])
        where = self.w.where()
        self.assertEqual(where['earlier'], {'lease': True, 'records': where['earlier']['records'], 'session': True, 'runs': 2})
        self.assertGreater(where['earlier']['records'], 0)
        self.assertEqual(where['current'], {'lease': False, 'records': 0, 'session': False, 'runs': None})
        self.assertFalse(self.w.current.exists())
        self.assertEqual(self.w.environment_status(), self.baseline)

    def test_without_a_runs_directory_the_first_default_run_switches_lease_registry_and_sessions(self):
        # The control of the advice below, and the reason for the warning: the same runs, no runs directory.
        self.earlier_only_with_a_saved_session()
        first = self.w.run_plan()
        self.assertEqual(first.returncode, 0, first.stdout[-300:])
        self.assertTrue((self.w.current / 'runs').is_dir(), 'the first default run creates the current-name runs directory')
        self.assertEqual(self.w.where()['current']['lease'], False, 'the first run itself still used the earlier lease')
        second = self.w.run_plan()
        self.assertEqual(second.returncode, 0, second.stdout[-300:])
        where = self.w.where()
        self.assertTrue(where['current']['lease'])
        self.assertGreater(where['current']['records'], 0)
        self.assertEqual(where['current']['runs'], 2)
        self.assertTrue(where['earlier']['session'])
        self.assertFalse(where['current']['session'])
        self.assertNotEqual(self.w.environment_status(), self.baseline, 'the confirmed session is out of sight after the switch')

    def test_creating_the_earlier_runs_directory_keeps_lease_registry_and_sessions_with_the_tools_modes(self):
        # The advice for the earlier name without runs: `mkdir -m 700 <earlier>/runs`. First the modes the tool gives.
        control = Workspace(self.w.root / 'control')
        control.earlier.mkdir(parents=True, mode=0o700)
        control.save_environment()
        for _ in range(2):
            self.assertEqual(control.run_plan().returncode, 0)  # the switch: these directories are the tool's own
        tool_modes = {**control.modes(control.earlier), **control.modes(control.current)}
        self.assertEqual(sorted(tool_modes), ['operation.lock', 'operation.lock.registry', 'runs', 'sessions'])
        self.assertEqual(tool_modes['runs'], 0o700)
        # Now the advice, as a shell command, from the warning of doctor itself.
        self.earlier_only_with_a_saved_session()
        row = self.w.doctor_row()
        advice = re.search(r'mkdir -m \d+ ~/[\w./-]+/runs', row['remedy'])
        self.assertIsNotNone(advice, row['remedy'])
        self.assertNotIn('mkdir', row['detail'], 'the command is given once, in the remedy')
        done = subprocess.run(['sh', '-c', advice.group(0)], env={'HOME': str(self.w.home), 'PATH': '/bin:/usr/bin'},
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        for _ in range(2):
            self.assertEqual(self.w.run_plan().returncode, 0)
        where = self.w.where()
        self.assertEqual((where['earlier']['lease'], where['earlier']['session'], where['earlier']['runs']), (True, True, 2))
        self.assertGreater(where['earlier']['records'], 0)
        self.assertEqual(where['current'], {'lease': False, 'records': 0, 'session': False, 'runs': None})
        self.assertFalse(self.w.current.exists())
        self.assertEqual(self.w.environment_status(), self.baseline)
        self.assertEqual(self.w.modes(self.w.earlier), tool_modes, 'the same modes as the directories the tool creates')

    def test_passing_results_dir_to_every_run_keeps_lease_registry_and_sessions(self):
        # The other half of the advice, with the control above: an explicit results directory creates nothing in the current name.
        self.earlier_only_with_a_saved_session()
        for number in range(2):
            self.assertEqual(self.w.run_plan('--results-dir', self.w.root / 'results').returncode, 0)
        where = self.w.where()
        self.assertEqual((where['earlier']['lease'], where['earlier']['session']), (True, True))
        self.assertFalse(self.w.current.exists())
        self.assertEqual(self.w.environment_status(), self.baseline)

    def test_a_results_directory_from_a_variable_or_a_file_keeps_the_earlier_name_without_the_mkdir(self):
        # Why the advice for the results directory falls away when a variable or a file names it: nothing creates the
        # current-name runs directory, so nothing switches. The control is the same runs with the default directory.
        self.earlier_only_with_a_saved_session()
        named = self.w.root / 'named-results'
        for number in range(2):
            self.assertEqual(self.w.run_plan(PI_LAB_RESULTS_DIR=str(named)).returncode, 0)
        where = self.w.where()
        self.assertEqual((where['earlier']['lease'], where['earlier']['session']), (True, True))
        self.assertFalse(self.w.current.exists())
        self.assertEqual(self.w.environment_status(), self.baseline)
        user_file = self.w.home / '.config/pi-agent-test-env/environment/defaults.json'
        user_file.write_text(json.dumps({'schema': 1, 'results_dir': str(named)}))
        self.assertEqual(self.w.run_plan().returncode, 0)
        self.assertFalse(self.w.current.exists())
        user_file.unlink()
        self.assertEqual(self.w.run_plan().returncode, 0)  # control: the default results directory switches
        self.assertTrue((self.w.current / 'runs').is_dir())

    def test_a_results_directory_inside_the_current_name_directory_does_switch(self):
        # The control of the remedy "choose a results directory outside it": the same variable, naming a place below the
        # current-name directory, makes the first run create that directory and the session goes out of sight.
        self.earlier_only_with_a_saved_session()
        inside = self.w.current / 'chosen-results'
        self.assertEqual(self.w.run_plan(PI_LAB_RESULTS_DIR=str(inside)).returncode, 0)
        self.assertEqual(self.w.run_plan(PI_LAB_RESULTS_DIR=str(inside)).returncode, 0)
        self.assertTrue(self.w.where()['current']['lease'])
        self.assertNotEqual(self.w.environment_status(), self.baseline)

    def test_doctor_tells_the_two_earlier_name_situations_apart(self):
        self.w.earlier.mkdir(parents=True)
        without = self.w.doctor_row()
        self.assertEqual(without['status'], 'warn')
        self.assertIn('not created yet', without['detail'])
        self.assertIn('mkdir -m 700 ~/.local/state/pi-agentic-development/runs', without['remedy'])
        self.assertNotIn('Nothing needs doing', without['remedy'])
        self.assertNotIn('--results-dir', without['detail'] + without['remedy'], 'one safe way only')
        (self.w.earlier / 'runs').mkdir(mode=0o700)
        with_runs = self.w.doctor_row()
        self.assertIn('Nothing needs doing', with_runs['remedy'])
        self.assertNotIn('not created yet', with_runs['detail'])
        self.assertNotIn('mkdir', with_runs['detail'] + with_runs['remedy'])

    def test_after_the_mkdir_no_command_that_creates_a_run_directory_moves_anything(self):
        # run, smoke, preflight and browser-check all create the default results directory.
        self.earlier_only_with_a_saved_session(self.models_server())
        (self.w.earlier / 'runs').mkdir(mode=0o700)
        commands = {'run': lambda: self.w.run_plan(),
                    'smoke': lambda: self.w.command('smoke', '--session', SESSION),
                    'preflight': lambda: self.w.command('preflight', '--session', SESSION),
                    'browser-check': lambda: self.w.command('browser-check', '--profile', 'browser', '--image', 'pi-agent-tests:core')}
        for name, command in commands.items():
            with self.subTest(command=name):
                command()
                self.assertFalse(self.w.current.exists(), f'{name} created the current-name directory')
                self.assertEqual(self.w.environment_status(), self.baseline)
        self.assertEqual(self.w.where()['earlier']['session'], True)

    def test_preflight_without_the_mkdir_moves_the_session_to_the_current_name(self):
        # The control: the same environment and the same command, no runs directory in the earlier one.
        self.earlier_only_with_a_saved_session(self.models_server())
        done = self.w.command('preflight', '--session', SESSION)
        self.assertEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])
        self.assertTrue((self.w.current / 'runs').is_dir())
        self.assertNotEqual(self.w.environment_status(), self.baseline, 'the confirmed session is out of sight')

    # -- both names

    def test_creating_the_current_name_by_hand_starts_an_empty_registry(self):
        # Why the text says not to create it: the next run registers in a new, empty directory of the current name.
        self.w.earlier.mkdir(parents=True)
        results = ('--results-dir', self.w.root / 'results')
        self.assertEqual(self.w.run_plan(*results).returncode, 0)
        self.assertEqual(self.w.where()['earlier']['lease'], True)
        self.w.current.mkdir()
        self.assertEqual(self.w.run_plan(*results).returncode, 0)
        self.assertTrue(self.w.where()['current']['lease'])
        self.assertGreater(self.w.where()['current']['records'], 0)

    def test_older_runs_are_reached_with_results_dir_when_both_names_exist(self):
        self.w.earlier.mkdir(parents=True)
        older = self.w.earlier / 'runs'
        self.assertEqual(self.w.run_plan('--results-dir', older).returncode, 0)
        run_dirs = [p for p in older.iterdir() if p.is_dir() and p.name != 'latest']
        self.assertEqual(len(run_dirs), 1)
        self.w.current.mkdir()
        status = self.w.command('status', '--run', run_dirs[0], '--results-dir', older)
        self.assertEqual(status.returncode, 0, status.stdout[-300:] + status.stderr[-300:])

    def test_pi_lab_state_dir_moves_sessions_and_neither_runs_nor_the_lease(self):
        # Both names exist; PI_LAB_STATE_DIR names the earlier directory.
        self.w.earlier.mkdir(parents=True)
        self.w.current.mkdir()
        self.w.save_environment(PI_LAB_STATE_DIR=str(self.w.earlier))
        self.assertTrue((self.w.earlier / 'sessions' / f'{SESSION}.json').is_file())
        self.assertFalse((self.w.current / 'sessions' / f'{SESSION}.json').exists())
        doctor = self.w.command('doctor', '--skip-network', '--format', 'json', PI_LAB_STATE_DIR=str(self.w.earlier))
        rows = {row['check']: row for row in json.loads(doctor.stdout)['checks']}
        self.assertIn(str(self.w.current / 'operation.lock'), rows['host-lock']['detail'])
        self.assertNotIn(str(self.w.earlier / 'operation.lock'), rows['host-lock']['detail'])

    def test_without_the_variable_the_session_is_in_the_current_directory(self):
        # Control for the session sentence: the same save with no PI_LAB_STATE_DIR.
        self.w.earlier.mkdir(parents=True)
        self.w.current.mkdir()
        self.w.save_environment()
        self.assertTrue((self.w.current / 'sessions' / f'{SESSION}.json').is_file())
        self.assertFalse((self.w.earlier / 'sessions' / f'{SESSION}.json').exists())

    def test_doctor_says_what_is_in_use_and_that_the_earlier_one_also_exists(self):
        self.w.earlier.mkdir(parents=True)
        self.w.current.mkdir()
        row = self.w.doctor_row()
        self.assertEqual(row['status'], 'warn')
        self.assertTrue(row['detail'].startswith('state: ~/.local/state/pi-agent-test-env (current name; '
                                                 '~/.local/state/pi-agentic-development also exists)'), row['detail'])
        self.assertIn('may hold older runs and sessions', row['remedy'])
        self.assertIn('Never rename, move or delete either directory', row['remedy'])
        self.w.current.rmdir()
        self.assertNotIn('also exists', self.w.doctor_row()['detail'].split('configuration:')[0], 'control: the earlier name alone')

    def test_the_documented_commands_read_an_older_run_and_an_older_session_in_bash_and_zsh(self):
        # The code block of HARNESSES.md, pasted into each shell, with the run and the session of a temporary home.
        self.earlier_only_with_a_saved_session()
        runs = self.w.earlier / 'runs'
        runs.mkdir(mode=0o700)
        self.assertEqual(self.w.run_plan().returncode, 0)
        run_dir = next(p for p in runs.iterdir() if p.name != 'latest')
        self.w.current.mkdir()  # both names exist: the earlier one is out of sight by default
        self.assertNotEqual(self.w.environment_status(), self.baseline)
        page = (TESTS.parent / 'skill/references/HARNESSES.md').read_text()
        block = re.search(r'### Earlier and current names.*?```bash\n(.*?)```', page, re.S).group(1)
        self.assertNotRegex(block, r'(?m)^[^#\n]*\s#', 'no comment behind a command: an interactive zsh would run it as a word')
        block = block.replace('$SKILL_DIR', str(TESTS.parent / 'skill')).replace('RUN_ID', run_dir.name).replace('SESSION', SESSION)
        block = block.replace('python3', sys.executable)
        shells = [shell for shell in ('bash', 'zsh') if shutil.which(shell)]
        self.assertTrue(shells)
        for shell in shells:
            with self.subTest(shell=shell):
                done = subprocess.run([shutil.which(shell), '-c', block], capture_output=True, text=True,
                                      env={**self.w.environment, 'HOME': str(self.w.home), 'PYTHONDONTWRITEBYTECODE': '1',
                                           'PATH': self.w.environment['PATH'] + ':/bin:/usr/bin'})
                self.assertEqual(done.returncode, self.baseline, done.stdout[-300:] + done.stderr[-300:])
                self.assertIn('Overall Status:', done.stdout)
                self.assertNotIn('UNKNOWN', done.stdout)

    def test_doctor_gives_its_report_with_both_names_and_any_variables(self):
        # The real command line: a report (never a crash) with both names and PI_LAB_STATE_DIR, PI_LAB_LOCK_FILE and
        # PI_LAB_CONFIG_DIR each unset, empty or set. An empty PI_LAB_LOCK_FILE is refused by the tool itself, before
        # doctor starts, as for every command.
        self.w.earlier.mkdir(parents=True)
        self.w.current.mkdir()
        named = str(self.w.root / 'named')
        for state, lock, config in itertools.product((None, '', named), (None, named), (None, '', named)):
            variables = {name: value for name, value in (('PI_LAB_STATE_DIR', state), ('PI_LAB_LOCK_FILE', lock),
                                                         ('PI_LAB_CONFIG_DIR', config)) if value is not None}
            with self.subTest(**variables):
                done = self.w.command('doctor', '--skip-network', '--format', 'json', **variables)
                self.assertIn(done.returncode, (1, 2), done.stdout[-200:] + done.stderr[-300:])  # BLOCKED for the missing environment
                row = {item['check']: item for item in json.loads(done.stdout)['checks']}['state-directory']
                self.assertEqual(row['status'], 'warn')
                self.assertIn('may hold older runs and sessions', row['remedy'])
        refused = self.w.command('doctor', '--skip-network', PI_LAB_LOCK_FILE='')
        self.assertEqual(refused.returncode, 1)
        self.assertIn('PI_LAB_LOCK_FILE must be an absolute lease path', refused.stderr)

    # -- the configuration directory

    def test_the_earlier_configuration_directory_stays_in_effect_through_saving_and_runs(self):
        # Nothing comparable to the state directory: no command creates the current-name environment directory.
        self.w.earlier_config.mkdir(parents=True, mode=0o700)
        self.w.save_environment()
        self.assertTrue((self.w.earlier_config / 'environment.json').is_file())
        self.assertEqual(self.w.environment_status(), 12)
        self.assertEqual(self.w.run_plan('--results-dir', self.w.root / 'results').returncode, 0)
        self.assertEqual(self.w.environment_status(), 12)
        self.assertFalse(self.w.current_config.exists())
        row = self.w.doctor_row()
        self.assertIn('Nothing needs doing', row['remedy'])

    def test_with_both_configuration_directories_the_saved_environment_is_reached_with_pi_lab_config_dir(self):
        self.w.earlier_config.mkdir(parents=True, mode=0o700)
        self.w.save_environment()
        self.assertEqual(self.w.environment_status(), 12)  # control: before the current name exists
        self.w.current_config.mkdir(parents=True, mode=0o700)
        self.assertEqual(self.w.environment_status(), 10, 'the environment saved under the earlier name is out of sight')
        self.assertEqual(self.w.environment_status(PI_LAB_CONFIG_DIR=str(self.w.earlier_config)), 12)
        row = self.w.doctor_row()
        self.assertIn('may hold an environment saved earlier', row['remedy'])
        self.assertEqual(self.w.environment_status(PI_LAB_CONFIG_DIR=str(self.w.earlier_config)), 12)


if __name__ == '__main__':
    unittest.main()
