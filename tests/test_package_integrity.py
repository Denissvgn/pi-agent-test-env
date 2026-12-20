"""package_integrity.check: what an installed package differs in, and what is never reported or followed.

The manifests are written by the exporter's own functions and the archives by its own builder, so a change
of the release format is seen here. A small package is used for the rules; one test uses an archive of the
real skill directory.
"""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skill'
sys.path.insert(0, str(SKILL / 'scripts'))
import export_skill  # noqa: E402
import package_integrity  # noqa: E402


def make_package(base: Path) -> Path:
    """A small package with a manifest written by the exporter; returns its root."""
    package = base / 'pi-agent-test-env'
    (package / 'scripts').mkdir(parents=True)
    (package / 'references').mkdir()
    (package / 'SKILL.md').write_text('skill\n')
    (package / 'skill.json').write_text('{"name": "pi-agent-test-env", "version": "4.0.1"}\n')
    (package / 'scripts/tool.py').write_text('print("tool")\n')
    (package / 'references/a.md').write_text('reference\n')
    export_skill.update_manifest(package)
    return package


def digest_line(path: Path, relative: str) -> str:
    return f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {relative}\n'


class PackageIntegrityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-package-integrity-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.package = make_package(self.base)

    def test_pristine_package_matches_its_manifest(self):
        result = package_integrity.check(self.package)
        self.assertEqual((result['state'], result['problems'], result['files']), ('package', [], 4))

    def test_one_changed_byte_names_the_file(self):
        # AC2 at the level of the check: a single byte of a script is named.
        script = self.package / 'scripts/tool.py'
        script.write_bytes(script.read_bytes().replace(b'tool', b'toor', 1))
        result = package_integrity.check(self.package)
        self.assertEqual(result['problems'], [('changed', 'scripts/tool.py')])
        self.assertIn('scripts/tool.py', package_integrity.describe(result))

    def test_a_missing_file_is_reported(self):
        (self.package / 'references/a.md').unlink()
        result = package_integrity.check(self.package)
        self.assertEqual(result['problems'], [('missing', 'references/a.md')])

    def test_a_directory_where_a_file_belongs_is_a_change(self):
        (self.package / 'scripts/tool.py').rename(self.base / 'tool.py.bak')
        (self.package / 'scripts/tool.py').mkdir()
        self.assertEqual(package_integrity.check(self.package)['problems'], [('changed', 'scripts/tool.py')])

    def test_a_file_where_a_directory_belongs_is_missing(self):
        shutil.rmtree(self.package / 'references')
        (self.package / 'references').write_text('a file, not a directory\n')
        self.assertEqual(package_integrity.check(self.package)['problems'],
                         [('extra', 'references'), ('missing', 'references/a.md')])

    def test_extra_files_are_reported_but_build_residue_is_not(self):
        (self.package / 'notes.txt').write_text('mine\n')
        (self.package / 'scripts/__pycache__').mkdir()
        (self.package / 'scripts/__pycache__/tool.cpython-312.pyc').write_bytes(b'bytecode')
        (self.package / 'scripts/tool.pyc').write_bytes(b'bytecode')
        (self.package / 'scripts/__pycache__/leftover.tmp').write_bytes(b'not bytecode')
        (self.package / '.DS_Store').write_bytes(b'junk')
        result = package_integrity.check(self.package)
        self.assertEqual(result['problems'], [('extra', 'notes.txt')])

    def test_permission_bits_are_not_compared(self):
        script = self.package / 'scripts/tool.py'
        for mode in (0o600, 0o777, 0o444):
            with self.subTest(mode=oct(mode)):
                os.chmod(script, mode)
                self.assertEqual(package_integrity.check(self.package)['problems'], [])
        os.chmod(script, 0o644)

    def test_a_link_inside_the_package_is_reported_and_its_target_is_not_read(self):
        outside = self.base / 'outside.txt'
        outside.write_text('not part of the package\n')
        (self.package / 'SKILL.md').unlink()
        (self.package / 'SKILL.md').symlink_to(outside)
        (self.package / 'linked-dir').symlink_to(self.base)
        result = package_integrity.check(self.package)
        self.assertIn(('link', 'SKILL.md'), result['problems'])
        self.assertIn(('link', 'linked-dir'), result['problems'])
        self.assertNotIn(('changed', 'SKILL.md'), result['problems'])

    def test_a_link_in_a_parent_directory_is_not_followed(self):
        other = self.base / 'other'
        (other / 'scripts').mkdir(parents=True)
        (other / 'scripts/tool.py').write_text('print("tool")\n')
        shutil.rmtree(self.package / 'scripts')
        (self.package / 'scripts').symlink_to(other / 'scripts')
        result = package_integrity.check(self.package)
        self.assertIn(('link', 'scripts/tool.py'), result['problems'])
        self.assertNotIn(('changed', 'scripts/tool.py'), result['problems'])

    def test_refused_manifest_paths_are_named_and_never_opened(self):
        # The manifest is data: an absolute path and `..` are refused. Negative control: without the rule
        # the same lines are opened and reported as missing.
        manifest = self.package / 'MANIFEST.sha256'
        digest = 'a' * 64
        manifest.write_text(manifest.read_text() + f'{digest}  ../outside.txt\n{digest}  /etc/hosts\n'
                            f'{digest}  scripts/../../outside.txt\n')
        result = package_integrity.check(self.package)
        refused = sorted(path for kind, path in result['problems'] if kind == 'refused')
        self.assertEqual(refused, ['../outside.txt', '/etc/hosts', 'scripts/../../outside.txt'])
        self.assertFalse(any(kind in ('missing', 'changed') and path.endswith('outside.txt') for kind, path in result['problems']))

    def test_a_damaged_or_missing_manifest_has_its_own_state(self):
        manifest = self.package / 'MANIFEST.sha256'
        good = manifest.read_bytes()
        cases = {
            'damaged-manifest': b'this is not a digest line\n',
            'damaged-manifest-utf8': b'\xff\xfe' + good,
            'damaged-manifest-empty': b'',
        }
        for state, data in cases.items():
            with self.subTest(state=state):
                manifest.write_bytes(data)
                self.assertEqual(package_integrity.check(self.package)['state'], 'damaged-manifest')
        manifest.unlink()
        self.assertEqual(package_integrity.check(self.package)['state'], 'no-manifest')
        manifest.symlink_to(self.base / 'elsewhere')
        self.assertEqual(package_integrity.check(self.package)['state'], 'damaged-manifest')

    def test_a_manifest_without_its_last_newline_is_read(self):
        manifest = self.package / 'MANIFEST.sha256'
        manifest.write_text(manifest.read_text().rstrip('\n'))
        self.assertEqual(package_integrity.check(self.package)['problems'], [])

    def checkout(self, name, git='directory'):
        """A repository holding skill/ (named as the project names it), with .git as a directory or a worktree file."""
        repository = self.base / name
        package = repository / 'skill'
        (repository / 'tools').mkdir(parents=True)
        (repository / 'tools/check_package.py').write_text('# project tool\n')
        package.mkdir()
        shutil.copytree(self.package, package, dirs_exist_ok=True)
        if git == 'directory':
            (repository / '.git').mkdir()
        elif git == 'worktree':
            (repository / '.git').write_text('gitdir: /elsewhere/.git/worktrees/skill\n')
        (package / 'scripts/tool.py').write_text('changed\n')
        return package

    def test_this_projects_checkout_is_not_compared(self):
        for git in ('directory', 'worktree'):
            with self.subTest(git=git):
                package = self.checkout('checkout-' + git, git)
                result = package_integrity.check(package)
                self.assertEqual((result['state'], result['problems']), ('development-checkout', []))
                shutil.rmtree(package.parent)

    def test_a_users_own_repository_holding_a_skill_copy_is_compared(self):
        # A dotfiles or project repository: .git and skill/, but no tools/check_package.py beside it.
        package = self.checkout('dotfiles')
        shutil.rmtree(package.parent / 'tools')
        result = package_integrity.check(package)
        self.assertEqual(result['state'], 'package')
        self.assertEqual(result['problems'], [('changed', 'scripts/tool.py')])

    def test_a_copy_of_the_checkout_without_git_is_compared(self):
        package = self.checkout('copy', git='none')
        result = package_integrity.check(package)
        self.assertEqual(result['state'], 'package')
        self.assertEqual(result['problems'], [('changed', 'scripts/tool.py')])

    def test_a_directory_with_another_name_is_compared_even_beside_git(self):
        package = self.checkout('renamed')
        renamed = package.parent / 'skills-copy'
        package.rename(renamed)
        result = package_integrity.check(renamed)
        self.assertEqual(result['state'], 'package')

    def test_a_read_only_package_is_checked_and_nothing_is_written(self):
        before = _tree(self.package)
        for directory, dirnames, filenames in os.walk(self.package):
            for name in dirnames + filenames:
                path = Path(directory) / name
                os.chmod(path, stat.S_IMODE(path.lstat().st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            os.chmod(directory, stat.S_IMODE(os.lstat(directory).st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        try:
            self.assertEqual(package_integrity.check(self.package)['problems'], [])
        finally:
            for directory, dirnames, filenames in os.walk(self.package):
                os.chmod(directory, 0o755)
                for name in dirnames + filenames:
                    os.chmod(Path(directory) / name, 0o644 if not (Path(directory) / name).is_dir() else 0o755)
        self.assertEqual(_tree(self.package), before)

    def test_an_extra_name_differing_only_in_case_is_reported_only_where_names_are_case_sensitive(self):
        # Asked of the file system: where it ignores case, SKILL.md and skill.md are one file, so the
        # renamed copy is the same file and reports nothing; where it does not, both names are reported.
        (self.base / 'CaseProbe').write_text('x')
        insensitive = (self.base / 'caseprobe').exists()
        (self.package / 'SKILL.md').rename(self.package / 'skill.md')
        result = package_integrity.check(self.package)
        if insensitive:
            self.assertEqual(result['problems'], [])
        else:
            self.assertEqual(result['problems'], [('extra', 'skill.md'), ('missing', 'SKILL.md')])

    def test_the_case_decision_is_taken_from_the_file_system(self):
        (self.base / 'CaseProbe').write_text('x')
        expected = (self.base / 'caseprobe').exists()
        self.assertIs(package_integrity.case_insensitive(self.package, ['SKILL.md', 'skill.json']), expected)


class ArchiveTests(unittest.TestCase):
    def test_an_extracted_release_archive_of_the_real_skill_matches_its_manifest(self):
        # AC2 at the level of the check: an archive built by the exporter, extracted, passes.
        temporary = tempfile.TemporaryDirectory(prefix='pi-archive-integrity-')
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        # As the release does: the manifest is regenerated for the tree that is archived, never the checkout's.
        source = base / 'source' / 'pi-agent-test-env'
        shutil.copytree(SKILL, source, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        export_skill.update_manifest(source)
        archive = export_skill.build_universal_zip(source, base / 'pi-agent-test-env.zip')
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(base / 'extracted')
        package = base / 'extracted' / 'pi-agent-test-env'
        result = package_integrity.check(package)
        self.assertEqual((result['state'], result['problems']), ('package', []))
        script = package / 'scripts/pi_lab.py'
        script.write_bytes(script.read_bytes()[:-1] + bytes([script.read_bytes()[-1] ^ 1]))
        self.assertEqual(package_integrity.check(package)['problems'], [('changed', 'scripts/pi_lab.py')])


def _tree(root: Path) -> dict:
    found = {}
    for directory, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(directory) / name
            status = os.lstat(path)
            content = None if path.is_dir() or path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest()
            found[str(path.relative_to(root))] = (stat.S_IFMT(status.st_mode), status.st_size, status.st_mtime_ns, content)
    return found


if __name__ == '__main__':
    unittest.main()
