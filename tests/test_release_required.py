import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime')]
import evidence
import pi_contract


EXAMPLES = ROOT / 'skill/examples'
DIGEST = 'sha256:' + 'a' * 64


class ReleaseRequiredTests(unittest.TestCase):
    def test_analyze_refuses_a_call_without_a_release(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'stdout.jsonl'
            path.write_text('')
            with self.assertRaises(TypeError):
                evidence.analyze(path, 'fixture-model', [], 0)
            self.assertIsInstance(evidence.analyze(path, 'fixture-model', [], 0, release='0.87.1'), dict)

    def test_the_unused_pi_release_constant_is_gone(self):
        self.assertFalse(hasattr(pi_contract, 'PI_RELEASE'))

    def test_example_definitions_require_a_release(self):
        import importlib.util
        for name, function in (('application-baseline', 'definitions'), ('integration-baseline', 'definition'),
                               ('indexed-inference', 'definitions')):
            spec = importlib.util.spec_from_file_location('example_' + name.replace('-', '_'),
                                                          EXAMPLES / name / 'configure.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            with self.subTest(example=name), self.assertRaises(TypeError):
                getattr(module, function)(DIGEST)

    def test_example_scripts_name_the_missing_release_when_the_receipt_has_none(self):
        # The receipt names an image with no Pi capability, so no release can be observed.
        receipt = {'id': DIGEST, 'platform': 'linux/arm64', 'capabilities': {}}
        cases = {'application-baseline': ['--output-dir'], 'indexed-inference': ['--output-dir'],
                 'integration-baseline': ['--output']}
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            home = top / 'home'
            home.mkdir()
            environment = {'PATH': os.environ.get('PATH', ''), 'HOME': str(home),
                           'XDG_CONFIG_HOME': str(top / 'xdg'), 'XDG_CACHE_HOME': str(top / 'cache'),
                           'PYTHONDONTWRITEBYTECODE': '1'}
            receipt_path = top / 'receipt.json'
            receipt_path.write_text(json.dumps(receipt))
            for name, flags in cases.items():
                with self.subTest(example=name):
                    output = top / ('out-' + name)
                    process = subprocess.run(
                        [sys.executable, str(EXAMPLES / name / 'configure.py'), '--image-receipt', str(receipt_path),
                         flags[0], str(output)],
                        capture_output=True, text=True, timeout=60, env=environment, cwd=str(top))
                    self.assertEqual(process.returncode, 2, process.stderr)
                    self.assertIn('Missing observed Pi version', process.stderr)
                    self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
