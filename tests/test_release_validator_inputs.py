"""A release build from an extracted tree without Git refuses a missing or altered locked validator input, and names it."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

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

    def test_missing_input_is_refused_by_the_missing_check_for_every_locked_entry(self):
        # The integrity check of the lock refuses a missing file first; here it is replaced by a reader of the lock, so
        # only the check of the build's own source list can refuse, and it must name each locked entry that is missing.
        def read_only(validation):
            return json.loads((validation / 'toolchain.lock.json').read_text())
        lock = json.loads((self.root / 'tools/validation/toolchain.lock.json').read_text())
        for item in lock['files']:
            path = self.root / 'tools/validation' / item['path']
            saved = path.read_bytes()
            path.unlink()
            with self.subTest(path=item['path']), mock.patch.object(build_release, 'checked_lock', side_effect=read_only):
                with self.assertRaises(ValueError) as refusal:
                    build_release.source_files(self.root)
                self.assertIn(item['path'], str(refusal.exception))
            path.write_bytes(saved)

    def test_altered_locked_input_is_refused_and_named(self):
        with self.target.open('ab') as stream:
            stream.write(b'altered')
        with self.assertRaises(ValueError) as refusal:
            build_release.source_files(self.root)
        self.assertIn(self.locked, str(refusal.exception))


if __name__ == '__main__':
    unittest.main()
