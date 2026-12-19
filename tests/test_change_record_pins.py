"""Values of tree_hashes recorded at the v4.11.0 tag, and the unreadable-file record through a whole run."""
import os
import pathlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab
from test_change_inventory import observe

# Recorded from tree_hashes at the v4.11.0 tag for the trees that build_tree and build_excluded make.
EXCLUDED_DEFAULT = {
    '.env': '0644:b77349bf1fa9b26d45d545d7d64dad96737e9cfbb3cbb5f5d10fb77b0fcc44ad',
    'k.key': '0644:2c70e12b7a0646f92279f427c7b38e7334d8e5389cff167a1dc30e73f826b683',
    'src/m.py': '0644:62c66a7a5dd70c3146618063c344e531e6d4b59e379808443ce962b3abd63c5a',
}
EXCLUDED_IGNORED = {
    '.DS_Store': '0644:f9c7af7ebcbf098b9f5f37361d1b168bb2e5b98d930ceef0f055377a8c94db61',
    '.env': '0644:b77349bf1fa9b26d45d545d7d64dad96737e9cfbb3cbb5f5d10fb77b0fcc44ad',
    '.git/HEAD': '0644:3ff6c05723bb069d19953340320fa9512f0be584742703e60226ded28bb43861',
    '.npmrc': '0644:7581e0d493f6ab3fc525c4dce2a5f835c0399ebb3207d49e609cbccb2d902a42',
    'k.key': '0644:2c70e12b7a0646f92279f427c7b38e7334d8e5389cff167a1dc30e73f826b683',
    'node_modules/p/i.js': '0644:16cedf80ade01c62bdd1ae931d0492330c0b62bf294c08c095ce2fab21a9298d',
    'src/__pycache__/m.pyc': '0644:5c85d85c5badfbd1b9a0c917cdde5ca8b3bdb98f62aeae711279a6562e6fd9f6',
    'src/m.py': '0644:62c66a7a5dd70c3146618063c344e531e6d4b59e379808443ce962b3abd63c5a',
}


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)


def build_excluded(root):
    """Excluded names at several depths, secret-pattern names, and one ordinary file."""
    write(root / 'node_modules' / 'p' / 'i.js', b'js')
    write(root / '.git' / 'HEAD', b'ref')
    write(root / '.npmrc', b'rc')
    write(root / '.env', b'env')
    write(root / 'k.key', b'key')
    write(root / 'src' / '__pycache__' / 'm.pyc', b'pyc')
    write(root / 'src' / 'm.py', b'm')
    write(root / '.DS_Store', b'ds')


class TreeHashPins(unittest.TestCase):
    def test_excluded_names_are_skipped_and_secret_patterns_are_not(self):
        with tempfile.TemporaryDirectory() as td:
            build_excluded(Path(td))
            self.assertEqual(lab.tree_hashes(Path(td)), EXCLUDED_DEFAULT)
            self.assertEqual(lab.tree_hashes(Path(td), omitted=[]), EXCLUDED_DEFAULT)

    def test_including_ignored_names_adds_exactly_the_excluded_paths(self):
        with tempfile.TemporaryDirectory() as td:
            build_excluded(Path(td))
            self.assertEqual(lab.tree_hashes(Path(td), include_ignored=True), EXCLUDED_IGNORED)

    def test_a_single_file_a_single_link_and_a_missing_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write(root / 'f.txt', b'file\n', 0o640)
            os.symlink('f.txt', root / 'ln')
            self.assertEqual(lab.tree_hashes(root / 'f.txt'), {'.': '0640:8b911a8716b94442f9ca3dff20584048536e4c2f47b8b5bb9096cbd43c3432d5'})
            self.assertEqual(lab.tree_hashes(root / 'ln'), {'.': 'symlink:f.txt'})
            self.assertEqual(lab.tree_hashes(root / 'nothing'), {})


class UnreadableFileThroughARun(unittest.TestCase):
    """A path that cannot be read is listed and never blocks the run, for a runner with or without privileges."""

    def test_the_run_passes_and_lists_the_path(self):
        real = pathlib.Path.open

        def opener(self, mode='r', *args, **kw):
            if self.name == 'locked.txt' and 'b' in mode:
                raise PermissionError(13, 'Permission denied', str(self))
            return real(self, mode, *args, **kw)

        def mutate(ws):
            (ws / 'locked.txt').write_text('synthetic')
            (ws / 'fine.txt').write_text('synthetic')
        with mock.patch.object(pathlib.Path, 'open', opener):
            out = observe(mutate)
        self.assertEqual((out['code'], out['result']['status']), (0, 'PASS'))
        self.assertIn('check-1-oracle', out['stages'])
        self.assertEqual(sorted(out['changes']), ['fine.txt'])
        omitted = [{'path': 'locked.txt', 'rule': 'unreadable:PermissionError', 'kind': 'file'}]
        self.assertEqual(out['result']['changes']['omitted'], omitted)
        self.assertEqual(out['summary']['changes']['omitted'], omitted)
        self.assertEqual(out['result']['changes']['added'], 1)
        self.assertIn('omitted 1: locked.txt (unreadable:PermissionError)', out['stderr'])


if __name__ == '__main__':
    unittest.main()
