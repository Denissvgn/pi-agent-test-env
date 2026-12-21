"""A release build from an extracted tree without Git refuses a missing or altered locked validator input, and names it."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / 'tools'))
import build_release


class ExtractedValidatorInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'extracted'
        # A copy of this tree without its Git directory; the checkout itself is only read.
        shutil.copytree(REPOSITORY, self.root, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        self.assertFalse((self.root / '.git').exists())
        lock = json.loads((self.root / 'tools/validation/toolchain.lock.json').read_text())
        self.locked = lock['files'][0]['path']
        self.target = self.root / 'tools/validation' / self.locked

    def test_intact_extracted_tree_builds_its_source_list(self):
        files = build_release.source_files(self.root)
        self.assertIn(self.target, files)

    def test_missing_locked_input_is_refused_and_named(self):
        self.target.unlink()
        with self.assertRaises(ValueError) as refusal:
            build_release.source_files(self.root)
        self.assertIn(self.locked, str(refusal.exception))

    def test_altered_locked_input_is_refused_and_named(self):
        with self.target.open('ab') as stream:
            stream.write(b'altered')
        with self.assertRaises(ValueError) as refusal:
            build_release.source_files(self.root)
        self.assertIn(self.locked, str(refusal.exception))


if __name__ == '__main__':
    unittest.main()
