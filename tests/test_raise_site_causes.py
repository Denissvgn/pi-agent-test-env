"""Every blocker of the run, check and control paths: the site that raises it, its code and who is at fault.

tests/raise_site_table.py was read site by site: for each it says what went wrong, whose fault that is
(the caller's input, the host, or the runner itself) and so which code and attribution it carries. A
swapped code, a swapped attribution in reasons.py, and a site that is added, moved or reworded all fail
here until the table is read again."""
import ast
from pathlib import Path
import sys
import unittest

from tests.raise_site_table import FILES, SITES

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import reasons  # noqa: E402

CONSTRUCTORS = ('LabError', 'ControlError', '_blocker')
COMPUTED = '<computed>'
NO_CODE = 'internal-error'  # A ControlError built without a code takes the default of its class.


def found_sites():
    """(file, function, start of the message) -> sorted codes of the constructors at that place."""
    found = {}
    for name in FILES:
        tree = ast.parse((ROOT / 'scripts' / name).read_text())
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            kind = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
            if kind not in CONSTRUCTORS:
                continue
            args = list(node.args)
            if kind == '_blocker':
                message, code = (args[1] if len(args) > 1 else None), (args[2] if len(args) > 2 else None)
            else:
                message = args[0] if args else None
                code = args[1] if len(args) > 1 else next((k.value for k in node.keywords if k.arg == 'reason'), None)
            scope, function = node, '-'
            while scope in parents:
                scope = parents[scope]
                if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function = scope.name
                    break
            value = NO_CODE if code is None else code.value if isinstance(code, ast.Constant) else COMPUTED
            found.setdefault((name, function, ast.unparse(message)[:70] if message is not None else ''), []).append(value)
    return {key: tuple(sorted(codes)) for key, codes in found.items()}


class RaiseSiteTableTests(unittest.TestCase):
    def test_the_table_names_exactly_the_sites_of_the_code(self):
        found = found_sites()
        self.assertEqual(sorted(set(found) - set(SITES)), [], 'a blocker that the table has not read')
        self.assertEqual(sorted(set(SITES) - set(found)), [], 'a table entry without its blocker')

    def test_every_site_raises_the_code_the_table_pins(self):
        for key, codes in sorted(found_sites().items()):
            with self.subTest(site=key):
                self.assertEqual(codes, SITES[key][0])

    def test_every_code_has_the_attribution_the_table_pins(self):
        for key, (codes, attributions) in sorted(SITES.items()):
            with self.subTest(site=key):
                self.assertEqual(len(codes), len(attributions))
                for code, attribution in zip(codes, attributions):
                    if code == COMPUTED:
                        self.assertEqual(attribution, '')
                        continue
                    self.assertIn(code, reasons.CODES)
                    self.assertEqual(reasons.attribution(code), attribution)

    def test_the_table_is_read_by_cause_not_by_habit(self):
        # Spot checks of the rule behind the table: a controller fault is never a command the user got wrong.
        runner = {key for key, (codes, _) in SITES.items() if key[0] in ('stage_control.py', 'segments.py')
                  and 'Invalid lifecycle transition' in key[2]}
        self.assertEqual({SITES[key][0] for key in runner}, {('internal-error',)})
        # Unconfirmed or unavailable accounting is the runner's, wherever it is raised.
        accounting = [key for key in SITES if key[0] in ('stage_control.py', 'segments.py', 'pi_lab.py')
                      and ('update unconfirmed' in key[2] or 'accounting' in key[2].lower())]
        self.assertEqual(len(accounting), 4)
        for key in accounting:
            self.assertEqual(SITES[key], (('accounting-unavailable',), ('infrastructure',)), key)


if __name__ == '__main__':
    unittest.main()
