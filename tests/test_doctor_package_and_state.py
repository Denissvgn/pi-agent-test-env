"""doctor's package-integrity and state-directory rows, run through the real command line.

Each run uses a temporary HOME, the XDG variables and PI_LAB_* set (or unset) explicitly, a temporary lease,
and the fake docker first on PATH. Nothing of this machine is read or changed. doctor's status is BLOCKED here
because no model environment is saved; the tests look at the two new rows and at the exit code relative to a
pristine run.
"""
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SKILL = ROOT / 'skill'
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(SKILL / 'scripts'))
import export_skill  # noqa: E402
import fake_docker  # noqa: E402


def tree(root: Path) -> dict:
    found = {}
    for directory, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(directory) / name
            status = os.lstat(path)
            content = None if path.is_dir() or path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest()
            found[str(path.relative_to(root))] = (stat.S_IFMT(status.st_mode), status.st_size, status.st_mtime_ns, content)
    return found


class DoctorRunner:
    def __init__(self, temp: Path):
        self.home = temp / 'home'
        self.home.mkdir()
        self.lease = temp / 'lease'
        (temp / 'fake').mkdir()
        _, _, self.docker_environment = fake_docker.install(temp / 'fake')

    def run(self, script=SKILL / 'scripts/pi_lab.py', **variables):
        environment = {'HOME': str(self.home), 'PYTHONDONTWRITEBYTECODE': '1', **self.docker_environment, **variables}
        environment = {name: value for name, value in environment.items() if value is not None}
        done = subprocess.run([sys.executable, str(script), 'doctor', '--skip-network', '--lock-file', str(self.lease),
                               '--format', 'json'], env=environment, capture_output=True, text=True)
        report = json.loads(done.stdout)
        return done.returncode, {row['check']: row for row in report['checks']}


class StateDirectoryDoctorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-doctor-state-')
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name).resolve()
        self.runner = DoctorRunner(self.temp)
        self.home = self.runner.home
        self.current_state = self.home / '.local/state/pi-agent-test-env'
        self.earlier_state = self.home / '.local/state/pi-agentic-development'
        self.earlier_config = self.home / '.config/pi-agentic-development'

    def test_with_no_directories_the_current_names_are_named_and_nothing_is_warned(self):
        code, rows = self.runner.run()
        row = rows['state-directory']
        self.assertEqual(row['status'], 'ok')
        self.assertIn('state: ~/.local/state/pi-agent-test-env (current name)', row['detail'])
        self.assertIn('configuration: ~/.config/pi-agent-test-env/environment (current name)', row['detail'])
        self.assertNotIn('reason', row)
        self.assertFalse(self.current_state.exists(), 'doctor must not create the directories it names')

    def test_the_earlier_name_alone_is_in_effect_and_warns_with_the_reason(self):
        # AC3, first half: the earlier-named directory is the one in effect, and doctor says why.
        (self.earlier_state / 'runs').mkdir(parents=True)
        (self.earlier_config / 'environment').mkdir(parents=True)
        code, rows = self.runner.run()
        row = rows['state-directory']
        self.assertEqual(row['status'], 'warn')
        self.assertEqual(row['reason'], 'state-directory-earlier-name')
        self.assertIn('state: ~/.local/state/pi-agentic-development (earlier name)', row['detail'])
        self.assertIn('configuration: ~/.config/pi-agentic-development/environment (earlier name', row['detail'])
        self.assertIn('results: ~/.local/state/pi-agentic-development/runs (earlier name', row['detail'])
        self.assertIn('Never rename, move or delete', row['remedy'])
        self.assertFalse(self.current_state.exists(), 'doctor must not create the current name')

    def test_with_both_names_present_doctor_names_the_one_in_effect_and_warns(self):
        # AC3, second half: both exist; the current name is in effect and the earlier one is named as unused.
        (self.earlier_state / 'runs').mkdir(parents=True)
        self.current_state.mkdir(parents=True)
        code, rows = self.runner.run()
        row = rows['state-directory']
        self.assertEqual(row['status'], 'warn')
        self.assertIn('state: ~/.local/state/pi-agent-test-env (current name; ~/.local/state/pi-agentic-development '
                      'also exists)', row['detail'])
        self.assertIn('results: ~/.local/state/pi-agentic-development/runs (earlier name)', row['detail'])
        self.assertEqual(sorted(p.name for p in self.current_state.iterdir()), [])

    def test_a_directory_named_by_a_variable_is_not_a_warning(self):
        named = self.temp / 'named-state'
        (self.home / '.local/state/pi-agentic-development').mkdir(parents=True)
        code, rows = self.runner.run(PI_LAB_STATE_DIR=str(named), PI_LAB_CONFIG_DIR=str(self.temp / 'config'))
        row = rows['state-directory']
        self.assertIn(f'state: {named} (set by PI_LAB_STATE_DIR)', row['detail'])
        self.assertIn(f'configuration: {self.temp / "config"} (set by PI_LAB_CONFIG_DIR)', row['detail'])

    def test_xdg_config_home_moves_the_configuration_directory_and_its_warning(self):
        xdg = self.temp / 'xdg'
        (xdg / 'pi-agentic-development/environment').mkdir(parents=True)
        code, rows = self.runner.run(XDG_CONFIG_HOME=str(xdg))
        row = rows['state-directory']
        self.assertEqual(row['status'], 'warn')
        self.assertIn(f'configuration: {xdg / "pi-agentic-development/environment"} (earlier name', row['detail'])

    def test_each_situation_has_its_own_remedy_of_at_most_300_characters(self):
        # One short remedy for the situation that is present, not one text for all of them.
        remedies = {}
        (self.earlier_state).mkdir(parents=True)
        remedies['earlier name, no runs directory'] = self.runner.run()[1]['state-directory']['remedy']
        (self.earlier_state / 'runs').mkdir()
        remedies['earlier name with runs directory'] = self.runner.run()[1]['state-directory']['remedy']
        self.current_state.mkdir(parents=True)
        remedies['both names'] = self.runner.run()[1]['state-directory']['remedy']
        shutil.rmtree(self.earlier_state)
        shutil.rmtree(self.current_state)
        (self.earlier_config / 'environment').mkdir(parents=True)
        remedies['earlier configuration'] = self.runner.run()[1]['state-directory']['remedy']
        (self.home / '.config/pi-agent-test-env/environment').mkdir(parents=True)
        remedies['both configurations'] = self.runner.run()[1]['state-directory']['remedy']
        for situation, text in remedies.items():
            with self.subTest(situation=situation):
                self.assertLessEqual(len(text), 300, text)
                self.assertIn('Never rename, move or delete', text)
        self.assertEqual(len(set(remedies.values())), len(remedies), 'every situation says something of its own')

    def test_the_row_survives_every_combination_of_the_variables_in_every_situation(self):
        # Each of PI_LAB_STATE_DIR, PI_LAB_LOCK_FILE and PI_LAB_CONFIG_DIR unset, empty and set, in every situation of
        # the directories: no crash, the status the directories decide, and the sentence of that situation.
        sys.path.insert(0, str(SKILL / 'scripts'))
        import pi_lab
        home = self.home
        state, config = home / '.local/state', home / '.config'
        situations = {
            'none': ([], 'ok', None),
            'earlier, no runs': ([state / 'pi-agentic-development'], 'warn', 'mkdir -m 700'),
            'earlier with runs': ([state / 'pi-agentic-development/runs'], 'warn', 'Nothing needs doing'),
            'both': ([state / 'pi-agentic-development', state / 'pi-agent-test-env'], 'warn', 'may hold older runs and sessions'),
            'earlier configuration': ([config / 'pi-agentic-development/environment'], 'warn', 'Nothing needs doing'),
            'both configurations': ([config / 'pi-agentic-development/environment', config / 'pi-agent-test-env/environment'],
                                    'warn', 'may hold an environment saved earlier'),
        }
        values = {'unset': None, 'empty': '', 'set': str(self.temp / 'named')}
        for name, (directories, status, sentence) in situations.items():
            for path in (state, config):
                shutil.rmtree(path, ignore_errors=True)
            for directory in directories:
                directory.mkdir(parents=True)
            for state_value, lock_value, config_value in itertools.product(values.values(), repeat=3):
                changes = {'HOME': str(home), 'PI_LAB_STATE_DIR': state_value, 'PI_LAB_LOCK_FILE': lock_value, 'PI_LAB_CONFIG_DIR': config_value}
                label = f'{name}: {changes}'
                with self.subTest(label), mock.patch.dict(os.environ):
                    os.environ.pop('XDG_CONFIG_HOME', None)
                    for variable, value in changes.items():
                        os.environ.pop(variable, None)
                        if value is not None:
                            os.environ[variable] = value
                    row = pi_lab._state_directory_check()
                    # The state situations are decided by the directories alone; a variable that moves the
                    # configuration directory makes the advice for that directory fall away.
                    advice_falls_away = config_value and name.endswith('configuration') or config_value and name.endswith('configurations')
                    expected = 'ok' if advice_falls_away or not sentence else status
                    self.assertEqual(row['status'], expected, row)
                    if expected == 'ok':
                        self.assertNotIn('remedy', row)
                    else:
                        self.assertIn(sentence, row['remedy'], row)
                        self.assertTrue(all(len(part) <= 300 for part in row['remedy'].split('. ')), row['remedy'])
                    self.assertEqual('(set by PI_LAB_STATE_DIR)' in row['detail'], bool(state_value), row['detail'])
                    self.assertEqual('(set by PI_LAB_CONFIG_DIR)' in row['detail'], bool(config_value), row['detail'])

    def test_an_unreadable_state_or_configuration_directory_is_said_to_be_unreadable_not_named(self):
        # Doctor must give its report on every supported Python: before 3.14, Path.exists() raises PermissionError for a
        # path below an unreadable folder, where 3.14 answers False.
        if os.geteuid() == 0:
            self.skipTest('root reads any directory')
        self.earlier_state.mkdir(parents=True)
        (self.earlier_config / 'environment').mkdir(parents=True)
        for label, base in (('state', self.home / '.local/state'), ('configuration', self.home / '.config')):
            with self.subTest(unreadable=label):
                os.chmod(base, 0)
                try:
                    code, rows = self.runner.run()
                finally:
                    os.chmod(base, 0o755)
                row = rows['state-directory']
                self.assertEqual(row['status'], 'warn')
                self.assertIn(f'{label}: cannot be read', row['detail'])
                self.assertNotIn(f'{label}: ~/.', row['detail'].split('; ')[0] if label == 'state' else row['detail'].split('; ')[1])
                self.assertIn('read access to the directory named and the folders above it', row['remedy'])
        row = self.runner.run()[1]['state-directory']
        self.assertEqual(row['status'], 'warn', 'control: readable again, and the earlier names warn')
        self.assertNotIn('cannot be read', row['detail'])

    def test_the_new_rows_never_block_the_run(self):
        # The exit code is the same whether or not the earlier names are present.
        code_clean, rows_clean = self.runner.run()
        (self.earlier_state / 'runs').mkdir(parents=True)
        (self.earlier_config / 'environment').mkdir(parents=True)
        code_earlier, rows_earlier = self.runner.run()
        self.assertEqual(code_clean, code_earlier)
        self.assertNotEqual(rows_earlier['state-directory']['status'], 'fail')


class PackageDoctorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-doctor-package-')
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name).resolve()
        self.runner = DoctorRunner(self.temp)

    def extracted_package(self) -> Path:
        """A release archive built by the exporter from a copy whose manifest is regenerated, then extracted."""
        source = self.temp / 'source/pi-agent-test-env'
        shutil.copytree(SKILL, source, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        export_skill.update_manifest(source)
        archive = export_skill.build_universal_zip(source, self.temp / 'pi-agent-test-env.zip')
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(self.temp / 'extracted')
        return self.temp / 'extracted/pi-agent-test-env'

    def test_an_extracted_release_archive_passes_and_one_changed_byte_is_named(self):
        # AC2 end to end: doctor of the extracted archive passes; then one byte of a script is changed.
        package = self.extracted_package()
        code, rows = self.runner.run(package / 'scripts/pi_lab.py')
        self.assertEqual(rows['package-integrity']['status'], 'ok', rows['package-integrity'])
        self.assertIn('matches MANIFEST.sha256', rows['package-integrity']['detail'])
        script = package / 'scripts/pi_lab.py'
        script.write_bytes(script.read_bytes() + b'\n')  # one byte more; the script stays valid
        changed_code, rows = self.runner.run(script)
        row = rows['package-integrity']
        self.assertEqual(row['status'], 'warn')
        self.assertEqual(row['reason'], 'package-integrity')
        self.assertIn('1 changed: scripts/pi_lab.py', row['detail'])
        self.assertEqual(changed_code, code, 'a changed package must not change the exit code')

    def test_an_unreadable_directory_of_the_package_is_one_name_in_the_row(self):
        if os.geteuid() == 0:
            self.skipTest('root reads any directory')
        package = self.extracted_package()
        locked = package / 'references'
        count = len([p for p in locked.rglob('*') if p.is_file()])
        self.assertGreater(count, 10, 'the real package has many files in this directory')
        os.chmod(locked, 0)
        try:
            code, rows = self.runner.run(package / 'scripts/pi_lab.py')
        finally:
            os.chmod(locked, 0o755)
        row = rows['package-integrity']
        self.assertEqual(row['status'], 'warn')
        self.assertIn('1 unreadable: references', row['detail'])
        self.assertNotIn('references/', row['detail'])

    def test_doctor_never_writes_into_the_package(self):
        package = self.extracted_package()
        before = tree(package)
        self.runner.run(package / 'scripts/pi_lab.py')
        self.assertEqual(tree(package), before)

    def test_the_development_checkout_says_what_is_true_about_its_manifest(self):
        # A pull request regenerates the manifest, so "regenerated only for a release" would be wrong.
        code, rows = self.runner.run()
        detail = rows['package-integrity']['detail']
        self.assertNotIn('only for a release', detail)
        self.assertIn('being edited', detail)

    def test_the_checkout_is_a_development_checkout_and_is_not_written(self):
        before = tree(SKILL)
        code, rows = self.runner.run()
        self.assertEqual(rows['package-integrity']['status'], 'ok')
        self.assertIn('development checkout', rows['package-integrity']['detail'])
        self.assertEqual(tree(SKILL), before)


if __name__ == '__main__':
    unittest.main()
