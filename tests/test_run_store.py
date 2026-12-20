"""The tree functions of the run store: size, and removal that never follows a link.

Only temporary directories are used. Every removal test builds a trap (a link, a hard link or a swapped name)
that points at a directory outside the tree, and checks that the outside is unchanged afterwards.
"""
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import run_store

AS_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0


def blocks(path):
    info = os.lstat(path)
    return info.st_blocks * 512


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.outside = self.top / 'outside'
        (self.outside / 'deep').mkdir(parents=True)
        (self.outside / 'deep' / 'precious').write_text('mine')
        self.tree = self.top / 'tree'
        self.tree.mkdir()

    def outside_intact(self):
        self.assertEqual((self.outside / 'deep' / 'precious').read_text(), 'mine')
        self.assertEqual(sorted(path.name for path in self.outside.rglob('*')), ['deep', 'precious'])


class SizeTests(Case):
    def test_disk_bytes_is_the_blocks_of_every_entry_without_following_links(self):
        (self.tree / 'a').mkdir()
        (self.tree / 'a' / 'big').write_bytes(b'x' * 100_000)
        (self.tree / 'small').write_text('x')
        os.symlink(self.outside, self.tree / 'link-to-dir')
        os.symlink(self.outside / 'deep' / 'precious', self.tree / 'link-to-file')
        expected = sum(blocks(path) for path in (self.tree, self.tree / 'a', self.tree / 'a' / 'big', self.tree / 'small',
                                                 self.tree / 'link-to-dir', self.tree / 'link-to-file'))
        self.assertEqual(run_store.disk_bytes(self.tree), expected)
        self.assertGreaterEqual(run_store.disk_bytes(self.tree), 100_000)

    def test_a_file_with_two_names_counts_once(self):
        (self.tree / 'one').write_bytes(b'x' * 50_000)
        alone = run_store.disk_bytes(self.tree)
        os.link(self.tree / 'one', self.tree / 'two')
        self.assertEqual(run_store.disk_bytes(self.tree), alone)

    def test_the_path_itself_must_not_be_a_link(self):
        os.symlink(self.outside, self.top / 'alias')
        with self.assertRaises(OSError):
            run_store.disk_bytes(self.top / 'alias')

    def test_a_directory_that_cannot_be_opened_is_counted_and_a_strict_walk_refuses_it_without_repair(self):
        (self.tree / 'locked').mkdir()
        (self.tree / 'locked' / 'inner').write_text('x')
        os.chmod(self.tree / 'locked', 0)
        self.addCleanup(os.chmod, self.tree / 'locked', 0o700)
        fd = os.open(self.tree, run_store.OPEN_DIR)
        try:
            quiet = run_store.walk(fd)
            self.assertEqual(quiet['unreadable'], 0 if AS_ROOT else 1)
            if not AS_ROOT:
                with self.assertRaises(run_store.StoreError) as raised:
                    run_store.walk(fd, strict=True)
                self.assertEqual(raised.exception.reason, 'unreadable')
            self.assertEqual(stat.S_IMODE(os.lstat(self.tree / 'locked').st_mode), 0,
                             'neither a measuring nor a strict walk changes a mode')
        finally:
            os.close(fd)

    def test_a_tree_deeper_than_the_limit_is_refused(self):
        fd = os.open(self.tree, run_store.OPEN_DIR)
        try:
            for _ in range(run_store.MAX_DEPTH + 3):
                os.mkdir('d', dir_fd=fd)
                child = os.open('d', run_store.OPEN_DIR, dir_fd=fd)
                os.close(fd)
                fd = child
        finally:
            os.close(fd)
        with self.assertRaises(run_store.StoreError) as raised:
            run_store.disk_bytes(self.tree)
        self.assertEqual(raised.exception.reason, 'too-deep')


class RemovalTests(Case):
    def test_a_tree_with_links_of_every_kind_is_removed_and_the_outside_is_not_touched(self):
        (self.tree / 'a' / 'b').mkdir(parents=True)
        (self.tree / 'a' / 'b' / 'file').write_text('x')
        os.symlink(self.outside, self.tree / 'a' / 'dir-link')
        os.symlink(self.outside / 'deep' / 'precious', self.tree / 'file-link')
        os.symlink('..', self.tree / 'a' / 'up')
        os.symlink('does-not-exist', self.tree / 'broken')
        os.link(self.outside / 'deep' / 'precious', self.tree / 'a' / 'hard')
        os.mkfifo(self.tree / 'pipe')
        self.assertTrue(run_store.remove_below(self.top, 'tree'))
        self.assertFalse(self.tree.exists())
        self.outside_intact()

    def test_a_link_given_as_the_name_is_removed_as_a_link(self):
        os.symlink(self.outside, self.top / 'alias')
        self.assertTrue(run_store.remove_below(self.top, 'alias'))
        self.assertFalse((self.top / 'alias').exists() or (self.top / 'alias').is_symlink())
        self.outside_intact()

    def test_a_missing_name_is_reported_not_raised(self):
        self.assertFalse(run_store.remove_below(self.top, 'nothing'))

    def test_a_directory_of_ours_without_access_is_repaired_and_removed(self):
        for name, mode in (('closed', 0), ('readonly', 0o500), ('noexec', 0o600)):
            (self.tree / name).mkdir()
            (self.tree / name / 'x').write_text('x')
            os.chmod(self.tree / name, mode)
        self.assertTrue(run_store.remove_below(self.top, 'tree'))
        self.assertFalse(self.tree.exists())

    def test_a_directory_that_becomes_a_link_while_it_is_read_is_not_followed(self):
        (self.tree / 'sub').mkdir()
        (self.tree / 'sub' / 'x').write_text('x')
        real = run_store._entries

        def swapping(fd, repair=False):
            rows = real(fd, repair)
            if any(name == 'sub' for name, _ in rows) and (self.tree / 'sub').is_dir() and not (self.tree / 'sub').is_symlink():
                (self.tree / 'sub' / 'x').unlink()
                (self.tree / 'sub').rmdir()
                os.symlink(self.outside, self.tree / 'sub')
            return rows
        with mock.patch.object(run_store, '_entries', side_effect=swapping):
            with self.assertRaises(run_store.StoreError) as raised:
                run_store.remove_below(self.top, 'tree')
        self.assertEqual(raised.exception.reason, 'changed')
        self.outside_intact()

    def test_a_directory_replaced_by_another_directory_while_it_is_read_is_refused(self):
        (self.tree / 'sub').mkdir()
        real = run_store._entries

        def swapping(fd, repair=False):
            rows = real(fd, repair)
            if any(name == 'sub' for name, _ in rows) and not (self.top / 'moved').exists():
                (self.tree / 'sub').rename(self.top / 'moved')
                (self.tree / 'sub').mkdir()
            return rows
        with mock.patch.object(run_store, '_entries', side_effect=swapping):
            with self.assertRaises(run_store.StoreError) as raised:
                run_store.remove_below(self.top, 'tree')
        self.assertEqual(raised.exception.reason, 'changed')

    def test_a_directory_on_another_device_is_not_entered(self):
        (self.tree / 'mount').mkdir()
        (self.tree / 'mount' / 'x').write_text('x')
        real = run_store._entries

        def foreign(fd, repair=False):
            return [(name, mock.Mock(st_mode=info.st_mode, st_dev=info.st_dev + 1, st_ino=info.st_ino, st_nlink=1,
                                     st_blocks=0, st_size=0)) if name == 'mount' else (name, info)
                    for name, info in real(fd, repair)]
        with mock.patch.object(run_store, '_entries', side_effect=foreign):
            with self.assertRaises(run_store.StoreError) as raised:
                run_store.remove_below(self.top, 'tree')
        self.assertEqual(raised.exception.reason, 'other-device')
        self.assertEqual((self.tree / 'mount' / 'x').read_text(), 'x')

    def test_a_failure_to_remove_is_an_error_not_silence(self):
        (self.tree / 'file').write_text('x')
        with mock.patch.object(run_store.os, 'unlink', side_effect=OSError(5, 'io')):
            with self.assertRaises(OSError):
                run_store.remove_below(self.top, 'tree')
        self.assertTrue((self.tree / 'file').exists())


if __name__ == '__main__':
    unittest.main()
