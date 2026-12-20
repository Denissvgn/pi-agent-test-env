"""The scripted model answers the smoke challenge, and the smoke of CI is judged by its reason.

No test here starts a container or Pi: scripted_agent.py plays Pi against the real service, the real
command line runs with a fake docker, and the verifier is the one that the smoke uses.
"""
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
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


def commands(log):
    """The lines of a log that the runner of a workflow may take as commands; stricter than the runner where in doubt.

    It splits at CR and LF, trims leading space before `::name::`, and finds `##[name]` anywhere in a line. Here any
    character that shows nothing counts as space, and any line break of Unicode ends a line."""
    visible = re.compile(r'[\s\0-\x1f\x7f-\xa0\xad\u200b-\u200f\u2028\u2029\u2060\ufeff]+')
    return [line for line in log.splitlines()
            if re.match(r'::.*?::', visible.sub('', line)) or re.search(r'##\[.*\]', visible.sub('', line))]


# Both forms, behind every line break and every leading character that a reader of lines could skip.
HOSTILE = ''.join(before + lead + form for before, lead, form in itertools.product(
    ('\n', '\r', '\r\n', '\x0b', '\x0c', '\x1c', '\x85', '\u2028', '\u2029'),
    ('', ' ', '\t', '    ', '\xa0', '\u3000', '\ufeff', '\u200b', '\0'),
    ('::add-mask::x', ':::error::x', '::stop-commands::x', '##[error]x', 'text ##[group]x', '##\u200b[error]x', ':\xad:error::x')))


class HarmlessOutputTests(unittest.TestCase):
    """No text from elsewhere becomes a command of the workflow, whichever way it takes into the log."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def output(self, function, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            function(*arguments)
        text = output.getvalue()
        self.assertEqual(commands(text), [])
        return text

    def test_the_control_finds_the_commands_in_the_text_as_it_is(self):
        self.assertEqual(len(commands(HOSTILE)), 9 * 9 * 7)
        self.assertEqual(len(commands('\n'.join('    ' + line for line in HOSTILE.splitlines()))), 9 * 9 * 7)
        self.assertEqual(commands('a::b::c\n# [x]\n:\\:error:\\:x\n##\\[error]x'), [])

    def test_the_text_stays_readable_and_every_line_is_printed(self):
        self.assertEqual(self.output(scripted_smoke.say, 'a: b\r::error::no\x0b ##[x] \u2028caf\xe9', '  '),
                         '  a: b\n  :\\:error:\\:no\n   ##\\[x] \n  caf\\xe9\n')
        self.assertEqual(len(self.output(scripted_smoke.say, 'x' + HOSTILE).splitlines()), 9 * 9 * 7 + 1)

    def test_log_files_and_their_names(self):
        folder = self.root / 'a\n::error::name' / '##[error]name'
        folder.mkdir(parents=True)
        (folder / 'stderr.log').write_bytes(b'\xff' + HOSTILE.encode())
        text = self.output(scripted_smoke.explain, {'run_dir': str(self.root)}, [])
        self.assertIn('add-mask', text)
        self.assertIn('name', text)

    def test_values_of_a_document_and_its_names(self):
        document = {'status': HOSTILE, 'exit_code': '##[error]x', 'agents': [{'errors': [HOSTILE, '::error::x']}]}
        problems = scripted_smoke.judge_smoke('complete', 0, document, 'sha256:a', NATIVE, NEWEST)
        self.assertIn('##[error]x', '\n'.join(problems))
        self.output(scripted_smoke.verdict, 'name' + HOSTILE, problems + [HOSTILE])

    def test_the_reason_why_nothing_was_judged(self):
        def main():
            self.assertEqual(scripted_smoke.main(['complete', '--work', str(self.root / 'work')]), 2)
        (self.root / 'work/evidence').mkdir(parents=True)
        (self.root / 'work/evidence/image-receipt.json').write_text('{"id": "i", "release_contract": {"release": "r"}}')
        refused = subprocess.CompletedProcess([], 1, stdout='', stderr='no ' + '##[error]docker\n::error::docker')
        with mock.patch.object(scripted_smoke.subprocess, 'run', return_value=refused):
            self.assertIn('docker', self.output(main))
        broken = self.root / 'service.py'
        broken.write_text(f'import sys\nsys.stderr.buffer.write({HOSTILE[-1500:]!r}.encode())\nsys.exit(1)\n')
        with mock.patch.object(scripted_smoke, 'SERVICE', broken), mock.patch.object(scripted_smoke, 'bridge_address', return_value='127.0.0.1'):
            self.assertIn('did not answer', self.output(main))
        for error in (scripted_smoke.SmokeError(HOSTILE), OSError(HOSTILE), KeyError(HOSTILE), RuntimeError(HOSTILE)):
            with self.subTest(error=type(error).__name__), mock.patch.object(scripted_smoke, 'run', side_effect=error):
                self.assertIn('add-mask', self.output(main))

    def test_the_command_line_and_the_stderr_of_the_command(self):
        program = self.root / 'pi_lab.py'
        program.write_text(f'import sys\nsys.stderr.buffer.write(b"\\xff" + {HOSTILE!r}.encode() + b"last")\nprint("{{}}")\n')
        def call():
            self.assertEqual(scripted_smoke.pi_lab(self.root, ['x', HOSTILE.replace('\0', ' '), '##[error]x'], 300), (0, {}))
        with mock.patch.object(scripted_smoke, 'PI_LAB', program):
            text = self.output(call)
        self.assertEqual(text.count('add-mask'), 2 * 9 * 9)
        self.assertTrue(text.endswith('last\nexit 0\n'), text[-200:])

    def test_lines_of_two_threads_stay_apart(self):
        class Slow(io.StringIO):
            writes, inside, overlaps = [], 0, 0

            def write(self, text):
                self.inside += 1
                time.sleep(.001)
                self.overlaps += self.inside > 1
                self.writes.append(text)
                self.inside -= 1
                return len(text)
        stream = Slow()
        with contextlib.redirect_stdout(stream):
            threads = [threading.Thread(target=scripted_smoke.say, args=('\n'.join([text] * 50),)) for text in ('##', '[error]x')]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sorted(text for text in stream.writes if text), ['##\n'] * 50 + ['[error]x\n'] * 50)
        self.assertEqual(stream.overlaps, 0)

    def test_the_program_prints_in_one_place(self):
        source = Path(scripted_smoke.__file__).read_text()
        self.assertEqual(len(re.findall(r'\bprint\(', source)), 1)
        self.assertNotRegex(source, r'sys\.(__)?std(out|err)|os\.write\(|print_exc|logging')
        for call in re.findall(r'subprocess\.(?:run|Popen)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)', source):
            self.assertRegex(call, r'capture_output=True|stderr=(sink|log)')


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

    def test_the_service_starts_and_answers_without_looking_up_a_name(self):
        # A reverse lookup of the own address takes longer than 30 seconds on some hosts, and nobody reads the name.
        unexpected = AssertionError('Unexpected name lookup')
        control = self.root / 'control.json'
        control.write_text(json.dumps({'mode': 'smoke', 'nonce': 'n', 'app_keys': {}, 'inference_key': 'k', 'observer_key': 'o'}))
        arguments = ['service.py', '--control', str(control), '--observations', str(self.root / 'o.json'), '--bind', '127.0.0.1', '--port', '0']
        with mock.patch.object(socket, 'getfqdn', side_effect=unexpected), \
             mock.patch.object(socket, 'gethostbyaddr', side_effect=unexpected), \
             mock.patch.object(socket, 'getnameinfo', side_effect=unexpected):
            with mock.patch.object(service.ThreadingHTTPServer, 'serve_forever', autospec=True) as serve, mock.patch.object(sys, 'argv', arguments):
                service.main()
            with serve.call_args.args[0] as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                self.assertEqual(server.server_name, '127.0.0.1')
                try:
                    used, _ = scripted_agent.play(f'http://127.0.0.1:{server.server_port}/v1', 'k', self.control, self.workspace)
                finally:
                    server.shutdown()
                    thread.join()
                self.assertEqual([name for name, _, _ in used], ['read', 'write', 'bash'])

    def test_without_the_option_the_service_listens_as_before(self):
        for extra, address in (([], ('0.0.0.0', 8080)), (['--bind', '127.0.0.1', '--port', '9'], ('127.0.0.1', 9))):
            with mock.patch.object(service.ThreadingHTTPServer, '__init__', return_value=None) as server, \
                 mock.patch.object(service.ThreadingHTTPServer, 'serve_forever'), \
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

    def test_defaults_of_the_person_who_runs_it_are_not_read(self):
        own = Path(os.environ['HOME']) / '.config/pi-agent-test-env/environment'
        own.mkdir(parents=True)
        (own / 'defaults.json').write_text('{"schema": 1, "no such key": 1}')  # refused by whoever reads it
        code, output = self.command('image')
        self.assertEqual(code, 0, output)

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
        self.assertIn('    PI_LAB_ERROR: Cannot reach API from the Pi container: <REDACTED>\n    :\\:error:\\:not a command', output)
        self.assertEqual(commands(output), [])

    def test_a_smoke_that_should_pass_and_fails_is_a_failure(self):
        self.assertEqual(self.command('image')[0], 0)
        with mock.patch.dict(scripted_smoke.MODES, {'complete': 'smoke-wrong-sequence'}):
            code, output = self.command('complete')
        self.assertEqual(code, 1, output)
        self.assertIn("result.status is 'FAIL', expected 'PASS'", output)

    def test_the_output_of_the_image_build_is_no_command(self):
        with mock.patch.dict(os.environ, {'SCRIPTED_AGENT_BUILD_OUTPUT': 'npm notice\n::add-mask::x\n #6 ##[error]x\n'}):
            code, output = self.command('image')
        self.assertEqual(code, 0, output)
        self.assertIn('npm notice\n:\\:add-mask:\\:x\n #6 ##\\[error]x\n', output)
        self.assertEqual(commands(output), [])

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

    def test_the_verification_of_the_agent_is_judged_in_both_cases(self):
        for case, passed in (('complete', True), ('wrong-sequence', False)):
            document = {'agents': [{'invocation_verified': passed}], 'invocation': {'status': 'verified' if passed else 'invalid'}}
            changed = {'agents': [{'invocation_verified': not passed}], 'invocation': {'status': 'invalid' if passed else 'verified'}}
            judge = lambda value: '\n'.join(scripted_smoke.judge_smoke(case, 0, value, 'sha256:a', NATIVE, NEWEST))
            for text in ('invocation_verified', 'invocation.status'):
                self.assertNotIn(text, judge(document))
                self.assertIn(text, judge(changed))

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
        self.assertEqual(output.getvalue(), '  boundary/stderr.log:\n    sent <REDACTED>\n    :\\:warning:\\:x\n')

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
