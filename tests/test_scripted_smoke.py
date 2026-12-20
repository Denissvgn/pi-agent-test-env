"""The scripted model answers the smoke challenge, and the smoke of CI is judged by its reason.

No test here starts a container or Pi: scripted_agent.py plays Pi against the real service, the real
command line runs with a fake docker, and the verifier is the one that the smoke uses.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools/ci'), str(ROOT / 'tools/qualification'), str(ROOT / 'tests'), str(ROOT / 'skill/runtime')]
import fake_docker
import release_contracts
import scripted_agent
import scripted_smoke
import service

WORKFLOW = ROOT / '.github/workflows/amd64-smoke.yml'
MACHINE = {'arm64': 'aarch64', 'aarch64': 'aarch64', 'amd64': 'x86_64', 'x86_64': 'x86_64'}[platform.machine()]
NATIVE = {'aarch64': 'linux/arm64', 'x86_64': 'linux/amd64'}[MACHINE]
NEWEST = max(release_contracts.RELEASES, key=lambda release: [int(part) for part in release.split('.')])


class SmokeModeTests(unittest.TestCase):
    """The service in a smoke mode, over HTTP, against the verifier of the smoke."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.control, self.workspace = self.root / 'control', self.root / 'workspace'
        self.control.mkdir()
        self.workspace.mkdir()
        self.challenge({'nonce': 'nonce of this test', 'a': 40, 'b': 2})

    def challenge(self, value):
        (self.control / 'challenge.json').write_text(value if isinstance(value, str) else json.dumps(value, indent=2) + '\n')

    def play(self, mode):
        with scripted_smoke.Service(self.root, mode, '127.0.0.1') as running:
            return scripted_agent.play(f'http://127.0.0.1:{running.port}/v1', running.key, self.control, self.workspace)

    def test_the_answers_satisfy_the_verifier(self):
        used, text = self.play('smoke')
        self.assertEqual([(name, good) for name, good, _ in used], [('read', True), ('write', True), ('bash', True)])
        self.assertEqual(json.loads((self.workspace / 'agent-proof.json').read_text()), {'nonce': 'nonce of this test', 'sum': 42})
        self.assertEqual(used[2][2], 'AGENT_PROOF_OK\n')
        self.assertTrue(text)
        self.assertEqual(scripted_agent.verify(self.control, self.workspace).stdout, 'INDEPENDENT_SMOKE_VERIFICATION_OK\n')
        # The verifier is not satisfied by any proof: another challenge needs another one.
        self.challenge({'nonce': 'nonce of this test', 'a': 40, 'b': 3})
        self.assertNotEqual(scripted_agent.verify(self.control, self.workspace).returncode, 0)

    def test_the_wrong_sequence_lacks_the_write_and_nothing_else(self):
        used, text = self.play('smoke-wrong-sequence')
        self.assertEqual([(name, good) for name, good, _ in used], [('read', True), ('bash', True)])
        self.assertTrue(text)
        refused = scripted_agent.verify(self.control, self.workspace)
        self.assertEqual(refused.returncode, 1)
        self.assertIn('agent-proof.json must be a regular file', refused.stderr)

    def test_a_request_without_the_challenge_gets_no_invented_proof(self):
        for text in ('ENOENT: no such file', '{"nonce": "x", "a": 1}', '{"nonce": "x", "a": true, "b": 1}', '[]'):
            with self.subTest(text=text), self.assertRaises(urllib.error.HTTPError) as caught:
                self.challenge(text)
                self.play('smoke')
            self.assertEqual(caught.exception.code, 400)
            caught.exception.close()
            self.assertFalse((self.workspace / 'agent-proof.json').exists())

    def test_the_text_may_arrive_in_parts(self):
        content = [{'type': 'text', 'text': '{"nonce": "p", '}, {'type': 'text', 'text': '"a": 1, "b": 2}'}]
        calls = service.smoke_sequence('smoke', [{'role': 'tool', 'content': content}])
        self.assertEqual(json.loads(calls[1]['arguments']['content']), {'nonce': 'p', 'sum': 3})

    def test_without_the_option_the_service_listens_as_before(self):
        for extra, address in (([], ('0.0.0.0', 8080)), (['--bind', '127.0.0.1', '--port', '9'], ('127.0.0.1', 9))):
            with mock.patch.object(service, 'ThreadingHTTPServer') as server, \
                 mock.patch.object(sys, 'argv', ['service.py', '--control', 'c', '--observations', 'o', *extra]):
                service.main()
            self.assertEqual(server.call_args.args[0], address)


class CommandTests(unittest.TestCase):
    """The commands of the workflow, one after the other, with the real pi_lab.py and a fake docker."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.work = root / 'work'
        (root / 'home').mkdir()
        binary, self.state, environment = fake_docker.install(root, arch=MACHINE, release=NEWEST)
        (binary / 'docker').rename(binary / 'fake')
        (binary / 'docker').write_text(f'#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(ROOT / "tests")!r})\n'
                                       f'import scripted_agent\nsys.exit(scripted_agent.docker({str(binary / "fake")!r}, sys.argv[1:]))\n')
        (binary / 'docker').chmod(0o755)
        kept = {name: value for name, value in os.environ.items() if not name.startswith(('PI_', 'XDG_', 'DOCKER_'))}
        patched = mock.patch.dict(os.environ, {**kept, **environment, 'HOME': str(root / 'home'), 'PYTHONDONTWRITEBYTECODE': '1'}, clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    def command(self, name):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = scripted_smoke.main([name, '--work', str(self.work), '--platform', NATIVE])
        return code, output.getvalue()

    def evidence(self):
        return {path.name: path.read_text() for path in (self.work / 'evidence').iterdir()}

    def test_image_complete_and_wrong_sequence(self):
        code, output = self.command('image')
        self.assertEqual(code, 0, output)
        build = fake_docker.read_lines(self.state / 'builds.jsonl')[0]
        pins = json.loads((ROOT / 'skill/docker/pins.json').read_text())
        self.assertEqual(build[build.index('--platform') + 1], NATIVE)
        for argument in ('PI_VERSION=' + NEWEST, 'BASE_IMAGE=' + pins['base_image'], 'WITH_BROWSER=0'):
            self.assertIn(argument, build)
        code, output = self.command('complete')
        self.assertEqual(code, 0, output)
        self.assertIn('preflight: as expected', output)
        self.assertIn('smoke, complete: as expected', output)
        code, output = self.command('wrong-sequence')
        self.assertEqual(code, 0, output)
        self.assertIn('exit 1\n', output)
        evidence = self.evidence()
        self.assertEqual(sorted(evidence), ['complete-result.json', 'image-receipt.json', 'wrong-sequence-result.json'])
        self.assertEqual([json.loads(evidence[name])['status'] for name in ('complete-result.json', 'wrong-sequence-result.json')], ['PASS', 'FAIL'])
        controls = [json.loads(path.read_text()) for path in (self.work / 'private').rglob('control.json')]
        self.assertEqual(len(controls), 2)
        for control in controls:
            for secret in (control['inference_key'], control['observer_key']):
                self.assertNotIn(secret, output + ''.join(evidence.values()))
        launches = [row for row in fake_docker.read_lines(self.state / 'launches.jsonl') if row['operation'][0] == 'agent']
        self.assertEqual(len(launches), 2)
        for row in launches:
            self.assertEqual(row['argv'][row['argv'].index('--add-host') + 1], 'host.docker.internal:host-gateway')

    def test_every_other_outcome_fails_the_step_of_the_wrong_sequence(self):
        self.assertEqual(self.command('image')[0], 0)
        for mode, reason in (('smoke', "exit is 0, expected 1"), ('error', "result.agents.0.process.exit_code is 1, expected 0"),
                             ('discovery', "['Required successful tool missing: read', 'Required successful tool missing: write'], expected")):
            with self.subTest(mode=mode), mock.patch.dict(scripted_smoke.MODES, {'wrong-sequence': mode}):
                code, output = self.command('wrong-sequence')
                self.assertEqual(code, 1, output)
                self.assertIn(reason, output)
                self.assertIn('smoke, wrong-sequence: NOT as expected', output)
        with mock.patch.dict(os.environ, {'SCRIPTED_AGENT_FAULT': 'preflight'}):
            code, output = self.command('wrong-sequence')
        self.assertEqual(code, 1, output)
        self.assertIn('exit is 2, expected 1', output)
        self.assertIn("result.infrastructure.reason is 'preflight-failed', expected None", output)
        # What the container wrote is shown, without the key and not as a line that the workflow would obey.
        self.assertIn('    PI_LAB_ERROR: Cannot reach API from the Pi container: <REDACTED>\n    ::error::not a command', output)
        self.assertNotRegex(output, r'(?m)^::')

    def test_a_smoke_that_should_pass_and_fails_is_a_failure(self):
        self.assertEqual(self.command('image')[0], 0)
        with mock.patch.dict(scripted_smoke.MODES, {'complete': 'smoke-wrong-sequence'}):
            code, output = self.command('complete')
        self.assertEqual(code, 1, output)
        self.assertIn("result.status is 'FAIL', expected 'PASS'", output)

    def test_without_an_image_receipt_nothing_is_run(self):
        code, output = self.command('complete')
        self.assertEqual(code, 2)
        self.assertIn('run the image command first', output)
        self.assertEqual(fake_docker.read_lines(self.state / 'launches.jsonl'), [])


class JudgeTests(unittest.TestCase):
    def test_exit_codes_without_a_record_are_never_expected(self):
        for code in (0, 1, 2, 70, -9):
            for case in ('complete', 'wrong-sequence'):
                self.assertTrue(scripted_smoke.judge_smoke(case, code, None, 'sha256:a', 'linux/amd64', NEWEST))

    def test_an_emulated_or_unpinned_image_is_refused(self):
        pins = {'base_image': 'base@sha256:1', 'buildkit_image': 'kit@sha256:2'}
        receipt = {'action': 'built', 'platform': 'linux/amd64', 'host': {'daemon_architecture': 'amd64', 'host_machine': 'amd64'},
                   'capabilities': {'architecture': 'x86_64'}, 'release_contract': {'release': NEWEST},
                   'base_image': 'base@sha256:1', 'base_source': 'pins', 'buildkit': {'image': 'kit@sha256:2'}}
        judge = lambda value: scripted_smoke.judge_image(0, value, 'linux/amd64', NEWEST, pins)
        self.assertEqual(judge(receipt), [])
        for name, value in (('host', {'daemon_architecture': 'arm64', 'host_machine': 'arm64'}), ('action', 'reused'),
                            ('base_image', 'base:latest'), ('capabilities', {'architecture': 'aarch64'}), ('buildkit', {'image': 'kit'})):
            with self.subTest(name=name):
                self.assertTrue(judge({**receipt, name: value}))

    def test_a_document_with_a_key_is_not_published(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(scripted_smoke.SmokeError):
                scripted_smoke.publish(Path(temporary), 'x.json', {'text': 'a key-1 b'}, ['key-1'])
            self.assertEqual(list(Path(temporary).rglob('x.json')), [])

    def test_the_errors_of_a_container_are_shown_without_the_key(self):
        # The runner hides the key in what it captures; this holds also when a line escaped it.
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / 'boundary').mkdir()
            (Path(temporary) / 'boundary/stderr.log').write_text('sent key-1\n::warning::x\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                scripted_smoke.explain({'run_dir': temporary}, ['key-1'])
        self.assertEqual(output.getvalue(), '  boundary/stderr.log:\n    sent <REDACTED>\n    ::warning::x\n')

    def test_the_service_listens_on_the_bridge_or_not_at_all(self):
        for text, expected in (('[{"Subnet":"fd00::/64","Gateway":"fd00::1"},{"Subnet":"172.17.0.0/16","Gateway":"172.17.0.1"}]', '172.17.0.1'),
                               ('[{"Subnet":"172.17.0.0/16"}]', None), ('[{"Gateway":"0.0.0.0"}]', None), ('null', None), ('', None)):
            reply = subprocess.CompletedProcess([], 0, stdout=text, stderr='')
            with self.subTest(text=text), mock.patch.object(scripted_smoke.subprocess, 'run', return_value=reply):
                if expected:
                    self.assertEqual(scripted_smoke.bridge_address(), expected)
                else:
                    with self.assertRaises(scripted_smoke.SmokeError):
                        scripted_smoke.bridge_address()


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        lines = WORKFLOW.read_text().splitlines()
        self.text = '\n'.join(line for line in lines if not line.lstrip().startswith('#'))

    def test_it_reads_no_secret_and_asks_for_no_more_than_contents_read(self):
        self.assertNotRegex(self.text, r'(?i)secrets?\b|github\.token|GITHUB_TOKEN')
        self.assertEqual(re.findall(r'(?m)^( *)permissions:(.*)\n((?:\1 +.*\n)*)', self.text), [('', '', '  contents: read\n')])
        self.assertNotRegex(self.text, r'(?i)write-all|read-all|: write\b|pull_request_target|self-hosted|\bcache\b')

    def test_actions_are_pinned_and_keep_no_credentials(self):
        actions = re.findall(r'uses:\s*(\S+)', self.text)
        self.assertTrue(actions)
        for action in actions:
            self.assertRegex(action, r'^actions/[a-z-]+@[0-9a-f]{40}$')
            self.assertIn(action, (WORKFLOW.parent / 'ci.yml').read_text())
        self.assertEqual(len(re.findall(r'uses: actions/checkout@', self.text)), len(re.findall(r'persist-credentials: false', self.text)))

    def test_it_runs_weekly_on_request_and_for_the_image_and_the_runtime_on_native_amd64(self):
        self.assertRegex(self.text, r"(?m)^    - cron: '\d+ \d+ \* \* \d'$")
        self.assertRegex(self.text, r'(?m)^  workflow_dispatch:$')
        paths = re.search(r'(?m)^  pull_request:\n    paths:\n((?:      - .*\n)+)', self.text)[1]
        for path in ("'skill/docker/**'", "'skill/runtime/**'"):
            self.assertIn('- ' + path, paths)
        self.assertEqual(re.findall(r'runs-on: (.*)', self.text), ['ubuntu-24.04'])
        self.assertEqual(len(re.findall(r'timeout-minutes: \d+', self.text)), 1)
        steps = re.findall(r'run: python3 tools/ci/scripted_smoke\.py (\S+) --work "\$RUNNER_TEMP/smoke"', self.text)
        self.assertEqual(steps, ['image', 'complete', 'wrong-sequence'])
        self.assertNotIn('continue-on-error', self.text)


if __name__ == '__main__':
    unittest.main()
