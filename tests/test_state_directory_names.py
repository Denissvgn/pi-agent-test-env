"""The advice about the two per-user directory names is true when it is followed, and what it forbids is shown to do harm.

Each test runs the real command line with the fake docker first on PATH (tests/fake_docker.py) and a
temporary HOME. Nothing of this machine is read or changed. Three situations of the state directory are
told apart, and each has a control that does what the advice says not to do (or nothing at all):

* only the earlier name, with a runs directory in it: runs stay there, nothing needs doing;
* only the earlier name, without one: the first run without --results-dir creates the current-name runs
  directory and the lease, the host registry and the sessions switch; creating the earlier runs directory
  (mode 0700, as the tool does) or always passing --results-dir keeps all three;
* both names: the earlier host registry is not consulted by the next run; `registry-inspect`, `leftovers`
  and `cleanup` reach it with --lock-file.

The registry and the run records hold absolute paths, so a directory renamed after a run blocks the next
run; the control of that test is the same sequence without the rename.
"""
import http.server
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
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
        flags = [base_url if flag == ENDPOINT['base_url'] and base_url else flag for flag in SAVE_FLAGS]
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
        server = http.server.HTTPServer(('127.0.0.1', 0), ModelsHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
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
        self.assertIn(advice.group(0), row['detail'], 'the row and its remedy give the same command')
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

    def test_doctor_tells_the_two_earlier_name_situations_apart(self):
        self.w.earlier.mkdir(parents=True)
        without = self.w.doctor_row()
        self.assertEqual(without['status'], 'warn')
        self.assertIn('has no runs directory', without['detail'])
        self.assertIn('mkdir -m 700 ~/.local/state/pi-agentic-development/runs', without['detail'])
        self.assertIn('mkdir -m 700 ~/.local/state/pi-agentic-development/runs', without['remedy'])
        self.assertNotIn('Nothing needs doing', without['remedy'])
        self.assertNotIn('--results-dir', without['detail'] + without['remedy'], 'one safe way only')
        (self.w.earlier / 'runs').mkdir(mode=0o700)
        with_runs = self.w.doctor_row()
        self.assertIn('Nothing needs doing', with_runs['remedy'])
        self.assertNotIn('has no runs directory', with_runs['detail'])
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

    def test_doctor_says_what_is_in_use_and_that_the_earlier_registry_is_not_consulted(self):
        self.w.earlier.mkdir(parents=True)
        self.w.current.mkdir()
        row = self.w.doctor_row()
        self.assertEqual(row['status'], 'warn')
        self.assertTrue(row['detail'].startswith('state: ~/.local/state/pi-agent-test-env (current name, in use; '), row['detail'])
        self.assertIn('also exists and is not used', row['detail'])
        self.assertIn('the lease, the host registry and the sessions in ~/.local/state/pi-agentic-development are not consulted', row['remedy'])
        self.assertIn('leftovers of earlier runs are not seen', row['remedy'])
        self.assertNotIn('--lock-file', row['detail'] + row['remedy'], 'the commands are in HARNESSES.md only')
        self.w.current.rmdir()
        self.assertNotIn('not consulted', self.w.doctor_row()['remedy'], 'control: the earlier name alone is consulted')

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
        self.assertIn('stays in use; nothing needs doing', row['remedy'])

    def test_with_both_configuration_directories_the_saved_environment_is_reached_with_pi_lab_config_dir(self):
        self.w.earlier_config.mkdir(parents=True, mode=0o700)
        self.w.save_environment()
        self.assertEqual(self.w.environment_status(), 12)  # control: before the current name exists
        self.w.current_config.mkdir(parents=True, mode=0o700)
        self.assertEqual(self.w.environment_status(), 10, 'the environment saved under the earlier name is out of sight')
        self.assertEqual(self.w.environment_status(PI_LAB_CONFIG_DIR=str(self.w.earlier_config)), 12)
        row = self.w.doctor_row()
        self.assertIn('set PI_LAB_CONFIG_DIR to it', row['remedy'])


# A fake docker that keeps the agent container for a few seconds (so the run can be ended while its launch is
# recorded but not released) and that answers `docker ps` with one labelled container of the run named by
# FAKE_RUN_ID until `docker rm` names it.
HANGING = '''
    elif operation[:1] == ['agent']:
        if not (state / 'hung').exists():
            (state / 'hung').write_text('first agent launch')
            import time
            time.sleep(6)
            (state / 'slept').write_text('done')
            sys.exit(1)
        agent(args)
'''
LISTING = """elif args[:1] == ['rm']:
    if args[-1] == 'c0ffee01':
        (state / 'removed').write_text('done')
    print(args[-1])
elif args[:2] in (['ps', '-a'], ['ps', '-aq']) or args[:2] == ['network', 'ls']:
    run = os.environ.get('FAKE_RUN_ID', '')
    if run and args[0] == 'ps' and not (state / 'removed').exists():
        if '-aq' in args:
            print('c0ffee01')
        else:
            print('\\t'.join(['c0ffee01', 'pi-lab-fixture', 'exited', '2026-12-20 03:00:00 +0000 UTC', '1', run]))"""


class EarlierRegistryTests(unittest.TestCase):
    """The earlier registry still holds a launch that no run released, and the current name is in use.

    Two kinds of run can have left it: one made while the earlier directory had a runs directory (its evidence and
    its lease are both in the earlier directory), and the run that made the switch (its evidence is in the current
    runs directory, its lease in the earlier directory)."""

    started = False

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-state-registry-')
        self.addCleanup(temporary.cleanup)
        self.w = Workspace(Path(temporary.name).resolve())
        docker = self.w.root / 'fake-bin' / 'docker'
        text = docker.read_text()
        agent = "    elif operation[:1] == ['agent']:\n        agent(args)\n"
        rm = "elif args[:1] == ['rm']:\n    print(args[-1])"
        self.assertIn(agent, text)
        self.assertIn(rm, text)
        docker.write_text(text.replace(agent, HANGING.lstrip('\n')).replace(rm, LISTING))
        self.w.earlier.mkdir(parents=True, mode=0o700)
        self.w.save_environment()
        self.lease = self.w.earlier / 'operation.lock'
        self.addCleanup(self.wait_for_the_fake_agent)

    def wait_for_the_fake_agent(self):
        # The fake agent container ends by itself; nothing is killed, and the temporary folder is kept until it has.
        deadline = time.monotonic() + 15
        while self.started and time.monotonic() < deadline and not (self.w.docker_state / 'slept').exists():
            time.sleep(0.2)

    def start_and_end_a_run(self, runs: Path) -> str:
        """Start a real run, end that process (the one this test started) once its agent container is launched; return its run id."""
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('PI_APP_', 'PI_LAB_')) and key not in ('PI_API_KEY', 'DOCKER_HOST', 'PATH')}
        env.update(PYTHONPATH=str(fake_docker.SCRIPTS), PYTHONDONTWRITEBYTECODE='1', HOME=str(self.w.home), **self.w.environment)
        argv = [sys.executable, '-c', fake_docker.WRAPPER.format(scripts=str(fake_docker.SCRIPTS)), 'run', '--project', str(self.w.project),
                '--plan', str(self.w.root / 'plan.json'), '--endpoint', str(self.w.root / 'endpoint.json')]
        process = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.started = True
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                launches = fake_docker.read_lines(self.w.docker_state / 'launches.jsonl')
                if any(item['operation'][:1] == ['agent'] for item in launches):
                    break
                time.sleep(0.2)
            else:
                self.fail('the agent container was never launched')
        finally:
            process.kill()
            process.wait()
        (self.w.docker_state / 'removed').unlink(missing_ok=True)
        found = [p for p in runs.iterdir() if p.name != 'latest']
        self.assertEqual(len(found), 1)
        self.run_dir = found[0]
        return json.loads((found[0] / 'identity.json').read_text())['run_id']

    def statuses(self, base: Path) -> list:
        registry = base / 'operation.lock.registry'
        return sorted(json.loads(path.read_text())['status'] for path in registry.glob('*.json')) if registry.exists() else []

    def reach_the_earlier_registry(self, runs: Path, run_id: str):
        """The documented commands, to the end: they read the earlier registry, list the leftover and remove it."""
        variables = {'FAKE_RUN_ID': run_id}
        # The default lease is the current one: it does not exist yet, so the registry command has nothing to read.
        self.assertEqual(self.w.command('registry-inspect').returncode, 2)
        inspected = self.w.command('registry-inspect', '--lock-file', self.lease)
        self.assertEqual(inspected.returncode, 0, inspected.stdout[-300:])
        self.assertEqual(json.loads(inspected.stdout)['before']['statuses'].get('intent'), 1)
        # The next run, by default, registers in the current name and leaves the earlier registry as it was.
        before = self.statuses(self.w.earlier)
        self.assertEqual(self.w.run_plan('--results-dir', self.w.root / 'results', **variables).returncode, 0)
        self.assertEqual(self.statuses(self.w.earlier), before, 'the earlier registry is not consulted by a run')
        self.assertGreater(len(self.statuses(self.w.current)), 0)
        # The container of the ended run is still listed, as a leftover of a run that has no supervisor.
        (self.w.docker_state / 'removed').unlink(missing_ok=True)
        listed = self.w.command('leftovers', '--results-dir', runs, '--lock-file', self.lease, **variables)
        self.assertIn('pi-lab-fixture', listed.stdout)
        self.assertIn('supervisor_gone', listed.stdout)
        # Without --lock-file, cleanup refuses a run admitted under the earlier lease and removes nothing.
        refused = self.w.command('cleanup', '--run', run_id, '--results-dir', runs, **variables)
        self.assertEqual(refused.returncode, 2)
        self.assertIn('another host lease', refused.stderr)
        self.assertEqual(self.statuses(self.w.earlier), before)
        # The advice: preview with the earlier lease, then remove and reconcile.
        preview = self.w.command('cleanup', '--run', run_id, '--results-dir', runs, '--lock-file', self.lease, **variables)
        self.assertEqual(preview.returncode, 0, preview.stderr[-300:])
        self.assertIn('Would remove container pi-lab-fixture', preview.stdout)
        self.assertEqual(self.statuses(self.w.earlier), before, 'a preview changes nothing')
        removed = self.w.command('cleanup', '--run', run_id, '--results-dir', runs, '--lock-file', self.lease, '--yes', **variables)
        self.assertEqual(removed.returncode, 0, removed.stdout[-300:] + removed.stderr[-300:])
        self.assertTrue((self.w.docker_state / 'removed').exists(), 'docker rm named the leftover container')
        self.assertNotIn('intent', self.statuses(self.w.earlier), 'cleanup under the earlier lease reconciled the earlier registry')
        self.assertTrue((self.run_dir / 'result.json').exists())

    def test_a_run_made_while_the_earlier_directory_had_runs(self):
        # Evidence and lease are both in the earlier directory: --results-dir names the earlier runs directory.
        (self.w.earlier / 'runs').mkdir(mode=0o700)
        run_id = self.start_and_end_a_run(self.w.earlier / 'runs')
        self.assertIn('intent', self.statuses(self.w.earlier), 'the ended run left an unreleased launch')
        self.assertFalse((self.run_dir / 'result.json').exists())
        self.w.current.mkdir(mode=0o700)  # both names exist now
        self.reach_the_earlier_registry(self.w.earlier / 'runs', run_id)

    def test_the_run_that_made_the_switch(self):
        # No runs directory in the earlier one: the run creates the current-name runs directory (its evidence goes there)
        # and still takes the earlier lease. --results-dir names the CURRENT runs directory, --lock-file the earlier lease.
        run_id = self.start_and_end_a_run(self.w.current / 'runs')
        self.assertTrue(self.w.current.is_dir(), 'both names exist without anyone creating the current name by hand')
        self.assertFalse((self.w.earlier / 'runs').exists())
        self.assertIn('intent', self.statuses(self.w.earlier))
        # With the earlier runs directory, the run is not found: this is why HARNESSES.md names both directories.
        (self.w.earlier / 'runs').mkdir(mode=0o700)
        missing = self.w.command('cleanup', '--run', run_id, '--results-dir', self.w.earlier / 'runs', '--lock-file', self.lease)
        self.assertEqual(missing.returncode, 2)
        (self.w.earlier / 'runs').rmdir()
        self.reach_the_earlier_registry(self.w.current / 'runs', run_id)


if __name__ == '__main__':
    unittest.main()
