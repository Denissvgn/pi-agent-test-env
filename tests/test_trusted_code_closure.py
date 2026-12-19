"""The helper bundle of the application client holds every local module that its modules import."""
import ast
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import application_client_service as service


def local_modules():
    """Importable module name -> package path, for every module of scripts/ and runtime/."""
    found = {}
    for folder in ('scripts', 'runtime'):
        for path in sorted((ROOT / folder).glob('*.py')):
            found.setdefault(path.stem, f'{folder}/{path.name}')
    return found


def imported_at_load(path):
    """Names that the module imports when it loads: every import outside a function body."""
    names = set()

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(child, ast.Import):
                names.update(alias.name.split('.')[0] for alias in child.names)
            elif isinstance(child, ast.ImportFrom) and child.level == 0 and child.module:
                names.add(child.module.split('.')[0])
            visit(child)
    visit(ast.parse(path.read_text()))
    return names


def closure(start, modules):
    """The package paths that loading `start` modules can import, through each other."""
    seen, queue = set(), list(start)
    while queue:
        relative = queue.pop()
        if relative in seen:
            continue
        seen.add(relative)
        if not relative.endswith('.py'):
            continue  # A script of another language has no Python imports.
        for name in imported_at_load(ROOT / relative):
            if name in modules:
                queue.append(modules[name])
    return seen


class TrustedCodeClosureTests(unittest.TestCase):
    def test_every_module_that_a_bundled_module_imports_is_bundled(self):
        needed = closure(service.TRUSTED_CODE, local_modules())
        self.assertEqual(sorted(needed - set(service.TRUSTED_CODE)), [])

    def test_the_closure_walk_finds_a_module_that_is_left_out(self):
        # The walk is not vacuous: without the diagnostics module it names the module that needs it.
        left_out = tuple(name for name in service.TRUSTED_CODE if name != 'scripts/reasons.py')
        self.assertEqual(sorted(closure(left_out, local_modules()) - set(left_out)), ['scripts/reasons.py'])

    def test_a_listed_file_exists(self):
        for relative in service.TRUSTED_CODE:
            self.assertTrue((ROOT / relative).is_file(), relative)


if __name__ == '__main__':
    unittest.main()
