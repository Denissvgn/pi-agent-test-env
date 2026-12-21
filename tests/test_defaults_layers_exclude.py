"""Exclude entries are kept as written, and a layer named twice is listed once in the exclude sources."""
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'skill' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import defaults_layers


class ExcludeCaseTests(unittest.TestCase):
    def test_entries_that_differ_only_in_letter_case_are_both_kept(self):
        values, _ = defaults_layers.resolve([('a', {'exclude': ['Build/']}), ('b', {'exclude': ['build/']})])
        self.assertEqual(values, {'exclude': ['Build/', 'build/']})

    def test_a_layer_name_given_twice_is_listed_once_in_the_sources(self):
        layers = [('a', {'exclude': ['x']}), ('b', {'exclude': ['y']}), ('a', {'exclude': ['z']})]
        values, sources = defaults_layers.resolve(layers)
        self.assertEqual(values, {'exclude': ['x', 'y', 'z']})
        self.assertEqual(sources['exclude'], ['a', 'b'])


if __name__ == '__main__':
    unittest.main()
