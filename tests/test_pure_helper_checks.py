"""The check files of the pure helpers, run unchanged in a scratch project."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent

# Importable modules with the right names and plausible but wrong results.
WRONG_STUBS = {
    "run_retention": (
        "def select(runs, keep=None, older_than_days=None, now=None):\n"
        "    return [run['id'] for run in runs]\n"
    ),
    "defaults_layers": (
        "KEYS = ('image', 'platform', 'profile', 'resources', 'host_gateway',\n"
        "        'results_dir', 'network', 'exclude', 'session')\n"
        "def resolve(layers):\n"
        "    values = {}\n"
        "    for _, mapping in layers:\n"
        "        values.update(mapping)\n"
        "    return values, {key: layers[-1][0] for key in values}\n"
    ),
    "container_route": (
        "def classify(url):\n"
        "    return 'loopback' if 'localhost' in url else 'other'\n"
        "def host_route(url):\n"
        "    return url.replace('host.docker.internal', '127.0.0.1')\n"
    ),
}


class PureHelperCheckFileTests(unittest.TestCase):
    def discover(self, files):
        """Run the three check files in a new project that also holds files."""
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "tests").mkdir()
            for module in WRONG_STUBS:
                shutil.copy(TESTS / f"test_{module}.py", root / "tests")
            for name, source in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
            return subprocess.run(
                [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=root, env=env, capture_output=True, text=True, timeout=60,
            )

    def test_files_are_skipped_while_their_modules_do_not_exist(self):
        result = self.discover({})
        self.assertEqual(result.returncode, 0, result.stderr)
        for module in WRONG_STUBS:
            self.assertRegex(result.stderr, rf"test_{module} .*skipped 'module not present'")
        self.assertIn("OK (skipped=3)", result.stderr)

    def test_a_wrong_module_fails_only_its_own_file(self):
        for module, source in WRONG_STUBS.items():
            for folder in ("", "skill/scripts/"):
                with self.subTest(module=module, folder=folder):
                    result = self.discover({f"{folder}{module}.py": source})
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertRegex(result.stderr, rf"(?m)^FAIL: \w+ \(test_{module}\.")
                    self.assertIn("skipped=2", result.stderr)

    def test_an_import_error_inside_a_module_is_not_a_skip(self):
        for module in WRONG_STUBS:
            with self.subTest(module=module):
                result = self.discover({f"{module}.py": "import absent_dependency\n"})
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("No module named 'absent_dependency'", result.stderr)
                self.assertIn("skipped=2", result.stderr)


if __name__ == "__main__":
    unittest.main()
