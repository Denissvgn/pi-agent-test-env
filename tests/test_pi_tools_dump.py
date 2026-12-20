"""The tools dump against a fake docker; no test starts a container or Pi."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPOSITORY / 'tools'), str(REPOSITORY / 'skill/runtime')]
import native_tool_contracts  # noqa: E402
import pi_release_adopt  # noqa: E402
import pi_tools_dump  # noqa: E402
import release_contracts  # noqa: E402

IMAGE_ID = 'sha256:' + 'a' * 64
RELEASE = '7.2.0'
FAKE = '''#!{python} -I
import json, os, sys, time
from pathlib import Path
args, state = sys.argv[1:], Path({state!r})
with open(state / 'calls.jsonl', 'a') as stream:
    stream.write(json.dumps(args) + '\\n')
answers = json.loads((state / 'answers.json').read_text())
if args[:2] == ['image', 'inspect']:
    print(answers['id'])
elif args[0] == 'run' and args[-1] == '--version':
    print(answers['version'])
elif args[0] == 'run':
    time.sleep(answers.get('seconds', 0))
    mount = next(item for item in args if item.startswith('type=bind,'))
    work = Path(mount.split('src=', 1)[1].split(',', 1)[0])
    (state / 'seen.json').write_text(json.dumps({{'stdin': sys.stdin.read(), 'files': {{
        path.relative_to(work).as_posix(): path.read_text() for path in work.rglob('*') if path.is_file()}}}}))
    if answers['tools'] is not None:
        (work / 'tools.json').write_text(answers['tools'])
    print('{{"type":"session"}}')
    if answers.get('exit'):
        print('Error: unknown option --no-mcp', file=sys.stderr)
        sys.exit(answers['exit'])
'''


class ToolsDumpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        docker = self.state / 'bin/docker'
        docker.parent.mkdir()
        docker.write_text(FAKE.format(python=sys.executable, state=str(self.state)))
        docker.chmod(0o755)
        self.tools = [native_tool_contracts.contract(release_contracts.RELEASES[-1])['tools'][name]
                      for name in native_tool_contracts.BUILTINS]
        self.answer()

    def answer(self, **values):
        (self.state / 'answers.json').write_text(json.dumps(
            {'id': IMAGE_ID, 'version': RELEASE, 'tools': json.dumps(self.tools), **values}))

    def calls(self):
        return [json.loads(line) for line in (self.state / 'calls.jsonl').read_text().splitlines()]

    def run_tool(self):
        return subprocess.run([sys.executable, str(REPOSITORY / 'tools/pi_tools_dump.py'), '--image', 'pi-review'],
                              env={**os.environ, 'PATH': str(self.state / 'bin'), 'PYTHONDONTWRITEBYTECODE': '1'},
                              capture_output=True, text=True, timeout=60)

    def test_the_dump_is_what_the_adoption_reads(self):
        result = self.run_tool()
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        value = json.loads(result.stdout)
        self.assertEqual(value, {'schema': 1, 'document_type': 'pi_tools_dump', 'image_id': IMAGE_ID,
                                 'pi_release': RELEASE, 'tools': self.tools})
        path = self.state / 'dump.json'
        path.write_text(result.stdout)
        self.assertEqual(pi_release_adopt.dumped_tools(path, RELEASE, native_tool_contracts.BUILTINS),
                         {tool['name']: tool for tool in self.tools})

    def test_the_container_is_confined_and_pi_gets_the_command_line_of_the_runner(self):
        import worker
        self.run_tool()
        inspect, version, launch = self.calls()
        self.assertEqual(inspect[-1], 'pi-review')
        for call in (version, launch):
            for option, value in (('--network', 'none'), ('--cap-drop', 'ALL'), ('--entrypoint', 'pi'),
                                  ('--security-opt', 'no-new-privileges:true'), ('--user', f'{os.getuid()}:{os.getgid()}')):
                self.assertEqual(call[call.index(option) + 1], value)
            self.assertIn('--read-only', call)
            self.assertIn('--rm', call)
            self.assertIn(IMAGE_ID, call)
            self.assertNotIn('pi-review', call)
        release = release_contracts.RELEASES[-1]
        expected = worker.agent_pi_arguments({'model': 'tools-dump'}, {'pi_release': release, 'tools': list(native_tool_contracts.BUILTINS)},
                                             Path('/work/agent'), ['--thinking', 'off'])[1:]
        expected[expected.index('/opt/pi-lab/workspace-boundary.mjs')] = '/work/dump.mjs'
        given = launch[launch.index(IMAGE_ID) + 1:]
        self.assertEqual(given[-2], '--session-id')
        self.assertEqual(given[:-2], expected)
        seen = json.loads((self.state / 'seen.json').read_text())
        self.assertTrue(seen['stdin'])
        self.assertEqual(set(seen['files']), {'dump.mjs', 'agent/models.json', 'agent/settings.json'})
        self.assertFalse(Path(next(item for item in launch if item.startswith('type=bind,')).split('src=')[1].split(',')[0]).exists())

    def test_a_failure_prints_no_dump_and_says_why(self):
        cases = {'exit code': ({'exit': 1}, 'unknown option --no-mcp'), 'no output': ({'tools': None}, 'without writing'),
                 'bad output': ({'tools': '{'}, 'unreadable'),
                 'deep output': ({'tools': '[' * 200000 + ']' * 200000}, 'unreadable'), 'version': ({'version': '7.2.0-rc.1'}, 'exact release'),
                 'two images': ({'id': IMAGE_ID + '\n' + IMAGE_ID}, 'not one local image')}
        for name, (answers, expected) in cases.items():
            with self.subTest(case=name):
                self.answer(**answers)
                result = self.run_tool()
                self.assertEqual((result.returncode, result.stdout), (1, ''))
                self.assertIn(expected, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
        (self.state / 'bin/docker').unlink()
        self.assertIn('docker was not found', self.run_tool().stderr)

    def test_nested_declarations_end_in_a_dump_or_a_message_never_in_a_traceback(self):
        # How deep Python can go differs between versions; the adoption has a limit of its own.
        for depth in (900, 2500, 5000, 20000):
            with self.subTest(depth=depth):
                self.answer(tools='[' * depth + ']' * depth)
                result = self.run_tool()
                self.assertNotIn('Traceback', result.stderr)
                self.assertEqual(result.returncode == 0, bool(result.stdout))
                self.assertEqual(result.returncode == 0, result.stderr == '')

    def test_a_container_that_does_not_end_is_removed(self):
        self.answer(seconds=30)
        with mock.patch.dict(os.environ, PATH=str(self.state / 'bin')), \
                self.assertRaisesRegex(pi_tools_dump.DumpError, 'did not finish'):
            pi_tools_dump.dump('pi-review', timeout=3)
        launch, removal = self.calls()[-2:]
        self.assertEqual(removal, ['rm', '-f', launch[launch.index('--name') + 1]])

    @unittest.skipUnless(shutil.which('node'), 'Node is required to load the extension')
    def test_the_extension_writes_the_json_projection_and_ends_pi_before_a_request(self):
        output = self.state / 'tools.json'
        (self.state / 'dump.mjs').write_text(pi_tools_dump.EXTENSION.replace("'/work/tools.json'", json.dumps(str(output))))
        (self.state / 'pi.mjs').write_text('''
import install from './dump.mjs';
const handlers = {};
const parameters = {type: 'object', properties: {path: {type: 'string'}}};
Object.defineProperty(parameters, '~kind', {value: 'Object', enumerable: false});
install({on: (name, handler) => { handlers[name] = handler; },
  getAllTools: () => [{name: 'read', description: 'Read.', parameters, execute() {}, sourceInfo: {source: 'builtin'}}]});
await handlers.before_agent_start({}, {});
console.log('a request would follow');
''')
        result = subprocess.run(['node', str(self.state / 'pi.mjs')], capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(json.loads(output.read_text()), [
            {'name': 'read', 'description': 'Read.', 'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}])


if __name__ == '__main__':
    unittest.main()
