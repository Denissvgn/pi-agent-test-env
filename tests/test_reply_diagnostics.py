"""Replay stored lifecycle events through the runner and its finished-run views."""
import json
from pathlib import Path
import unittest

from test_automation_fields import PLAN, own_harness
from test_verdict import agent, record
import reply_diagnostics
import segments


class ReplyDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.harness = own_harness(self)
        agents = [*PLAN['agents'], {'name': 'reviewer', 'prompt': 'Review the work',
                                   'access': 'ro', 'require_tools': ['read']}]
        self.harness.plan.write_text(json.dumps({**PLAN, 'agents': agents}))

    def run_review(self, mode, *, output='text', check_outcome=None):
        host = self.harness
        env = {'FAKE_DOCKER_REVIEWER_REPLY': mode}
        if check_outcome is not None:
            env['FAKE_DOCKER_STAGE_OUTCOMES'] = json.dumps({'oracle': check_outcome})
        command = host.command('run', '--format', output, '--project', host.root / 'project',
                               '--plan', host.plan, '--results-dir', host.results, *host.common(),
                               env=env)
        result = json.loads(command.stdout)
        root = Path(result['run_dir'])
        self.assertEqual(result, json.loads((root / 'result.json').read_text()))
        return command, result, root

    def views(self, root):
        text = self.harness.command('status', '--run', root)
        structured = self.harness.command('status', '--run', root, '--format', 'json')
        report = self.harness.command('report', '--run', root, '--results-dir', self.harness.results)
        for result in (text, structured, report):
            self.assertEqual(result.returncode, 0, result.stderr)
        return text.stdout, json.loads(structured.stdout), report.stdout

    def test_cut_reviewer_with_good_checks_and_cut_followed_by_success(self):
        for mode, observed in (('cut', 1024), ('cut-then-stop', 768), ('cut-zero', 0)):
            with self.subTest(mode=mode):
                command, result, root = self.run_review(mode)
                self.assertEqual((command.returncode, result['status'], result['exit_code']), (1, 'FAIL', 1))
                self.assertEqual(result['schema'], 2)
                self.assertEqual(result['invocation']['status'], 'invalid')
                self.assertEqual(result['verdict'], {
                    'schema': 1, 'outcome': 'agent_incomplete', 'attribution': 'model',
                    'phase': 'agent', 'stage': 'agent-2-reviewer', 'reason': 'completed', 'exit_code': 1})
                self.assertEqual(result['task_result']['status'], 'pass')
                evidence = result['agents'][1]['process']['segments'][0]['evidence']
                self.assertTrue(evidence['protocol_valid'], evidence['errors'])
                self.assertFalse(evidence['completion_verified'])
                self.assertEqual(evidence['unsuccessful_messages'], ['length'])
                self.assertEqual(evidence['length_stop_output_tokens'], [observed])
                self.assertEqual(evidence['requested_reply_cap'], 1024)
                if mode == 'cut-then-stop':
                    self.assertNotEqual(evidence['final_text'], 'synthetic partial reply')
                    self.assertNotIn('No successful final assistant/process completion', evidence['policy_errors'])

                status, status_json, report = self.views(root)
                for text in (command.stderr, status, report):
                    for expected in ('agent-2-reviewer', 'stop reason length', 'Requested reply cap: 1024 tokens',
                                     f'Reported output at the cut: {observed} tokens',
                                     'endpoint file' if mode == 'cut' else 'remaining context'):
                        self.assertIn(expected, text)
                    self.assertNotIn('synthetic partial reply', text)
                self.assertIn('the checks passed', command.stderr)
                self.assertIn('the checks passed', status)
                self.assertIn('| `oracle` | `pass` |', report)
                self.assertEqual(status_json['verdict'], result['verdict'])
                self.assertEqual(status_json['task_result']['status'], 'pass')
                self.assertEqual(status_json['reply_diagnostics'], reply_diagnostics.findings(result))

    def test_report_keeps_the_reply_diagnostic_when_docker_refuses_the_check(self):
        command, result, root = self.run_review('cut', check_outcome='refused')
        self.assertEqual(command.returncode, 1, command.stderr)
        verdict = result['verdict']
        self.assertEqual((verdict['outcome'], verdict['attribution'], verdict['phase'], verdict['reason']),
                         ('infrastructure_fault', 'infrastructure', 'check', 'docker-error'))
        _, _, report = self.views(root)
        outcome = report.split('## Outcome\n', 1)[1].split('\n## ', 1)[0]
        for expected in ('| Failing stage | `check-1-oracle` |', '| Container started | `False` |',
                         '| Run exit code | `1` |', 'Stage `agent-2-reviewer`.', 'stop reason length',
                         'Requested reply cap: 1024 tokens', 'Reported output at the cut: 1024 tokens'):
            self.assertIn(expected, outcome)

    def test_empty_missing_tool_and_normal_completion(self):
        for mode, kind, expected in (
                ('empty', 'empty_final_reply', 'contained no answer text'),
                ('missing-tool', 'required_tool_missing', 'did not complete all required tool calls'),
                ('normal', None, '')):
            with self.subTest(mode=mode):
                command, result, root = self.run_review(mode)
                status, status_json, report = self.views(root)
                self.assertEqual(command.returncode, int(bool(kind)))
                if kind:
                    self.assertEqual([row['kind'] for row in status_json['reply_diagnostics']], [kind])
                    for text in (command.stderr, status, report):
                        self.assertIn(expected, text)
                        self.assertNotIn('stop reason length', text)
                        self.assertNotIn('Requested reply cap', text)
                else:
                    self.assertEqual(result['status'], 'PASS')
                    self.assertNotIn('reply_diagnostics', status_json)
                    for text in (command.stderr, status, report):
                        self.assertNotIn('stop reason length', text)
                        self.assertNotIn('Requested reply cap', text)
                self.assertEqual(result['task_result']['status'], 'pass')

    def test_legacy_record_without_token_limit(self):
        command, result, root = self.run_review('cut', output='json')
        self.assertEqual(command.returncode, 1)
        self.assertEqual(command.stderr, '')
        result.pop('reply_cap_source')
        result.pop('task_result')
        result['endpoint'].pop('max_tokens')
        evidence = result['agents'][1]['process']['segments'][0]['evidence']
        evidence.pop('requested_reply_cap')
        evidence.pop('length_stop_output_tokens')
        process = result['agents'][1]['process']
        process['evidence'] = evidence
        process.pop('segments')
        for name in ('result.json', 'summary.json'):
            (root / name).write_text(json.dumps(result))
        status, status_json, report = self.views(root)
        for text in (status, report):
            self.assertIn('Requested reply cap: unknown', text)
            self.assertNotIn('Reported output at the cut', text)
            self.assertNotIn('synthetic partial reply', text)
        row, = status_json['reply_diagnostics']
        self.assertIsNone(row['requested_reply_cap'])
        self.assertEqual(row['reported_output_tokens'], [])
        self.assertIn('the check outcome was not recorded', status)
        self.assertNotIn('the checks failed', status)

    def test_authorized_continuation_does_not_clear_length_stop(self):
        first = {'segment_id': 'before', 'ordinal': 1, 'session_id': 'session',
                 'process': {'interrupts_applied': ['directive'], 'cleanup_confirmed': True},
                 'evidence': {'session_id': 'session', 'unsuccessful_messages': ['length'],
                              'policy_errors': ['Unsuccessful assistant messages retained']}}
        last = {'segment_id': 'after', 'ordinal': 2, 'session_id': 'session',
                'continues_segment_id': 'before', 'command_id': 'directive', 'session_sha256': 'fixture',
                'process': {'cleanup_confirmed': True}, 'evidence': {
                    'session_id': 'session', 'agent_invocation_verified': True, 'identity_verified': True}}
        aggregate = segments.aggregate([first, last], 'fixture-model', [], {'directive'})
        self.assertEqual(aggregate['invocation_status'], 'invalid')
        run = record(agents=[agent('reviewer', evidence=aggregate, segments=[first, last])])
        row, = reply_diagnostics.findings(run)
        self.assertEqual((row['stage'], row['stop_reason']), ('agent-1-reviewer', 'length'))
