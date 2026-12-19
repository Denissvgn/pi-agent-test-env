"""Release export guards and archive fixtures: dropped validator inputs, uncovered protected roots,
and the archive cases (disposable copy, executable mode, stale manifest, unset epoch)."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / 'tools'))
import build_release
import check_package

exporter = check_package.export_skill

# Written out here on purpose: a test that read the constant it checks would pass with the guard switched off.
PROTECTED = ('.agents', '.codex', 'plans', 'reports', 'development', 'dist', 'tools/release-hardening')


@unittest.skipUnless((REPOSITORY / '.git').exists(), 'extracted source has no Git index')
class ReleaseGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / 'source'
        subprocess.run(['git', 'clone', '--quiet', '--no-local', '--no-tags', '--depth=1',
                        str(REPOSITORY), str(self.repo)], check=True)
        self.output = self.root / 'release'

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo)

    def commit(self, *names):
        self.git('add', '-f', '--', *names)
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 '-c', 'commit.gpgSign=false', 'commit', '-qm', 'Update fixture')

    def drop_policy_line(self, line):
        path = self.repo / '.gitattributes'
        lines = path.read_text().splitlines()
        self.assertIn(line, lines)
        path.write_text('\n'.join(entry for entry in lines if entry != line) + '\n')

    def test_export_that_drops_a_locked_validator_input_fails_before_packaging(self):
        locked = 'tools/validation/vendor/wheelhouse/six-1.17.0-py2.py3-none-any.whl'
        self.assertTrue((self.repo / locked).is_file())
        with (self.repo / '.gitattributes').open('a') as stream:
            stream.write(f'\n/{locked} export-ignore\n')
        self.commit('.gitattributes')
        with mock.patch.object(build_release, 'package_inputs', side_effect=AssertionError('packaging started')):
            with self.assertRaises(ValueError) as refusal:
                build_release.build(self.output, self.repo, candidate=True)
        self.assertIn('six-1.17.0-py2.py3-none-any.whl', str(refusal.exception))
        self.assertFalse(self.output.exists())

    def test_protected_root_the_policy_does_not_cover_fails_the_build(self):
        self.assertEqual(sorted(build_release.PROTECTED_ROOTS), sorted(PROTECTED))
        for root in PROTECTED:
            with self.subTest(root=root):
                self.drop_policy_line(f'/{root} export-ignore')
                leak = f'{root}/note.md'
                (self.repo / leak).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / leak).write_text('private\n')
                self.commit('.gitattributes', leak)
                with self.assertRaises(ValueError) as refusal:
                    build_release.build(self.root / ('out-' + root.replace('/', '-')), self.repo, candidate=True)
                self.assertIn(leak, str(refusal.exception))
                self.assertIn('export policy', str(refusal.exception))
                self.git('reset', '-q', '--hard', 'HEAD~1')

    def test_protected_root_that_is_itself_a_tracked_file_fails_the_build_when_uncovered(self):
        for root in PROTECTED:
            with self.subTest(root=root):
                self.drop_policy_line(f'/{root} export-ignore')
                (self.repo / root).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / root).write_text('private\n')
                self.commit('.gitattributes', root)
                with self.assertRaises(ValueError) as refusal:
                    build_release.build(self.root / ('file-' + root.replace('/', '-')), self.repo, candidate=True)
                self.assertIn(root, str(refusal.exception))
                self.git('reset', '-q', '--hard', 'HEAD~1')

    def test_tracked_file_under_a_covered_protected_root_stays_out_of_the_archive(self):
        leak = 'plans/note.md'
        (self.repo / leak).parent.mkdir(exist_ok=True)
        (self.repo / leak).write_text('private\n')
        self.commit(leak)
        build_release.build(self.output, self.repo, candidate=True)
        with zipfile.ZipFile(next(self.output.glob('*-source-*.zip'))) as archive:
            self.assertFalse([name for name in archive.namelist() if '/plans/' in name])

    def test_newly_tracked_executable_keeps_its_mode_and_a_plain_file_does_not_gain_one(self):
        tool, plain = 'tools/new_tool.sh', 'tests/fixtures/new_plain.txt'
        (self.repo / tool).write_text('#!/bin/sh\n')
        (self.repo / plain).write_text('plain\n')
        (self.repo / tool).chmod(0o755)
        (self.repo / plain).chmod(0o664)
        self.commit(tool, plain)
        self.assertEqual(self.git('ls-files', '-s', tool).split()[0], b'100755')
        build_release.build(self.output, self.repo, candidate=True)
        with zipfile.ZipFile(next(self.output.glob('*-source-*.zip'))) as archive:
            modes = {i.filename: stat.S_IMODE(i.external_attr >> 16) for i in archive.infolist()}
        prefix = 'pi-agent-test-env-source/'
        self.assertEqual(modes[prefix + tool], 0o755)
        self.assertEqual(modes[prefix + plain], 0o644)

    def test_unset_epoch_records_the_zip_epoch_and_a_set_epoch_is_used(self):
        environment = {key: value for key, value in os.environ.items() if key != 'SOURCE_DATE_EPOCH'}
        with mock.patch.dict(os.environ, environment, clear=True):
            result = build_release.build(self.output, self.repo, candidate=True)
        self.assertEqual(result['source_date_epoch'], 315532800)
        with zipfile.ZipFile(next(self.output.glob('*-source-*.zip'))) as archive:
            self.assertEqual({i.date_time for i in archive.infolist()}, {(1980, 1, 1, 0, 0, 0)})
        with mock.patch.dict(os.environ, SOURCE_DATE_EPOCH='1700000000'):
            result = build_release.build(self.root / 'set', self.repo, candidate=True)
        self.assertEqual(result['source_date_epoch'], 1700000000)
        with zipfile.ZipFile(next((self.root / 'set').glob('*-source-*.zip'))) as archive:
            self.assertEqual({i.date_time for i in archive.infolist()}, {tuple(time.gmtime(1700000000)[:6])})


class DisposableDistributionTests(unittest.TestCase):
    def test_archives_of_a_resealed_copy_match_it_while_the_source_manifest_is_untouched(self):
        original = REPOSITORY / 'skill'
        before = (original / 'MANIFEST.sha256').read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / 'skill'
            shutil.copytree(original, source, symlinks=True)
            with (source / 'references/PROJECTS.md').open('a') as stream:
                stream.write('\nStale-manifest fixture line.\n')
            stale = (source / 'MANIFEST.sha256').read_bytes()
            exporter.update_manifest(source)
            sealed = (source / 'MANIFEST.sha256').read_bytes()
            self.assertNotEqual(stale, sealed)
            for name, prefix in exporter.archive_specs(source).items():
                destination = exporter.build_zip(source, root / name, prefix, claude_command=name.endswith('-claude.zip'))
                with zipfile.ZipFile(destination) as archive:
                    self.assertEqual(archive.read(f'{prefix}/MANIFEST.sha256'), sealed, name)
                    self.assertIn(b'Stale-manifest fixture line.', archive.read(f'{prefix}/references/PROJECTS.md'))
        self.assertEqual((original / 'MANIFEST.sha256').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
