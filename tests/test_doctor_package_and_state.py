"""doctor's package-integrity and state-directory rows, run through the real command line.

Each run uses a temporary HOME, the XDG variables and PI_LAB_* set (or unset) explicitly, a temporary lease,
and the fake docker first on PATH. Nothing of this machine is read or changed. doctor's status is BLOCKED here
because no model environment is saved; the tests look at the two new rows and at the exit code relative to a
pristine run.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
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
        self.assertIn('state: ~/.local/state/pi-agentic-development (earlier name, in use because '
                      '~/.local/state/pi-agent-test-env does not exist)', row['detail'])
        self.assertIn('configuration: ~/.config/pi-agentic-development/environment (earlier name', row['detail'])
        self.assertIn('results: ~/.local/state/pi-agentic-development/runs (earlier name', row['detail'])
        self.assertIn('Never rename, move or delete it', row['remedy'])
        self.assertFalse(self.current_state.exists(), 'doctor must not create the current name')

    def test_with_both_names_present_doctor_names_the_one_in_effect_and_warns(self):
        # AC3, second half: both exist; the current name is in effect and the earlier one is named as unused.
        (self.earlier_state / 'runs').mkdir(parents=True)
        self.current_state.mkdir(parents=True)
        code, rows = self.runner.run()
        row = rows['state-directory']
        self.assertEqual(row['status'], 'warn')
        self.assertIn('state: ~/.local/state/pi-agent-test-env (current name, in use; ~/.local/state/pi-agentic-development '
                      'also exists and is not used)', row['detail'])
        self.assertIn('results: ~/.local/state/pi-agentic-development/runs (earlier name, in use because', row['detail'])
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
                self.assertTrue('HARNESSES.md' in text or 'nothing needs doing' in text, text)
        self.assertEqual(len(set(remedies.values())), len(remedies), 'every situation says something of its own')

    def test_a_named_lease_or_state_directory_is_not_claimed_to_move(self):
        # With PI_LAB_LOCK_FILE set the lease is not in the state directory; with PI_LAB_STATE_DIR set the sessions are not.
        self.earlier_state.mkdir(parents=True)
        lease = str(self.temp / 'named-lease')
        row = self.runner.run(PI_LAB_LOCK_FILE=lease)[1]['state-directory']
        self.assertIn('the sessions follow the current name', row['detail'])
        self.assertNotIn('lease', row['detail'] + row['remedy'])
        self.assertNotIn('host registry', row['detail'] + row['remedy'])
        row = self.runner.run(PI_LAB_STATE_DIR=str(self.temp / 'named-state'))[1]['state-directory']
        self.assertNotIn('sessions', row['remedy'])
        self.assertIn('the lease and the host registry follow the current name', row['detail'])
        row = self.runner.run(PI_LAB_LOCK_FILE=lease, PI_LAB_STATE_DIR=str(self.temp / 'named-state'))[1]['state-directory']
        self.assertEqual(row['status'], 'ok', row)  # nothing moves: nothing to warn about
        self.assertNotIn('mkdir', row['detail'])

    def test_an_unreadable_state_directory_is_said_to_be_unreadable_not_named(self):
        if os.geteuid() == 0:
            self.skipTest('root reads any directory')
        self.earlier_state.mkdir(parents=True)
        base = self.home / '.local/state'
        os.chmod(base, 0)
        try:
            row = self.runner.run()[1]['state-directory']
        finally:
            os.chmod(base, 0o755)
        self.assertEqual(row['status'], 'warn')
        self.assertIn('state: cannot be read', row['detail'])
        self.assertIn('results: cannot be read', row['detail'])
        self.assertNotIn('current name)', row['detail'].split('configuration:')[0])
        self.assertIn('read access', row['remedy'])
        self.assertEqual(self.runner.run()[1]['state-directory']['status'], 'warn', 'control: readable again, and the earlier name warns')
        self.assertNotIn('cannot be read', self.runner.run()[1]['state-directory']['detail'])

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
