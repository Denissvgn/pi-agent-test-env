"""Launch refusals and child exits through the CLI with a local Docker double."""
import json
from pathlib import Path
import tempfile
import unittest

import fake_docker


PLAN = {
    'schema': 1,
    'setup': [{'name': 'prepare', 'argv': ['true']}],
    'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
    'checks': [{'name': 'oracle', 'argv': ['true']}, {'name': 'second', 'argv': ['true']}],
}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}


class ContainerLaunchTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.home = self.root / 'home'
        self.project = self.root / 'project'
        secrets = self.root / 'secrets'
        for directory in (self.home, self.project, secrets):
            directory.mkdir(mode=0o700)
        (self.project / 'SPEC.md').write_text('Synthetic specification')
        (self.root / 'plan.json').write_text(json.dumps(PLAN))
        (self.root / 'endpoint.json').write_text(json.dumps(ENDPOINT))
        _, self.state, self.environment = fake_docker.install(self.root)
        self.environment.update(FIXTURE_ENDPOINT_API_KEY='fixture-key-0123456789abcdef',
                                PI_LAB_SECRETS_DIR=str(secrets))
        self.common = ['--results-dir', 'results', '--lock-file', 'lease', '--format', 'json']
        self.run_args = ['run', '--project', 'project', '--plan', 'plan.json', '--endpoint', 'endpoint.json']

    def cli(self, *args):
        return fake_docker.run_command_line(args, home=self.home, cwd=self.root, environment=self.environment)

    def execute(self, outcomes, *args):
        self.environment['FAKE_DOCKER_STAGE_OUTCOMES'] = json.dumps(outcomes or {'all': 'pass'})
        calls = self.state / 'launches.jsonl'
        calls.unlink(missing_ok=True)
        completed = self.cli(*(args or self.run_args), *self.common)
        result = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, result['exit_code'], completed.stderr)
        root = Path(result['run_dir'])
        self.assertEqual(result, json.loads((root / 'result.json').read_text()))
        return completed, result, root, [row['operation'][0] for row in fake_docker.read_lines(calls)]

    def assert_next_admitted(self, agents=1):
        self.assertEqual(list(self.state.glob('pi-lab-*.json')), [])
        _, result, _, launches = self.execute({})
        self.assertEqual((result['status'], result['verdict']['outcome']), ('PASS', 'pass'))
        self.assertEqual(result['invocation'], {'status': 'verified', 'attempted_stages': agents})
        self.assertEqual(launches, ['probe', 'boundary', 'preflight', 'check', *(['agent'] * agents), 'check', 'check'])
        self.assertEqual(list(self.state.glob('pi-lab-*.json')), [])

    def test_refusals_report_the_exact_phase_and_stop_dispatch(self):
        cases = [
            ('probe', 'image', 'image-probe', 1, 'refused', 125),
            ('boundary', 'preflight', 'boundary', 2, 'refused', 125),
            ('preflight', 'preflight', 'preflight', 3, 'refused', 125),
            ('prepare', 'setup', 'setup-1-prepare', 4, 'refused', 125),
            ('agent', 'agent', 'agent-1-dev', 5, 'refused', 125),
            ('oracle', 'check', 'check-1-oracle', 6, 'refused', 125),
            ('prepare', 'setup', 'setup-1-prepare', 4, 'created-exit1', 1),
            ('oracle', 'check', 'check-1-oracle', 6, 'created-exit1', 1),
        ]
        for operation, phase, label, launches, behavior, process_code in cases:
            with self.subTest(operation=operation, behavior=behavior):
                completed, result, root, operations = self.execute({operation: behavior})
                check = phase == 'check'
                status, exit_code, outcome = ('FAIL', 1, 'infrastructure_fault') if check else ('BLOCKED', 2, 'blocked')
                self.assertEqual(len(operations), launches)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['invocation'], {'status': 'verified' if check else 'not_started',
                                                        'attempted_stages': int(check)})
                process = (json.loads(next((root / 'image-probes').glob('*.json')).read_text())['process']
                           if phase == 'image' else json.loads((root / label / 'process.json').read_text()))
                self.assertEqual(process, result['last_process'])
                self.assertEqual((process['started'], process['launch_failure'], process['cleanup_confirmed'],
                                  process['exit_code'], process['termination_reason']),
                                 (False, 'docker-error', True, process_code, 'not_started'))
                self.assertEqual(process['launch_evidence'],
                                 'container-never-started' if behavior == 'created-exit1' else 'container-id-not-issued')
                self.assertEqual(process['docker_exit_code'], process_code)
                self.assertEqual(result['termination'],
                                 {'reason': 'not_started', 'trigger': None, 'process_exit_code': process_code})
                self.assertEqual(result['verdict'], {'schema': 1, 'outcome': outcome, 'attribution': 'infrastructure',
                                                     'phase': phase, 'stage': label, 'reason': 'docker-error',
                                                     'exit_code': exit_code})
                failure = json.loads(completed.stderr)
                for evidence in (failure, result['infrastructure']):
                    self.assertEqual((evidence['reason'], evidence['phase']), ('docker-error', phase))
                self.assertEqual((failure['status'], failure['exit_code']), (status, exit_code))
                if check:
                    self.assertEqual([row['status'] for row in result['scoring']['results']], ['error', 'skipped'])
                    self.assertFalse((root / 'check-2-second').exists())
                report = self.cli('report', '--run', str(root))
                self.assertEqual(report.returncode, 0, report.stderr)
                for row in (f'| Failing phase | `{phase}` |', f'| Failing stage | `{label}` |',
                            '| Reason | `docker-error` |', '| Container started | `False` |',
                            f'| Process exit code | `{process_code}` |', f'| Run exit code | `{exit_code}` |'):
                    self.assertIn(row, report.stdout)
                self.assert_next_admitted()

    def test_browser_refusal_names_the_isolation_probe(self):
        _, result, root, launches = self.execute({'browser': 'refused'}, *self.run_args, '--profile', 'browser')
        self.assertEqual(launches, ['probe', 'boundary', 'preflight', 'browser'])
        self.assertEqual((result['verdict']['phase'], result['verdict']['stage'], result['verdict']['reason']),
                         ('preflight', 'browser', 'docker-error'))
        self.assertIs(json.loads((root / 'browser/process.json').read_text())['started'], False)
        self.assert_next_admitted()

    def test_created_but_never_started_is_a_refusal(self):
        _, result, _, _ = self.execute({'prepare': 'created'})
        process = result['last_process']
        self.assertEqual((process['started'], process['launch_evidence']), (False, 'container-never-started'))
        self.assertEqual((result['verdict']['outcome'], result['verdict']['phase']), ('blocked', 'setup'))
        self.assert_next_admitted()

    def test_daemon_loss_preserves_the_refusal_and_unconfirmed_cleanup(self):
        _, result, _, launches = self.execute({'preflight': 'daemon-offline'})
        self.assertEqual(launches, ['probe', 'boundary', 'preflight'])
        self.assertEqual((result['last_process']['started'], result['last_process']['cleanup_confirmed']), (False, False))
        self.assertEqual(result['termination'], {'reason': 'cleanup_error', 'trigger': 'not_started', 'process_exit_code': 125})
        self.assertEqual((result['verdict']['outcome'], result['verdict']['phase'], result['verdict']['reason']),
                         ('infrastructure_fault', 'preflight', 'docker-daemon-unavailable'))
        # A fresh host with no daemon fails its prerequisite without starting a stage.
        completed = self.cli(*self.run_args, *self.common, '--lock-file', 'unused-lease')
        self.assertEqual(completed.returncode, 2, completed.stderr)
        missing = json.loads(completed.stdout)
        self.assertEqual((missing['infrastructure']['phase'], missing['infrastructure']['reason']),
                         ('host', 'docker-daemon-unavailable'))
        self.assertEqual(missing['termination']['process_exit_code'], None)
        self.assertFalse((Path(missing['run_dir']) / 'stages').exists())
        (self.state / 'daemon-offline').unlink()
        self.assert_next_admitted()

    def test_started_work_keeps_its_outcome_and_releases_admission(self):
        for operation, behavior, expected, phase, process_code in (
                ('oracle', 'exit125', 'check_failed', 'check', 125),
                ('oracle', 'failed', 'check_failed', 'check', 1),
                ('agent', 'incomplete', 'agent_incomplete', 'agent', 0),
                ('agent', 'interrupt', 'cancelled', 'agent', 130),
                ('oracle', 'pass', 'pass', None, 0)):
            with self.subTest(operation=operation, behavior=behavior):
                _, result, _, launches = self.execute({operation: behavior})
                self.assertEqual((result['verdict']['outcome'], result['verdict']['phase']), (expected, phase))
                self.assertEqual(result['verdict']['attribution'],
                                 {'pass': 'none', 'cancelled': 'operator'}.get(expected, 'model'))
                process = (result['last_process'] if expected == 'cancelled' else
                           result['agents' if operation == 'agent' else 'checks'][0]['process'])
                self.assertEqual((process['started'], process['exit_code'], process['cleanup_confirmed']),
                                 (True, process_code, True))
                self.assertNotIn('launch_failure', process)
                self.assertEqual(launches.count('agent'), 1)
                self.assert_next_admitted()

    def test_refused_second_agent_keeps_first_stage_evidence_and_invalidates_invocation(self):
        second = {'name': 'reviewer', 'prompt': 'Review the specification', 'require_tools': ['read']}
        (self.root / 'plan.json').write_text(json.dumps({**PLAN, 'agents': [*PLAN['agents'], second]}))

        completed, result, root, launches = self.execute({'reviewer': 'refused'})

        self.assertTrue(result['sealed'])
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['invocation'], {'status': 'invalid', 'attempted_stages': 1})
        first, = result['agents']
        self.assertEqual((first['name'], first['invocation_verified'], first['errors']), ('dev', True, []))
        evidence = json.loads((root / first['logs'] / 'evidence.json').read_text())
        self.assertTrue(evidence['agent_invocation_verified'])
        first_process = first['process']
        self.assertEqual((first_process['started'], first_process['exit_code'], first_process['cleanup_confirmed']),
                         (True, 0, True))
        refused = json.loads((root / 'agent-2-reviewer' / 'process.json').read_text())
        self.assertEqual(result['last_process'], refused)
        self.assertEqual((refused['started'], refused['launch_failure'], refused['cleanup_confirmed']),
                         (False, 'docker-error', True))
        self.assertEqual(result['termination'], {'reason': 'not_started', 'trigger': None, 'process_exit_code': 125})
        self.assertEqual(result['verdict'], {'schema': 1, 'outcome': 'infrastructure_fault',
                                             'attribution': 'infrastructure', 'phase': 'agent',
                                             'stage': 'agent-2-reviewer', 'reason': 'docker-error', 'exit_code': 1})
        failure = json.loads(completed.stderr)
        self.assertEqual((failure['status'], failure['phase'], failure['reason'], failure['exit_code']),
                         ('FAIL', 'agent', 'docker-error', 1))
        self.assertEqual(result['scoring']['status'], 'skipped')
        self.assertEqual(launches, ['probe', 'boundary', 'preflight', 'check', 'agent', 'agent'])
        registry = self.root / 'lease.registry'
        entries = [registry / (process['ownership_launch_id'] + '.json') for process in (first_process, refused)]
        self.assertEqual([json.loads(entry.read_text())['status'] for entry in entries], ['absent', 'absent'])
        self.assert_next_admitted(agents=2)
        self.assertEqual([json.loads(entry.read_text())['status'] for entry in entries], ['released', 'released'])

    def test_an_agent_launch_refusal_in_text_keeps_dockers_exit_separate(self):
        self.common[-1] = 'text'
        completed, result, _, _ = self.execute({'dev': 'refused'})
        self.assertIn('BLOCKED [docker-error] phase=agent', completed.stderr)
        self.assertEqual((completed.returncode, result['verdict']['exit_code'],
                          result['termination']['process_exit_code']), (2, 2, 125))

    def test_standalone_preflight_uses_the_docker_reason(self):
        self.environment['FAKE_DOCKER_STAGE_OUTCOMES'] = '{"preflight":"created-exit1"}'
        completed = self.cli('preflight', '--endpoint', 'endpoint.json', *self.common)
        report, failure = json.loads(completed.stdout), json.loads(completed.stderr)
        self.assertEqual((completed.returncode, report['reason'], failure['reason'], failure['phase']),
                         (2, 'docker-error', 'docker-error', 'preflight'))
        self.assertEqual((report['process']['started'], report['process']['docker_exit_code']), (False, 1))
        self.assertEqual((report['phase'], report['stage']), ('preflight', 'preflight'))
        self.assertEqual(report['process'], failure['process'])
        self.assert_next_admitted()

    def test_standalone_commands_keep_the_image_probe_refusal_receipt(self):
        for args, document_type in (
                (['preflight', '--endpoint', 'endpoint.json', '--results-dir', 'results'], 'preflight_report'),
                (['ensure-image', '--reuse', 'other-image'], 'image_receipt')):
            for behavior, process_code, launch_evidence in (
                    ('refused', 125, 'container-id-not-issued'),
                    ('created-exit1', 1, 'container-never-started')):
                with self.subTest(command=args[0], behavior=behavior):
                    self.environment['FAKE_DOCKER_STAGE_OUTCOMES'] = json.dumps({'probe': behavior})
                    calls = self.state / 'launches.jsonl'
                    calls.unlink(missing_ok=True)
                    completed = self.cli(*args, '--lock-file', 'lease', '--format', 'json')
                    self.assertEqual(completed.returncode, 2, completed.stderr)
                    report, failure = json.loads(completed.stdout), json.loads(completed.stderr)
                    self.assertEqual(report['document_type'], document_type)
                    for document in (report, failure):
                        self.assertEqual((document['status'], document['reason'], document['phase'],
                                          document['stage'], document['exit_code']),
                                         ('BLOCKED', 'docker-error', 'image', 'image-probe', 2))
                        self.assertTrue(document['remedy'])
                    self.assertEqual(report['process'], failure['process'])
                    process = report['process']
                    self.assertEqual((process['started'], process['launch_failure'], process['launch_evidence'],
                                      process['docker_exit_code'], process['termination_reason'],
                                      process['cleanup_confirmed']),
                                     (False, 'docker-error', launch_evidence, process_code, 'not_started', True))
                    self.assertEqual([row['operation'][0] for row in fake_docker.read_lines(calls)], ['probe'])
                    self.assert_next_admitted()

    def test_standalone_image_refusal_names_the_phase_in_text(self):
        self.environment['FAKE_DOCKER_STAGE_OUTCOMES'] = '{"probe":"refused"}'
        completed = self.cli('ensure-image', '--lock-file', 'lease', '--format', 'text')
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertIn('BLOCKED [docker-error] phase=image', completed.stderr)
        self.assertIs(json.loads(completed.stdout)['process']['started'], False)
