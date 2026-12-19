"""Tracked files refer only to campaign tools that exist, and name no personal home path.

A completed campaign's tools are removed from the repository. These checks fail
when a file still imports such a tool or names its path.
"""
import ast
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = 'tools/qualification'
# The campaign tools put these directories on the import path.
IMPORT_DIRECTORIES = (TOOLS, 'tools', 'skill/scripts', 'skill/runtime')
TOOL_PATH = re.compile(TOOLS + r'/([A-Za-z0-9_.*-]+\.py)\b')
HOME_PATH = re.compile(r'/(?:Users|home)/[A-Za-z]')
# Receipts of one past campaign record the command that wrote them; the reader still has to match it.
RECORDED_COMMANDS = {('skill/scripts/ownership_registry.py', 'application_client.py')}


def tracked():
    """Relative path and text of each tracked file; a source archive has no Git data, so all its files count."""
    if (ROOT / '.git').exists():
        listed = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT)
        names = [name for name in os.fsdecode(listed).split('\0') if name]
    else:
        names = [path.relative_to(ROOT).as_posix() for path in ROOT.rglob('*') if '__pycache__' not in path.parts]
    return {name: (ROOT / name).read_bytes().decode('utf-8', 'replace')
            for name in sorted(names) if (ROOT / name).is_file()}


def imports(source):
    """(module, line) of every absolute import, late ones included; names taken from the tools package count as modules."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from ((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == 'tools.qualification':
                yield from ((node.module + '.' + alias.name, node.lineno) for alias in node.names)
            else:
                yield node.module, node.lineno


def exists(module):
    if module.startswith('tools.qualification.'):
        return (ROOT / TOOLS / (module.split('.')[2] + '.py')).is_file()
    top = module.split('.')[0]
    return top in sys.stdlib_module_names or top == 'tools' or any(
        (ROOT / base / (top + '.py')).is_file() or (ROOT / base / top / '__init__.py').is_file()
        for base in IMPORT_DIRECTORIES)


class ToolReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = tracked()

    def test_every_named_campaign_tool_exists(self):
        missing = {(name, tool) for name, text in self.files.items() for tool in TOOL_PATH.findall(text)
                   if not any((ROOT / TOOLS).glob(tool))}
        self.assertEqual(missing, RECORDED_COMMANDS)

    def test_campaign_tools_are_imported_only_while_they_exist(self):
        # A missing tool imported at the top of a test fails that test by itself; a late import does not.
        missing = [f'{name}:{line}: {module}' for name, text in self.files.items()
                   if name.endswith('.py') and name.startswith(('tests/', 'tools/'))
                   for module, line in imports(text)
                   if (name.startswith(TOOLS + '/') or module.startswith('tools.qualification.')) and not exists(module)]
        self.assertEqual(missing, [])

    def test_no_code_or_test_names_a_personal_home_path(self):
        found = [f'{name}:{text.count(chr(10), 0, match.start()) + 1}'
                 for name, text in self.files.items() if name.startswith(('skill/', 'tests/', 'tools/'))
                 for match in HOME_PATH.finditer(text)]
        self.assertEqual(found, [])


if __name__ == '__main__':
    unittest.main()
