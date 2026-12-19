"""Each malformed plan input fails the same way through both commands that load a plan."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'skill' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import reasons  # noqa: E402
UTF8_MESSAGE = "BLOCKED [UnicodeDecodeError]: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"
SYMLINK_MESSAGE = 'BLOCKED [invalid-plan]: Plan path is a symlink; pass the regular plan file'
OBJECT_MESSAGE = 'BLOCKED [invalid-plan]: Plan must be a JSON object'
NAME_MESSAGE = 'Agent names must be unique lowercase slugs'


class PlanInputFailureTests(unittest.TestCase):
    def test_every_plan_input_exits_2_with_one_blocked_line_in_both_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / 'project'
            project.mkdir()
            (project / 'code.py').write_text('pass')
            valid = {'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
                     'checks': [{'name': 'oracle', 'argv': ['true']}]}
            (root / 'valid').write_text(json.dumps(valid))
            valid['agents'][0]['name'] = 5
            (root / 'numeric').write_text(json.dumps(valid))
            (root / 'array').write_text('[]')
            (root / 'encoding').write_bytes(b'\xff')
            (root / 'link').symlink_to(root / 'valid')
            (root / 'endpoint.json').write_text(json.dumps({
                'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
                'max_tokens': 1024, 'api_key_env': 'FIXTURE_INFERENCE_KEY'}))
            env = {**os.environ, 'PYTHONPATH': str(SCRIPTS), 'PI_LAB_DEBUG': '0',
                   'PI_LAB_SECRETS_DIR': str(root / 'secrets'), 'FIXTURE_INFERENCE_KEY': 'synthetic-inference'}
            # A numeric name is rejected by validation, which a run reaches in its secret phase.
            numeric = f'BLOCKED [invalid-plan]: {NAME_MESSAGE}'
            rows = [
                ('array', OBJECT_MESSAGE, OBJECT_MESSAGE),
                ('encoding', UTF8_MESSAGE, UTF8_MESSAGE),
                ('link', SYMLINK_MESSAGE, SYMLINK_MESSAGE),
                ('numeric', numeric, numeric.replace('[invalid-plan]', '[invalid-plan] phase=secret')),
            ]
            for name, validate_message, run_message in rows:
                for command, expected in (('validate-plan', validate_message), ('run', run_message)):
                    arguments = [command, '--plan', str(root / name)]
                    if command == 'run':
                        arguments += ['--project', str(project), '--endpoint', str(root / 'endpoint.json'),
                                      '--results-dir', str(root / 'results'), '--lock-file', str(root / 'lease')]
                    with self.subTest(plan=name, command=command):
                        result = subprocess.run([sys.executable, str(SCRIPTS / 'pi_lab.py'), *arguments], env=env,
                                                capture_output=True, text=True, timeout=60)
                        self.assertEqual(result.returncode, 2, result.stderr)
                        # A coded failure also prints the default remedy of its code.
                        remedy = [] if 'UnicodeDecodeError' in expected else ['Remedy: ' + reasons.remedy('invalid-plan')]
                        self.assertEqual(result.stderr.splitlines(), [expected, *remedy])


if __name__ == '__main__':
    unittest.main()
