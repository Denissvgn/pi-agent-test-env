"""Every blocker of the run, check and control paths: the site that raises it, its code and who is at fault.

tests/raise_site_table.py was read site by site: for each it says what went wrong, whose fault that is
(the caller's input, the host, or the runner itself) and so which code and attribution it carries. A
swapped code, a swapped attribution in reasons.py, and a site that is added, moved or reworded all fail
here until the table is read again. A message that says nothing of its own, such as str(exc), is told apart
by the call whose failure it passes on, so no two codes share one entry. An error class that stands for a code
counts as a raise site too: raising its parent, or a plain ValueError, in its place fails here."""
import ast
from pathlib import Path
import sys
import unittest

from tests.raise_site_table import FILES, SITES

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import outcomes  # noqa: E402
import reasons  # noqa: E402

CONSTRUCTORS = ('LabError', 'ControlError', '_blocker', 'read_input')
# Classes that carry no code themselves: outcomes.CAUSES gives each its code.
CLASS_CODES = {name: code for name, code in outcomes.CAUSES.items() if isinstance(code, str)}
COMPUTED = '<computed>'
NO_CODE = 'internal-error'  # A ControlError built without a code takes the default of its class.


def context(node, parents):
    """Which failure a raise in an except clause passes on: the first call of the try body, and the innermost if."""
    call = when = ''
    while node in parents:
        child, node = node, parents[node]
        if isinstance(node, ast.If) and child in node.body and not when and not call:
            when = ' if ' + ast.unparse(node.test)
        if isinstance(node, ast.ExceptHandler):
            calls = [n for statement in parents[node].body for n in ast.walk(statement) if isinstance(n, ast.Call)]
            return f' <- {ast.unparse(calls[0].func)}{when}' if calls else when
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            break
    return ''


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
            if kind not in CONSTRUCTORS and kind not in CLASS_CODES:
                continue
            args = list(node.args)
            if kind == '_blocker':
                message, code = (args[1] if len(args) > 1 else None), (args[2] if len(args) > 2 else None)
            else:
                message = args[0] if args else None
                code = args[1] if len(args) > 1 else next((k.value for k in node.keywords if k.arg == 'reason'), None)
            if kind == 'read_input':
                message, code = args[0], args[1]
            elif kind in CLASS_CODES:
                code = ast.Constant(CLASS_CODES[kind])
            scope, function = node, '-'
            while scope in parents:
                scope = parents[scope]
                if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function = scope.name
                    break
            value = NO_CODE if code is None else code.value if isinstance(code, ast.Constant) else COMPUTED
            text = ast.unparse(message)[:70] if message is not None else ''
            if message is not None and not any(isinstance(n, ast.Constant) and isinstance(n.value, str) for n in ast.walk(message)):
                text += context(node, parents)
            found.setdefault((name, function, text), []).append(value)
    return {key: tuple(sorted(codes)) for key, codes in found.items()}


class RaiseSiteTableTests(unittest.TestCase):
    def test_the_table_names_exactly_the_sites_of_the_code(self):
        found = found_sites()
        self.assertEqual(sorted(set(found) - set(SITES)), [], 'a blocker that the table has not read')
        self.assertEqual(sorted(set(SITES) - set(found)), [], 'a table entry without its blocker')

    def test_no_two_codes_share_an_entry(self):
        # Swapping them would go unnoticed; give the sites messages of their own, or tell them apart in context().
        self.assertEqual({key: codes for key, codes in found_sites().items() if len(set(codes)) > 1}, {})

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
