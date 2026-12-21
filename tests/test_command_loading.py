"""A command module that fails while it is imported blocks the program with its name; --version is in the root help."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SCRIPTS = ROOT / 'skill' / 'scripts'
for _path in (str(SCRIPTS), str(TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import command_modules
from diagnostics import LabError
import pi_lab


class CommandLoadingTests(unittest.TestCase):
    def test_module_that_raises_while_importing_blocks_with_its_name(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, 'raising_command_module.py').write_text("raise RuntimeError('fails at import time')\n")
            with mock.patch.object(sys, 'path', [td, *sys.path]), \
                 mock.patch.object(command_modules, 'COMMAND_MODULES', ('raising_command_module',)):
                sys.modules.pop('raising_command_module', None)
                with self.assertRaises(LabError) as caught:
                    pi_lab.parser()
            sys.modules.pop('raising_command_module', None)
        self.assertIn('raising_command_module', str(caught.exception))
        self.assertIn('fails at import time', str(caught.exception))
        self.assertEqual(caught.exception.reason, 'internal-error')

    def test_root_help_describes_the_version_option(self):
        with mock.patch.dict('os.environ', {'COLUMNS': '80'}):
            help_text = pi_lab.parser().format_help()
        lines = [line.strip() for line in help_text.splitlines() if '--version' in line]
        self.assertTrue(lines, 'the root help does not name --version')
        self.assertTrue(any('Show the skill version and exit' in line for line in lines), lines)


if __name__ == '__main__':
    unittest.main()
