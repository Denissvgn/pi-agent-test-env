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


def run_installer(*arguments, script, cwd=None):
    """The exporter of `script`: always a copy made by a test, never the repository around these tests (which may be an
    export without .git, and which the installer must not be started in)."""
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
        self.base = self.checkout_copy('base')  # the source of every test that does not need a second one

    def install_only(self, harness):
        return self.install_from(self.base, harness, self.project)

    def plain_install(self, harness='codex', target=None, *extra, root=None):
        return run_installer('--install', harness, '--target-dir', str(target or self.project), '--output-dir', str(self.output),
                             *extra, script=(root or self.base) / 'skill/scripts/export_skill.py')

    def checkout_copy(self, name='checkout') -> Path:
        """A copy shaped like this project's checkout (skill/, .git, tools/check_package.py), with a STALE manifest:
        a package file changed after the manifest was written, so that any call of update_manifest changes the source."""
        root = self.temp / name
        shutil.copytree(SKILL, root / 'skill', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        (root / '.git').mkdir()
        (root / 'tools').mkdir()
        (root / 'tools/check_package.py').write_text('')
        stale = root / 'skill/references/HARNESSES.md'
        stale.write_bytes(stale.read_bytes() + b'\nchanged after the manifest was written\n')
        self.assertTrue(export_skill.is_checkout(root / 'skill'))
        return root

    def install_from(self, root: Path, harness: str, target: Path):
        return run_installer('--install', harness, '--install-only', '--target-dir', str(target), '--output-dir', str(self.output),
                             script=root / 'skill/scripts/export_skill.py')

    def test_creates_the_link_and_leaves_source_and_output_byte_identical(self):
        # AC1: --install claude --install-only into a temporary project, from a checkout whose manifest is stale.
        root = self.checkout_copy()
        before_source, before_output, before_root = snapshot(root / 'skill'), snapshot(self.output), snapshot(root)
        done = self.install_from(root, 'claude', self.project)
        self.assertEqual(done.returncode, 0, done.stderr)
        link = self.project / '.claude/skills/pi-agent-test-env'
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (root / 'skill').resolve())
        self.assertEqual(snapshot(root / 'skill'), before_source, 'the manifest is not regenerated')
        self.assertEqual(snapshot(root), before_root)
        self.assertEqual(snapshot(self.output), before_output)

    def test_without_install_only_the_stale_manifest_is_regenerated(self):
        # Control for the stale manifest: the plain installer does rewrite it, so the test above can notice a call.
        root = self.checkout_copy()
        manifest = root / 'skill/MANIFEST.sha256'
        before = manifest.read_bytes()
        done = self.plain_install(root=root)
        self.assertIn(done.returncode, (0, 1), done.stderr)
        self.assertNotEqual(manifest.read_bytes(), before)

    def test_every_harness_is_installed_without_writing_the_package_or_archives(self):
        for harness in ('codex', 'antigravity', 'all'):
            with self.subTest(harness=harness):
                shutil.rmtree(self.project)
                self.project.mkdir()
                before_source, before_output = snapshot(self.base / 'skill'), snapshot(self.output)
                done = self.install_only(harness)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(snapshot(self.base / 'skill'), before_source)
                self.assertEqual(snapshot(self.output), before_output)
                self.assertEqual(sorted(p.name for p in self.output.iterdir()), [])

    def test_the_claude_command_file_is_written_into_the_target_only(self):
        # The claude harness also needs its command file; it is written next to the link, in the target project.
        before_source = snapshot(self.base / 'skill')
        self.assertEqual(self.install_only('claude').returncode, 0)
        command = self.project / '.claude/commands/pi-agent-test-env.md'
        self.assertTrue(command.is_file() and not command.is_symlink())
        self.assertEqual(snapshot(self.base / 'skill'), before_source)

    def test_without_install_only_the_same_command_writes_archives_into_the_output(self):
        # Negative control: the same command line without --install-only changes the output directory.
        before_output = snapshot(self.output)
        done = self.plain_install()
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
            'link to this checkout': lambda: target.symlink_to(self.base / 'skill'),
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
        done = self.install_from(self.base, 'codex', absent)
        self.assertEqual(done.returncode, 1)
        self.assertNotIn('Traceback', done.stderr)
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
        self.assertEqual(snapshot(self.temp), before)

    def test_install_only_needs_an_explicit_target_outside_the_checkout(self):
        # Refused before anything is written: no target, the checkout root, the skill source, and a folder inside either.
        checkout, skill = self.base, self.base / 'skill'
        before = snapshot(checkout)
        for arguments in ([], ['--target-dir', str(checkout)], ['--target-dir', str(skill)],
                          ['--target-dir', str(skill / 'scripts')], ['--target-dir', str(checkout / 'tools')]):
            with self.subTest(arguments=arguments):
                done = run_installer('--install', 'claude', '--install-only', *arguments, '--output-dir', str(self.output),
                                     script=skill / 'scripts/export_skill.py')
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertNotIn('Traceback', done.stderr)
                wanted = 'requires --target-dir' if not arguments else 'refuses a target'
                self.assertIn(wanted, done.stderr)
        self.assertEqual(snapshot(checkout), before)
        self.assertFalse((checkout / '.claude').exists())

    def refused(self, root: Path, target) -> None:
        before = snapshot(root)
        done = self.install_from(root, 'codex', Path(target))
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('refuses a target', done.stderr)
        self.assertEqual(snapshot(root), before)
        self.assertFalse((root / '.agents').exists() or (root / 'skill/.agents').exists())

    def test_targets_are_compared_by_identity_not_by_spelling(self):
        # Links and `..` lead into the checkout or the package; each is refused, and the project below an outside link is not.
        root = self.checkout_copy()
        link = self.temp / 'link-to-checkout'
        link.symlink_to(root)
        package_link = self.temp / 'link-to-package'
        package_link.symlink_to(root / 'skill')
        for name, target in {'link to the checkout': link, 'folder below a link to the checkout': link / 'tools',
                             'link to the package': package_link, 'folder below a link to the package': package_link / 'scripts',
                             'dots into the checkout': root / 'tools' / '..',
                             'dots into the package': root / 'skill' / 'scripts' / '..' / 'references',
                             'not yet existing folder in the package': root / 'skill' / 'new-project'}.items():
            with self.subTest(target=name):
                self.refused(root, target)
        outside = self.temp / 'outside'
        outside.mkdir()
        (self.temp / 'link-outside').symlink_to(outside)
        done = self.install_from(root, 'codex', self.temp / 'link-outside')
        self.assertEqual(done.returncode, 0, done.stderr)  # control: a link to somewhere else is a valid project

    def test_another_letter_case_of_the_checkout_or_the_package_is_refused(self):
        root = self.checkout_copy('checkout')
        alias = self.temp / 'CHECKOUT'
        if not (alias.exists() and os.path.samefile(alias, root)):
            self.skipTest('this file system tells letter cases apart: there is no alias to refuse')
        for name, target in {'the checkout': alias, 'a folder in the checkout': alias / 'tools',
                             'the package': alias / 'SKILL', 'a folder in the package': alias / 'SKILL' / 'scripts',
                             'a new folder in the package': alias / 'SKILL' / 'new-project'}.items():
            with self.subTest(target=name):
                self.refused(root, target)

    def test_a_target_that_cannot_be_examined_is_one_error_line_and_writes_nothing(self):
        # Below an unreadable folder, and through a link loop: no traceback, nothing created.
        root = self.checkout_copy()
        loop_a, loop_b = self.temp / 'loop-a', self.temp / 'loop-b'
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
        cases = {'link loop': loop_a / 'project'}
        locked = self.temp / 'locked'
        if os.geteuid() != 0:
            (locked / 'project').mkdir(parents=True)
            os.chmod(locked, 0)
            self.addCleanup(os.chmod, locked, 0o755)
            cases['unreadable folder'] = locked / 'project'
        for name, target in cases.items():
            with self.subTest(target=name):
                before = snapshot(root)
                done = self.install_from(root, 'codex', target)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertNotIn('Traceback', done.stderr)
                self.assertEqual(len([line for line in done.stderr.splitlines() if line.startswith('error:') or ': error:' in line]), 1, done.stderr)
                self.assertEqual(snapshot(root), before)

    def test_an_empty_target_dir_is_refused_with_install_only_and_means_the_current_directory_without_it(self):
        root = self.checkout_copy()
        done = run_installer('--install', 'codex', '--install-only', '--target-dir', '', '--output-dir', str(self.output),
                             script=root / 'skill/scripts/export_skill.py', cwd=self.project)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn('requires --target-dir', done.stderr)
        self.assertEqual(list(self.project.iterdir()), [])
        # As at the base, plain --install with an empty value is the current directory (not the parent of the package).
        plain = run_installer('--install', 'codex', '--target-dir', '', '--output-dir', str(self.output),
                              script=root / 'skill/scripts/export_skill.py', cwd=self.project)
        self.assertIn(plain.returncode, (0, 1), plain.stderr)
        self.assertTrue((self.project / '.agents/skills/pi-agent-test-env').is_symlink())
        self.assertFalse((root / '.agents').exists())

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
        done = run_installer('--install-only', script=self.base / 'skill/scripts/export_skill.py')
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
