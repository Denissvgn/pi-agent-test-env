"""The worker's agent path takes its Pi release from the task, never from a default."""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / 'skill' / 'runtime' / 'worker.py'
RELEASE_NAMES = re.compile(r'release|version', re.IGNORECASE)


class WorkerAgentPathReleaseTests(unittest.TestCase):
    def functions(self):
        tree = ast.parse(WORKER.read_text(encoding='utf-8'))
        return [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]

    def test_no_function_of_the_worker_defaults_a_release_parameter(self):
        for node in self.functions():
            arguments = node.args
            positional = arguments.posonlyargs + arguments.args
            defaulted = positional[len(positional) - len(arguments.defaults):] if arguments.defaults else []
            defaulted += [arg for arg, value in zip(arguments.kwonlyargs, arguments.kw_defaults) if value is not None]
            with self.subTest(function=node.name):
                self.assertEqual([arg.arg for arg in defaulted if RELEASE_NAMES.search(arg.arg)], [])

    def test_the_worker_takes_the_release_of_the_task_and_has_no_newest_release_fallback(self):
        source = WORKER.read_text(encoding='utf-8')
        self.assertIn("task['pi_release']", source)
        self.assertNotIn('RELEASES[', source)
        self.assertIsNone(re.search(r"get\('pi_release'\s*,", source))


if __name__ == '__main__':
    unittest.main()
