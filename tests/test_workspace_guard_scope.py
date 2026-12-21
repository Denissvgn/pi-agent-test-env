"""The agent-side workspace guard, at the two places the older tests in test_lab.py leave open: the whole
runtime folder is free of the retired inbox path, and the verifier commands the bundled plans run reach
the guard's tool-call handler unblocked while a write under /opt still does not."""
import json
from pathlib import Path
import shlex
import subprocess
import unittest

SKILL = Path(__file__).resolve().parents[1] / 'skill'
RUNTIME = SKILL / 'runtime'
GUARD = RUNTIME / 'workspace-boundary.mjs'


def plan_check_commands():
    commands = []
    for folder in (SKILL / 'assets', SKILL / 'examples'):
        for plan in sorted(folder.rglob('*.plan.json')):
            for check in json.loads(plan.read_text(encoding='utf-8')).get('checks', []):
                argv = check.get('argv', [])
                if any(str(part).startswith('/opt/pi-lab/') for part in argv):
                    commands.append(shlex.join(argv))
    return commands


class RuntimeFolderTests(unittest.TestCase):
    def test_no_file_under_runtime_mentions_the_retired_inbox_path(self):
        files = [path for path in RUNTIME.rglob('*') if path.is_file()]
        self.assertTrue(files)
        found = [str(path.relative_to(RUNTIME)) for path in files
                 if b'.pi-runtime' in path.read_bytes()]
        self.assertEqual(found, [])


class GuardHandlerTests(unittest.TestCase):
    def run_handler(self, commands):
        script = f"""
import registerBoundary from '{GUARD.as_uri()}';
const handlers = [];
registerBoundary({{ on(event, handler) {{ if (event === 'tool_call') handlers.push(handler); }} }});
const results = {json.dumps(commands)}.map((command) =>
  handlers[0]({{ toolName: 'bash', input: {{ command }} }}, {{ cwd: '/workspace' }})?.block === true);
console.log(JSON.stringify(results));
"""
        proc = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_bundled_plan_verifier_commands_are_not_blocked(self):
        verifiers = plan_check_commands()
        self.assertTrue(any('verify-unittest.py' in command for command in verifiers))
        commands = verifiers + ['cp slug.py slug.bak && ' + command for command in verifiers]
        blocked = [c for c, was_blocked in zip(commands, self.run_handler(commands)) if was_blocked]
        self.assertEqual(blocked, [])

    def test_writes_under_opt_are_still_blocked_by_the_handler(self):
        commands = ['echo x > /opt/pi-control/task.json', 'cp a /opt/pi-lab/b', 'rm /opt/pi-lab/x',
                    'true && tee /opt/x']
        self.assertEqual(self.run_handler(commands), [True] * len(commands))


if __name__ == '__main__':
    unittest.main()
