"""What a first run that did not work says: advice that fits the failure, example commands that the core image can run,
both steps of a new session, and the exit code of a server that nobody has confirmed.

Nothing here starts a container or contacts a model server. HOME, the XDG and PI_LAB_ directories and the current
directory are temporary, and Docker is not on the PATH of the commands."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / 'skill'
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import diagnostics  # noqa: E402
import lab_env  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import quickstart  # noqa: E402
import reasons  # noqa: E402
import secret_store  # noqa: E402
import segments  # noqa: E402
import test_lab  # noqa: E402
import test_quickstart  # noqa: E402

DOCKER_TEXT = reasons.remedy('docker-error')
TOOL_CALLS = 'The model makes no tool calls'
SMOKE_TOOLS = ['read', 'write', 'bash']


def stage_errors(required=SMOKE_TOOLS, used=SMOKE_TOOLS, stop='stop', text=True):
    """The errors that the runner writes for an agent stage: its own analysis of a trace and its sum over the segments.

    The trace calls each tool of `used` once and ends with an answer that stops for `stop`, without text when `text` is
    false, as a model that only reasoned leaves it."""
    example = test_lab.events()
    first, second = [index for index, event in enumerate(example) if event['type'] == 'turn_start'][:2]
    events = example[:first]
    for tool in used:
        turn = json.dumps(example[first:second]).replace('"read"', json.dumps(tool))
        call = test_lab.tool_end(example)['toolCallId']
        events += json.loads(turn.replace(call, f'{call}-{tool}'))
    events += example[second:]
    final = test_lab.final_event(events)['message']
    final['stopReason'] = stop
    if not text:
        final['content'] = [{'type': 'thinking', 'thinking': 'The proof file is correct.'}]
    with tempfile.TemporaryDirectory() as directory:
        trace = Path(directory) / 'stdout.jsonl'
        trace.write_text(''.join(json.dumps(event) + '\n' for event in events))
        evidence = lab.analyze(trace, 'test-model', [], 0, release='0.87.1')
    record = {'segment_id': 'one', 'ordinal': 1, 'session_id': evidence['session_id'], 'evidence': evidence,
              'process': {'cleanup_confirmed': True}}
    return segments.aggregate([record], 'test-model', required, set())['errors']
# Every reason that a smoke or run that did not pass can end with, by outcome, as outcomes.py derives them.
VERDICTS = [
    ('cancelled', 'cancelled'), ('cancelled', 'interrupted'),
    *(('blocked', code) for code in sorted(reasons.CODES)),
    *(('infrastructure_fault', reason) for reason in (
        'cleanup_error', 'controller_lost', *outcomes.SUPERVISOR_FAULTS, 'check_not_started', 'workspace_missing',
        'workspace_snapshot_failed', 'scorer_execution_failed', 'scorer_error', 'unclassified', 'verdict_unavailable')),
    ('endpoint_unreachable', 'endpoint-unreachable'), ('endpoint_auth_failed', 'endpoint-auth-failed'),
    ('endpoint_error', 'error'), ('endpoint_error', 'process_error'), ('endpoint_error', 'preflight-failed'),
    ('setup_failed', 'process_error'), ('setup_failed', 'timeout'), ('out_of_memory', 'oom'),
    *((outcome, reason) for reason, outcome in outcomes.LIMIT_OUTCOMES.items()),
    ('protected_input_changed', 'protected_inputs_changed'),
    *(('agent_incomplete', reason) for reason in (
        'completed', 'process_error', 'application_startup_failed', 'application_credential_cleanup',
        'application_completion_incomplete', 'application_completion_invalid')),
    ('check_failed', 'task_fail'), ('check_failed', 'task_partial'), ('check_failed', 'check-target-missing'),
    ('pass_recovered', 'completed'), ('pass_assisted', 'completed'),
]


class VerdictAdviceTests(unittest.TestCase):
    def advice(self, step, outcome, reason, stage='stage-1', agents=None):
        result = {'verdict': {'outcome': outcome, 'stage': stage}, 'run_dir': '/runs/one',
                  'agents': [{'errors': stage_errors(used=[])}] if agents is None else agents}
        return quickstart.failed_advice(step, result, reason)

    def test_every_verdict_reason_gets_advice_that_fits_it(self):
        # `pass` never ends a step here; every other outcome is in the table.
        self.assertEqual(sorted({outcome for outcome, _ in VERDICTS} | {'pass'}), sorted(outcomes.VERDICT_OUTCOMES))
        for step in ('smoke', 'run'):
            for outcome, reason in VERDICTS:
                with self.subTest(step=step, outcome=outcome, reason=reason):
                    text = self.advice(step, outcome, reason)
                    if reason == 'repeated_tool_call' or (step, outcome, reason) == ('smoke', 'agent_incomplete', 'completed'):
                        self.assertIn(TOOL_CALLS, text)
                    elif reason == 'check-target-missing':
                        self.assertEqual(text, 'The directory that the check needs is not in the workspace any more.')
                    elif outcome == 'check_failed':
                        self.assertIn(os.path.join('/runs/one', 'stage-1') + os.sep, text)
                    elif reason in reasons.CODES:
                        self.assertEqual(text, diagnostics.default_remedy(reason))
                    else:
                        self.assertEqual(text, '')  # the status of the run is all there is to say
                    self.assertNotRegex(text, r'\{\w+\}')  # a place that nothing filled is shown as <name>
                    if reason != 'docker-error':
                        self.assertNotIn(DOCKER_TEXT, text)

    def test_the_docker_text_is_for_docker_codes_only(self):
        self.assertEqual(diagnostics.remedy('completed'), '')
        self.assertEqual(diagnostics.remedy(''), '')
        self.assertEqual(diagnostics.remedy('docker-error'), DOCKER_TEXT)
        self.assertEqual(self.advice('smoke', 'blocked', 'docker-error'), DOCKER_TEXT)

    def test_only_a_missing_tool_names_the_section_about_tool_calls(self):
        cut = stage_errors(stop='length')
        reasoned = stage_errors(text=False)
        for name, errors in (('cut last answer', cut), ('reasoning only', reasoned), ('clean', stage_errors())):
            with self.subTest(name):
                self.assertEqual(errors, [] if name == 'clean' else ['Final segment did not complete cleanly'])
                self.assertEqual(self.advice('smoke', 'agent_incomplete', 'completed', agents=[{'errors': errors}]), '')
        for name, errors in (('one of three', stage_errors(used=['read'])), ('none', stage_errors(used=[], stop='length'))):
            with self.subTest(name):
                self.assertIn('Required successful tool missing: bash', errors)
                self.assertIn(TOOL_CALLS, self.advice('smoke', 'agent_incomplete', 'completed', agents=[{'errors': errors}]))

    def test_a_record_of_another_shape_names_no_section(self):
        missing = 'Required successful tool missing: bash'
        for agents in ([], 'text', 7, {}, [None], [7], [{}], [{'errors': None}], [{'errors': missing}], [{'errors': [None, 7]}]):
            with self.subTest(agents=agents):
                self.assertEqual(self.advice('smoke', 'agent_incomplete', 'completed', agents=agents), '')
        self.assertEqual(quickstart.failed_advice('smoke', {'verdict': {'outcome': 'agent_incomplete'}}, 'completed'), '')

    def test_a_failed_check_without_a_stage_or_a_run_names_no_logs(self):
        self.assertEqual(self.advice('run', 'check_failed', 'task_fail', stage=None), '')
        self.assertEqual(quickstart.failed_advice('run', {'verdict': {'outcome': 'check_failed', 'stage': 'stage-1'}},
                                                  'task_fail'), '')

    def test_the_section_that_is_named_is_in_the_page(self):
        self.assertIn(f'\n## {TOOL_CALLS}\n', (ROOT / 'references/TROUBLESHOOTING.md').read_text())


def keep_output_settings(case):
    """The command line leaves its output settings behind; the next test must find them as they were."""
    patcher = mock.patch.dict(lab.OUTPUT)
    patcher.start()
    case.addCleanup(patcher.stop)


class QuickstartAdviceTests(test_quickstart.QuickstartCase):
    def setUp(self):
        super().setUp()
        keep_output_settings(self)

    def stopped(self, step, outcome, reason, stage, *argv, errors=(), checks='fail'):
        result = test_quickstart.run_result('FAIL', 1, stage, reason, checks=checks, run_dir='/runs/unit')
        result['verdict']['outcome'] = outcome
        result['agents'] = [{'name': 'smoke-agent', 'errors': list(errors)}]
        self.host.results[step] = (1, result)
        code, out, err = self.quickstart('--base-url', test_quickstart.BASE, '--yes', *argv)
        self.assertEqual(code, 1, err)
        return out, err

    def remedy_line(self, err):
        line, = [line for line in err.splitlines() if line.startswith('Remedy: ')]
        self.assertNotIn('docker info', line)
        self.assertIn('status --run /runs/unit`', line)
        return line

    def test_a_smoke_without_tool_calls_names_the_section_about_them(self):
        _, err = self.stopped('smoke', 'agent_incomplete', 'completed', 'agent-1-smoke-agent',
                              errors=stage_errors(used=['read']))
        line = self.remedy_line(err)
        self.assertIn(TOOL_CALLS, line)
        self.assertIn('TROUBLESHOOTING.md', line)

    def test_a_smoke_whose_tools_all_worked_names_only_the_status(self):
        _, err = self.stopped('smoke', 'agent_incomplete', 'completed', 'agent-1-smoke-agent', checks='pass',
                                errors=stage_errors(stop='length'))
        self.assertIn('ended the run (completed); the checks passed', err)
        self.assertTrue(self.remedy_line(err).startswith('Remedy: Inspect the run with `'))

    def test_quickstart_preserves_the_cut_stage_and_uses_saved_cap_advice(self):
        stage = 'agent-2-reviewer'
        result = test_quickstart.run_result('FAIL', 1, stage, 'completed')
        result['verdict']['outcome'] = 'agent_incomplete'
        result['reply_cap_source'] = 'saved-environment'
        evidence = {'unsuccessful_messages': ['length'], 'requested_reply_cap': 1024,
                    'length_stop_output_tokens': [1024], 'final_text': 'synthetic partial reply'}
        result['agents'] = [{'logs': stage, 'process': {'segments': [{'evidence': evidence}]}}]
        self.host.results['run'] = (1, result)
        code, out, err = self.quickstart('--base-url', test_quickstart.BASE, '--yes', '--format', 'json')
        self.assertEqual(code, 1, err)
        failure, report = json.loads(err), json.loads(out)
        self.assertEqual((failure['reason'], report['status']), ('completed', 'FAIL'))
        self.assertIn('the checks passed', failure['message'])
        self.assertIn('agent-2-reviewer: The provider cut a reply', failure['message'])
        self.assertIn('env save --max-tokens', failure['remedy'])
        self.assertEqual(report['reply_diagnostics'][0]['requested_reply_cap'], 1024)
        self.assertNotIn('synthetic partial reply', out + err)

    def test_a_failed_check_names_the_directory_of_its_logs(self):
        _, err = self.stopped('run', 'check_failed', 'task_fail', 'check-1-acceptance')
        line = self.remedy_line(err)
        self.assertIn(os.path.join('/runs/unit', 'check-1-acceptance') + os.sep, line)
        self.assertNotIn(TOOL_CALLS, line)

    def test_another_reason_names_the_status_and_nothing_else(self):
        _, err = self.stopped('run', 'turn_limit', 'turn_limit', 'agent-1-implementer')
        self.assertTrue(self.remedy_line(err).startswith('Remedy: Inspect the run with `'))

    def test_the_document_and_the_failure_object_carry_the_same_advice(self):
        out, err = self.stopped('smoke', 'agent_incomplete', 'completed', 'agent-1-smoke-agent', '--format', 'json',
                                errors=stage_errors(used=[]))
        remedy = json.loads(out)['remedy']
        self.assertIn(TOOL_CALLS, remedy)
        self.assertEqual(json.loads(err)['remedy'], remedy)


class ExampleCommandTests(unittest.TestCase):
    def test_no_example_needs_a_program_that_the_core_image_lacks(self):
        for row in reasons.TABLE:
            self.assertNotIn('pytest', row.remedy, row.code)
        for command in ('delegate', 'init-plan', 'quickstart', 'run'):
            with self.subTest(command=command), contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
                lab.parser().parse_args([command, '--help'])
            self.assertNotIn('pytest', out.getvalue())
        self.assertNotIn('pytest -q', (ROOT / 'references/PROJECTS.md').read_text())

    def test_the_check_that_the_remedies_show_is_a_command_that_runs(self):
        shown = {code: re.search(r'--check "([^"]+)"', reasons.remedy(code))[1] for code in ('check-required', 'check-invalid')}
        self.assertEqual(set(shown.values()), {'python3 -m unittest discover -s tests'})
        words = [sys.executable, *shlex.split(shown['check-required'])[1:]]
        for body, passes in (('assert True', True), ('self.fail()', False)):
            with self.subTest(passes=passes), tempfile.TemporaryDirectory() as directory:
                tests = Path(directory) / 'tests'
                tests.mkdir()
                (tests / 'test_one.py').write_text('import unittest\nclass One(unittest.TestCase):\n'
                                                   f'    def test_one(self):\n        {body}\n')
                done = subprocess.run(words, cwd=directory, capture_output=True, timeout=60,
                                      env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
                self.assertEqual(done.returncode == 0, passes, done.stderr)

    def test_a_project_without_a_default_check_is_shown_the_same_command(self):
        keep_output_settings(self)
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.dict(os.environ, {'HOME': directory, 'PI_LAB_NO_DEFAULTS': '1'}):
            code = lab.cli(['init-plan', '--project', directory, '--task', 'x', '--output', os.path.join(directory, 'p.json')])
        self.assertEqual(code, 2)
        self.assertIn('--check "python3 -m unittest discover -s tests"', err.getvalue())


class SavedServerCase(test_quickstart.QuickstartCase):
    """A saved environment that no session has confirmed, and a project with a test."""

    def setUp(self):
        super().setUp()
        keep_output_settings(self)
        empty = self.directory / 'empty'
        empty.mkdir()
        os.environ['PATH'] = str(empty)
        self.project = self.directory / 'project'
        (self.project / 'tests').mkdir(parents=True)
        (self.project / 'tests/test_one.py').write_text('')
        lab_env.save_environment({'base_url': test_quickstart.BASE, 'model': 'unit-model', 'api_key_env': 'PI_API_KEY',
                                  'context_window': 32768, 'max_tokens': 4096})

    def command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.cli(list(argv))
        return code, out.getvalue(), err.getvalue()

    def commands(self):
        demo = ROOT / 'examples/python-project'
        plan = ROOT / 'assets/python-feature.plan.json'
        return {'env status': ('env', 'status'),
                'delegate': ('delegate', '--project', str(self.project), '--task', 'x'),
                'run': ('run', '--project', str(demo), '--plan', str(plan)),
                'preflight': ('preflight',), 'smoke': ('smoke',)}


class SessionAdviceTests(SavedServerCase):
    def test_delegate_without_a_session_names_every_step_to_a_confirmed_one(self):
        words = self.commands()['delegate']
        code, _, err = self.command(*words)
        self.assertEqual(code, 2)
        self.assertIn('BLOCKED [missing-session]', err)
        line, = [line for line in err.splitlines() if line.startswith('Remedy: ')]
        for step in ('`quickstart`', '`export PI_LAB_SESSION=', '`env new-session`', '`env status --session ID --no-check`',
                     '`env confirm --session ID`'):
            self.assertIn(step, line)
        code, _, err = self.command(*words, '--format', 'json')
        self.assertEqual((code, 'Remedy: ' + json.loads(err)['remedy']), (2, line))

    def test_a_session_that_has_not_confirmed_keeps_the_remedy_of_the_confirmation(self):
        os.environ['PI_LAB_SESSION'] = 'pl-unit'
        code, _, err = self.command(*self.commands()['delegate'])
        self.assertEqual(code, 11)
        self.assertIn('Remedy: ' + reasons.remedy('environment-needs-confirmation'), err)
        self.assertNotIn('quickstart', err)

    def test_another_error_of_the_session_keeps_its_own_remedy(self):
        os.environ['PI_LAB_SESSION'] = 'not a session'
        code, _, err = self.command(*self.commands()['delegate'])
        self.assertEqual((code, 'BLOCKED [invalid-session]' in err), (2, True), err)
        self.assertNotIn('quickstart', err)

    def test_the_steps_by_hand_pass_the_environment_gate(self):
        code, session, _ = self.command('env', 'new-session')
        session = session.strip()
        self.assertEqual(code, 0)
        self.assertEqual(self.command('env', 'status', '--session', session, '--no-check')[0], 11)
        self.assertEqual(self.command('env', 'confirm', '--session', session)[0], 0)
        past_the_gate = lab.LabError('unit: past the gate', 'image-missing')
        with mock.patch.object(lab_env, 'health_check', return_value={}), \
                mock.patch.object(lab, 'inspect_image', side_effect=past_the_gate):
            code, _, err = self.command(*self.commands()['delegate'], '--session', session)
        self.assertEqual((code, 'BLOCKED [image-missing]' in err), (2, True), err)


class ExitCodeTests(SavedServerCase):
    def test_a_server_that_the_session_has_not_confirmed(self):
        os.environ['PI_LAB_SESSION'] = 'pl-unit'
        expected = {'env status': 11, 'delegate': 11, 'run': 2, 'preflight': 2, 'smoke': 2}
        for name, words in self.commands().items():
            with self.subTest(command=name):
                code, out, err = self.command(*words)
                self.assertEqual(code, expected[name], err)
                if name != 'env status':
                    self.assertIn('BLOCKED [environment-needs-confirmation]', err)
        with self.subTest(command='quickstart'):
            code, _, err = self.command('quickstart')
            self.assertEqual(code, 11, err)
            self.assertIn('BLOCKED [environment-needs-confirmation]', err)

    def test_no_session(self):
        for name, words in self.commands().items():
            with self.subTest(command=name):
                code, out, err = self.command(*words)
                self.assertEqual(code, 2, err)
                if name == 'env status':
                    self.assertEqual(json.loads(out)['reason'], 'missing-session')
                else:
                    reason = 'missing-session' if name == 'delegate' else 'environment-needs-session'
                    self.assertIn(f'BLOCKED [{reason}]', err)

    def test_a_missing_key(self):
        os.environ['PI_LAB_SESSION'] = 'pl-unit'
        self.assertEqual(self.command('env', 'confirm')[0], 0)
        del os.environ['PI_API_KEY']
        for name in ('run', 'preflight', 'smoke'):
            with self.subTest(command=name, endpoint='saved'):
                code, _, err = self.command(*self.commands()[name])
                self.assertEqual((code, 'BLOCKED [environment-broken]' in err), (2, True), err)
        endpoint = str(lab_env.endpoint_path())
        for name in ('run', 'preflight', 'smoke'):
            with self.subTest(command=name, endpoint='file'):
                code, _, err = self.command(*self.commands()[name], '--endpoint', endpoint)
                self.assertEqual((code, 'BLOCKED [missing-secret]' in err), (3, True), err)
        with self.subTest(command='quickstart'), mock.patch.object(lab, 'require_host', side_effect=self.host.require_host):
            code, _, err = self.command('quickstart')
            self.assertEqual((code, 'BLOCKED [missing-secret]' in err), (3, True), err)

    def test_the_key_prompt_asks_only_for_the_key_of_an_endpoint_file(self):
        os.environ['PI_LAB_SESSION'] = 'pl-unit'
        self.assertEqual(self.command('env', 'confirm')[0], 0)
        del os.environ['PI_API_KEY']
        with mock.patch.object(secret_store, 'prompt_secret', side_effect=secret_store.SecretError('unit: not typed')) as asked:
            for name in ('run', 'preflight', 'smoke'):
                words = (*self.commands()[name], '--prompt-secret')
                with self.subTest(command=name, endpoint='saved'):
                    self.assertEqual((self.command(*words)[0], asked.call_count), (2, 0))
                with self.subTest(command=name, endpoint='file'):
                    self.command(*words, '--endpoint', str(lab_env.endpoint_path()))
                    self.assertEqual(asked.call_count, 1)
                    asked.reset_mock()

    def test_the_pages_name_these_codes(self):
        def flat(path):
            return ' '.join((REPO / path).read_text().split())
        page = flat('skill/references/TROUBLESHOOTING.md')
        self.assertIn('`env status` and `delegate` exit with one of these codes (2 without a session ID), and `quickstart` '
                      'uses 10 and 11 the same way. `run`, `smoke` and `preflight` report the same states in their reason, such '
                      'as `environment-needs-confirmation`, and exit 2.', page)
        self.assertIn('It comes from `quickstart`, `run`, `smoke` and `preflight` when a missing key blocks them (with the saved '
                      'environment the last three report `environment-broken` and exit 2 instead)', page)
        self.assertIn('`run`, `smoke` and `preflight` report the same states with their reason and exit 2.',
                      flat('skill/references/AUTOMATION.md'))
        self.assertIn('With the saved environment they report a missing key as `environment-broken` and exit 2.',
                      flat('skill/references/AUTOMATION.md'))
        self.assertIn('With the saved environment the option does not ask, and a missing key is exit 2.',
                      flat('skill/references/AUTOMATION.md'))
        self.assertIn('`missing-session`, `environment-needs-session` (exit code 2), `environment-needs-confirmation` '
                      '(11 from `delegate` and `quickstart`, else 2)', flat('README.md'))


if __name__ == '__main__':
    unittest.main()
