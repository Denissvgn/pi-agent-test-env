"""The project copy while the project changes under it.

A hook runs a change at a defined step of the copy instead of racing it: after a directory was
listed, after an entry was inspected, after it was opened, after it was read, and for a directory
while its entries are copied. Whatever the change, nothing from outside the project reaches the copy,
and an entry that was swapped or vanished counts as changed during copy."""
import contextlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import pi_lab as lab
from test_snapshot_links_includes import SENTINEL, contents, listing, write

FILE_STEPS = ('listed', 'inspected', 'opened', 'read')
INSIDE = 'inside'.ljust(len(SENTINEL), '.')  # As long as the look-alikes outside: a copy of one would be whole.
DIRECTORY_STEPS = FILE_STEPS + ('walked',)


@contextlib.contextmanager
def at_step(step, name, action):
    """Run `action` once, right after the copy reached `step` for the entry `name`.

    listed: a directory listing that holds the name was read; inspected: the entry's metadata was read;
    opened: the entry was opened; read: its first bytes or its listing were read; walked: an entry below
    it was inspected. The copy sees the project's `os` through this hook; nothing else changes."""
    fired, opened = [], {}

    def once():
        if not fired:
            fired.append(step)
            action()

    def listdir(path='.'):
        names = os.listdir(path)
        if (step == 'listed' and name in names) or (step == 'read' and opened.get(path) == name):
            once()
        return names

    def lstat(path, *, dir_fd=None):
        info = os.lstat(path, dir_fd=dir_fd)
        if (step == 'inspected' and path == name) or (step == 'walked' and opened.get(dir_fd) == name):
            once()
        return info

    def open_(path, flags, mode=0o777, *, dir_fd=None):
        fd = os.open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is not None and path == name:
            opened[fd] = name
            if step == 'opened':
                once()
        return fd

    def read(fd, size):
        data = os.read(fd, size)
        if step == 'read' and opened.get(fd) == name:
            once()
        return data

    def close(fd):
        opened.pop(fd, None)
        os.close(fd)

    hooked = types.SimpleNamespace(**{key: getattr(os, key) for key in dir(os) if not key.startswith('__')})
    hooked.listdir, hooked.lstat, hooked.open, hooked.read, hooked.close = listdir, lstat, open_, read, close
    with mock.patch.object(lab, 'os', hooked):
        yield fired


class Tree:
    """A project with a file and a directory to change, and look-alikes of both outside the project."""

    def __init__(self, top):
        self.top, self.src = top, top / 'src'
        for name in ('ok.txt', 'a.txt', 'sub/a.txt', 'sub/deeper/b.txt'):
            write(self.src / name, INSIDE)
        write(top / 'outside.txt', SENTINEL)
        write(top / 'outside' / 'a.txt', SENTINEL)
        write(top / 'outside' / 'deeper' / 'b.txt', SENTINEL)

    def link_out(self, name):
        """Move the entry out of the project and put a link to its look-alike outside in its place."""
        os.rename(self.src / name, self.top / ('aside-' + name))
        os.symlink('../outside.txt' if name == 'a.txt' else '../outside', self.src / name)

    def remove(self, name):
        path = self.src / name
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()

    def copy(self, step, name, action, **options):
        report = {}
        with at_step(step, name, action) as fired:
            result = lab.snapshot(self.src, self.top / 'dst', [], 5, report=report, **options)
        return result, report, fired


class SwappedForALinkTests(unittest.TestCase):
    def check(self, name, steps):
        for step in steps:
            with self.subTest(entry=name, step=step), tempfile.TemporaryDirectory() as td:
                tree = Tree(Path(td))
                result, _, fired = tree.copy(step, name, lambda: tree.link_out(name))
                self.assertEqual(fired, [step], 'the swap did not happen')
                self.assertNotIn(SENTINEL.encode(), contents(tree.top / 'dst'))
                found = listing(tree.top / 'dst')
                self.assertFalse([path for path, kind in found.items() if kind.startswith('link')], found)
                self.assertFalse([path for path in found if path == name or path.startswith(name + '/')], found)
                self.assertEqual(found['ok.txt'], 'file')
                # Swapped before it was inspected, the entry simply is a link; afterwards it is a change.
                mark = '[symlink]' if step == 'listed' else '[changed during copy]'
                self.assertIn(f'{name} {mark}', result['skipped'])

    def test_a_directory_swapped_for_a_link_at_any_step_brings_nothing_from_outside(self):
        self.check('sub', DIRECTORY_STEPS)

    def test_a_file_swapped_for_a_link_at_any_step_brings_nothing_from_outside(self):
        self.check('a.txt', FILE_STEPS)

    def test_a_directory_swapped_while_a_score_copy_runs_brings_nothing_from_outside(self):
        for step in DIRECTORY_STEPS:
            with self.subTest(step=step), tempfile.TemporaryDirectory() as td:
                tree = Tree(Path(td))
                result, _, fired = tree.copy(step, 'sub', lambda: tree.link_out('sub'), score_copy=True)
                self.assertEqual(fired, [step])
                self.assertNotIn(SENTINEL.encode(), contents(tree.top / 'dst'))
                self.assertFalse([p for p in listing(tree.top / 'dst') if p.startswith('sub/')])


class VanishedTests(unittest.TestCase):
    def check(self, name, steps, change, **options):
        for step in steps:
            with self.subTest(entry=name, step=step, options=options), tempfile.TemporaryDirectory() as td:
                tree = Tree(Path(td))
                result, report, fired = tree.copy(step, name, lambda: change(tree), **options)
                self.assertEqual(fired, [step], 'the change did not happen')
                self.assertIn(f'{name} [changed during copy]', result['skipped'])
                self.assertNotIn(name, listing(tree.top / 'dst'))
                self.assertIn('changed during copy', lab.snapshot_line(report))
                self.assertEqual(listing(tree.top / 'dst')['ok.txt'], 'file')

    def test_a_directory_that_vanishes_at_any_step_is_a_change_not_an_error(self):
        for options in ({}, {'score_copy': True}):
            self.check('sub', DIRECTORY_STEPS, lambda tree: tree.remove('sub'), **options)

    def test_a_file_that_vanishes_at_any_step_is_a_change_not_an_error(self):
        for options in ({}, {'score_copy': True}):
            self.check('a.txt', FILE_STEPS, lambda tree: tree.remove('a.txt'), **options)

    def test_an_entry_that_becomes_another_kind_is_a_change(self):
        def to_file(tree):
            tree.remove('sub')
            write(tree.src / 'sub', 'now a file')

        def to_directory(tree):
            tree.remove('a.txt')
            write(tree.src / 'a.txt' / 'x', 'now a directory')
        self.check('sub', ('inspected',), to_file)
        self.check('a.txt', ('inspected',), to_directory)


class RewrittenFileTests(unittest.TestCase):
    def test_a_file_rewritten_while_it_is_copied_is_taken_back(self):
        with tempfile.TemporaryDirectory() as td:
            tree = Tree(Path(td))
            result, _, fired = tree.copy('read', 'a.txt', lambda: (tree.src / 'a.txt').write_text('second, longer'))
            self.assertEqual(fired, ['read'])
            self.assertNotIn('a.txt', listing(tree.top / 'dst'))
            self.assertIn('a.txt [changed during copy]', result['skipped'])

    def test_a_file_replaced_by_another_with_the_same_size_and_time_is_taken_back(self):
        def replace(tree):
            source = tree.src / 'a.txt'
            old = os.lstat(source)
            replacement = tree.src / 'swap.tmp'
            replacement.write_text(INSIDE.upper())              # Same length, other inode
            os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
            os.chmod(replacement, old.st_mode & 0o7777)
            os.replace(replacement, source)
        with tempfile.TemporaryDirectory() as td:
            tree = Tree(Path(td))
            result, _, fired = tree.copy('read', 'a.txt', lambda: replace(tree))
            self.assertEqual(fired, ['read'])
            self.assertNotIn('a.txt', listing(tree.top / 'dst'))
            self.assertIn('a.txt [changed during copy]', result['skipped'])


class ChangedLinkTests(unittest.TestCase):
    def tree(self, top):
        tree = Tree(top)
        os.symlink('ok.txt', tree.src / 'link')
        return tree

    def test_a_link_pointed_outside_before_it_is_read_is_refused(self):
        def repoint(tree):
            os.unlink(tree.src / 'link')
            os.symlink('../outside.txt', tree.src / 'link')
        with tempfile.TemporaryDirectory() as td:
            tree = self.tree(Path(td))
            result, _, fired = tree.copy('inspected', 'link', lambda: repoint(tree))
            self.assertEqual(fired, ['inspected'])
            self.assertNotIn('link', listing(tree.top / 'dst'))
            self.assertIn('link [symlink]', result['skipped'])

    def test_a_link_replaced_by_a_file_or_removed_before_it_is_read_is_a_change(self):
        def to_file(tree):
            os.unlink(tree.src / 'link')
            write(tree.src / 'link', 'now a file')
        for change in (to_file, lambda tree: os.unlink(tree.src / 'link')):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as td:
                tree = self.tree(Path(td))
                result, _, fired = tree.copy('inspected', 'link', lambda: change(tree))
                self.assertEqual(fired, ['inspected'])
                self.assertNotIn('link', listing(tree.top / 'dst'))
                self.assertIn('link [changed during copy]', result['skipped'])

    def test_an_unchanged_link_is_still_copied(self):
        with tempfile.TemporaryDirectory() as td:
            tree = self.tree(Path(td))
            lab.snapshot(tree.src, tree.top / 'dst', [], 5)
            self.assertEqual(listing(tree.top / 'dst')['link'], 'link -> ok.txt')


if __name__ == '__main__':
    unittest.main()
