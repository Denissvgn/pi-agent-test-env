"""Contributor documents describe the changelog fragment format and the manifest rule.

The checks read CONTRIBUTING.md and changes/README.md with whitespace collapsed, so
rewrapping a paragraph keeps them green while removing or reversing a rule fails them.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = ('CONTRIBUTING.md', 'changes/README.md')
KINDS = 'added, changed, fixed, removed, security or upgrade-note'


def squash(text):
    """Collapse whitespace and drop backticks so prose patterns survive rewrapping."""
    return ' '.join(text.replace('`', '').split())


def read(relative):
    return squash((ROOT / relative).read_text(encoding='utf-8'))


def assert_found(case, pattern, text):
    case.assertIsNotNone(re.search(pattern, text, re.I), 'Not found: ' + pattern)


class FragmentDocumentTests(unittest.TestCase):
    def test_each_document_describes_the_fragment_format(self):
        for document in DOCUMENTS:
            text = read(document)
            with self.subTest(document=document):
                assert_found(self, r'<short-name>\.md', text)
                assert_found(self, r'first line is `?kind:`? followed by', text)
                assert_found(self, re.escape(KINDS), text)

    def test_each_document_says_skill_changes_regenerate_the_manifest_and_others_leave_it_alone(self):
        for document in DOCUMENTS:
            text = read(document)
            with self.subTest(document=document):
                assert_found(self, r'a pull request that changes files under skill/ regenerates skill/MANIFEST\.sha256', text)
                assert_found(self, r'other pull requests leave (it|skill/MANIFEST\.sha256) alone', text)
                self.assertIsNone(re.search(r'do(es)? not touch (skill/)?MANIFEST', text, re.I),
                                  'A document still says pull requests do not touch the manifest')


if __name__ == '__main__':
    unittest.main()
