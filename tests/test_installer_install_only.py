"""`export_skill.py --install HARNESS --install-only` links the skill and writes nothing else.

The command line is run for real, with a temporary target project and a temporary output directory. The
source tree and the output directory are snapshotted before and after (names, types, sizes, modes,
modification times and contents), so that a write anywhere in them shows as a difference.
"""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skill'
SCRIPT = SKILL / 'scripts' / 'export_skill.py'
sys.path.insert(0, str(SKILL / 'scripts'))
import export_skill  # noqa: E402


def snapshot(root: Path) -> dict:
    """Everything below root: type, mode, size, modification time, and a digest or link target."""
    found = {'.': None}
    for directory, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = os.path.join(directory, name)
            status = os.lstat(path)
            if stat.S_ISLNK(status.st_mode):
                value = ('link', os.readlink(path))
            elif stat.S_ISDIR(status.st_mode):
                value = ('dir',)
            else:
                value = ('file', hashlib.sha256(Path(path).read_bytes()).hexdigest())
            found[os.path.relpath(path, root)] = (value, stat.S_IMODE(status.st_mode), status.st_size, status.st_mtime_ns)
    return found


def run_installer(*arguments, script=SCRIPT, cwd=None):
    return subprocess.run([sys.executable, str(script), *arguments], capture_output=True, text=True, cwd=cwd,
                          env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})


class InstallOnlyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-install-only-')
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name).resolve()
        self.project = self.temp / 'project'
        self.output = self.temp / 'output'
        self.project.mkdir()
        self.output.mkdir()

    def install_only(self, harness):
        return run_installer('--install', harness, '--install-only', '--target-dir', str(self.project),
                             '--output-dir', str(self.output))

    def test_creates_the_link_and_leaves_source_and_output_byte_identical(self):
        # AC1: --install claude --install-only into a temporary project.
        before_source, before_output = snapshot(SKILL), snapshot(self.output)
        done = self.install_only('claude')
        self.assertEqual(done.returncode, 0, done.stderr)
        link = self.project / '.claude/skills/pi-agent-test-env'
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), SKILL.resolve())
        self.assertEqual(snapshot(SKILL), before_source)
        self.assertEqual(snapshot(self.output), before_output)

    def test_every_harness_is_installed_without_writing_the_package_or_archives(self):
        for harness in ('codex', 'antigravity', 'all'):
            with self.subTest(harness=harness):
                shutil.rmtree(self.project)
                self.project.mkdir()
                before_source, before_output = snapshot(SKILL), snapshot(self.output)
                done = self.install_only(harness)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(snapshot(SKILL), before_source)
                self.assertEqual(snapshot(self.output), before_output)
                self.assertEqual(sorted(p.name for p in self.output.iterdir()), [])

    def test_the_claude_command_file_is_written_into_the_target_only(self):
        # The claude harness also needs its command file; it is written next to the link, in the target project.
        before_source = snapshot(SKILL)
        self.assertEqual(self.install_only('claude').returncode, 0)
        command = self.project / '.claude/commands/pi-agent-test-env.md'
        self.assertTrue(command.is_file() and not command.is_symlink())
        self.assertEqual(snapshot(SKILL), before_source)

    def test_without_install_only_the_same_command_writes_archives_into_the_output(self):
        # Negative control: the same command line without --install-only changes the output directory.
        before_output = snapshot(self.output)
        done = run_installer('--install', 'codex', '--target-dir', str(self.project), '--output-dir', str(self.output))
        self.assertIn(done.returncode, (0, 1), done.stderr)
        self.assertNotEqual(snapshot(self.output), before_output)
        self.assertTrue(any(p.suffix == '.zip' for p in self.output.iterdir()))

    def test_existing_targets_are_never_replaced(self):
        # A link to this checkout is already correct; a link elsewhere, a directory and a file are conflicts.
        link_dir = self.project / '.claude/skills'
        link_dir.mkdir(parents=True)
        target = link_dir / 'pi-agent-test-env'
        other = self.temp / 'elsewhere'
        other.mkdir()
        cases = {
            'link to this checkout': lambda: target.symlink_to(SKILL),
            'link elsewhere': lambda: target.symlink_to(other),
            'directory': lambda: (target.mkdir(), (target / 'keep').write_text('kept')),
            'file': lambda: target.write_text('kept'),
        }
        for name, make in cases.items():
            with self.subTest(target=name):
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                elif target.is_symlink() or target.exists():
                    target.unlink()
                make()
                before = snapshot(self.project)
                done = self.install_only('claude')
                if name == 'link to this checkout':
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertIn('already-correct', done.stdout)
                else:
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn('"status": "conflict"', done.stdout)
                    self.assertEqual(snapshot(self.project), before)

    def test_a_missing_target_is_one_line_and_creates_nothing(self):
        absent = self.temp / 'absent'
        before = snapshot(self.temp)
        done = run_installer('--install', 'codex', '--install-only', '--target-dir', str(absent), '--output-dir', str(self.output))
        self.assertEqual(done.returncode, 1)
        self.assertNotIn('Traceback', done.stderr)
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
        self.assertEqual(snapshot(self.temp), before)

    def test_install_only_needs_an_explicit_target_outside_the_checkout(self):
        # Refused before anything is written: no target, the checkout root, the skill source, and a folder inside either.
        checkout = SKILL.parent
        before = snapshot(SKILL)
        for arguments in ([], ['--target-dir', str(checkout)], ['--target-dir', str(SKILL)],
                          ['--target-dir', str(SKILL / 'scripts')], ['--target-dir', str(checkout / 'tools')]):
            with self.subTest(arguments=arguments):
                done = run_installer('--install', 'claude', '--install-only', *arguments, '--output-dir', str(self.output))
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertNotIn('Traceback', done.stderr)
                wanted = 'requires --target-dir' if not arguments else 'refuses a target'
                self.assertIn(wanted, done.stderr)
        self.assertEqual(snapshot(SKILL), before)
        self.assertFalse((checkout / '.claude').exists())

    def test_an_archive_unpacked_directly_into_a_home_directory_can_install_into_it(self):
        # Only the package itself and, for this project's checkout, its parent are guarded: a home directory that
        # holds an unpacked archive is a valid target for a project below it.
        temporary = Path(tempfile.mkdtemp(prefix='pi-archive-home-'))
        self.addCleanup(shutil.rmtree, temporary, True)
        source = temporary / 'source' / 'pi-agent-test-env'
        shutil.copytree(SKILL, source, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        export_skill.update_manifest(source)
        archive = export_skill.build_universal_zip(source, temporary / 'pi-agent-test-env.zip')
        home = temporary / 'home'
        home.mkdir()
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(home)
        package = home / 'pi-agent-test-env'
        self.assertTrue((package / 'scripts/export_skill.py').is_file())
        project = home / 'projects' / 'app'
        project.mkdir(parents=True)
        done = run_installer('--install', 'codex', '--install-only', '--target-dir', str(project),
                             '--output-dir', str(self.output), script=package / 'scripts/export_skill.py')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((project / '.agents/skills/pi-agent-test-env').is_symlink())
        refused = run_installer('--install', 'codex', '--install-only', '--target-dir', str(package),
                                '--output-dir', str(self.output), script=package / 'scripts/export_skill.py')
        self.assertEqual(refused.returncode, 2)
        self.assertIn('refuses a target', refused.stderr)

    def test_install_only_needs_install(self):
        done = run_installer('--install-only')
        self.assertEqual(done.returncode, 2)
        self.assertIn('--install-only requires --install', done.stderr)


class PackageLinkTests(unittest.TestCase):
    def test_a_symbolic_link_in_the_package_is_one_line_not_a_traceback(self):
        # A copy of the exporter inside a temporary package with a link: the export refuses in one line.
        temporary = tempfile.TemporaryDirectory(prefix='pi-link-package-')
        self.addCleanup(temporary.cleanup)
        package = Path(temporary.name) / 'pi-agent-test-env'
        (package / 'scripts').mkdir(parents=True)
        shutil.copyfile(SCRIPT, package / 'scripts/export_skill.py')
        (package / 'SKILL.md').write_text('skill\n')
        (package / 'skill.json').write_text('{"name": "pi-agent-test-env", "version": "4.0.1"}\n')
        (package / 'link').symlink_to('/etc/hosts')
        output = Path(temporary.name) / 'out'
        for arguments in (['--manifest-only'], ['--output-dir', str(output)]):
            with self.subTest(arguments=arguments):
                done = run_installer(*arguments, script=package / 'scripts/export_skill.py')
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertNotIn('Traceback', done.stderr)
                self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
                self.assertIn('symlink', done.stderr)
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
