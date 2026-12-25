"""Serial experiments during an outage. Synthetic attempts; no Docker, Pi or model."""
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest import mock

from test_experiments import ControlledFixture, experiments, lab
import comparisons


class OutageTests(ControlledFixture):
    def runner(self, seen, reasons=()):
        """Block the trial at each index that has a reason before its agent; the others pass."""
        base = self.controlled_runner([])
        def run(args, initial_record):
            index = len(seen)
            seen.append(args)
            reason = dict(reasons).get(index)
            if reason is None:
                return base(args, initial_record)
            args.lock_file = str(self.root / 'fixture-core.lock')
            def body(a, attempt, smoke):
                attempt.record['infrastructure']['phase'] = 'preflight'
                raise lab.LabError('Synthetic outage', reason)
            with mock.patch.object(lab, '_execute_suite', side_effect=body):
                return lab.run_suite(args, initial_record=initial_record)
        return run

    def primary(self):
        return [row['primary_attempt_id'] for row in experiments.ledger_rows(self.root / 'prepared', lab)]

    def test_an_outage_pauses_the_matrix_and_the_rest_runs_on_resume(self):
        for reason in experiments.PAUSE_REASONS:
            with self.subTest(reason=reason):
                self.prepare()
                root = self.root / 'prepared'
                seen = []
                result = experiments.execute(root, lab, runner=self.runner(seen, {1: reason}))
                self.assertEqual(len(seen), 2)
                self.assertEqual({k: v for k, v in result.items() if k != 'experiment_id'},
                                 {'schema': 1, 'status': 'blocked', 'planned': 4, 'completed_this_call': 2, 'passed_this_call': 1,
                                  'blocked_this_call': 1, 'agent_not_started_this_call': 1, 'paused_by': reason, 'exit_code': 2})
                resumed = experiments.execute(root, lab, resume=True, runner=self.runner([]))
                self.assertEqual((resumed['status'], resumed['passed_this_call'], resumed['exit_code']), ('completed', 2, 0))
                self.assertNotIn('paused_by', resumed)
                __import__('shutil').rmtree(root)

    def test_another_block_before_the_agent_is_counted_and_does_not_pause(self):
        self.prepare()
        result = experiments.execute(self.root / 'prepared', lab, runner=self.runner([], {0: 'model-not-found'}))
        self.assertEqual((result['status'], result['completed_this_call'], result['agent_not_started_this_call'],
                          result['exit_code']), ('completed', 4, 1, 0))

    def test_stop_policy_still_halts(self):
        self.definition['policies']['on_failure'] = 'stop'
        self.write('experiment.json', self.definition)
        self.prepare()
        result = experiments.execute(self.root / 'prepared', lab, runner=self.runner([], {0: 'endpoint-unreachable'}))
        self.assertEqual((result['status'], result['exit_code']), ('halted', 1))

    def test_a_retry_replaces_only_an_attempt_without_an_agent(self):
        self.definition['policies']['max_attempts'] = 3
        self.write('experiment.json', self.definition)
        self.prepare()
        root = self.root / 'prepared'
        experiments.execute(root, lab, runner=self.runner([], {0: 'endpoint-unreachable'}))
        cell = experiments.verify(root, lab)[1]['cells'][0]
        # Blocked again: no attempt had an agent, so the first one stays primary.
        experiments.execute(root, lab, resume=True, retry_trial=cell['trial_id'],
                            runner=self.runner([], {0: 'endpoint-unreachable'}))
        first, second = experiments.attempt_intents(root, cell)
        self.assertEqual(self.primary()[0], first['attempt_id'])
        experiments.execute(root, lab, resume=True, retry_trial=cell['trial_id'], runner=self.runner([]))
        third = experiments.attempt_intents(root, cell)[2]
        self.assertEqual(self.primary()[0], third['attempt_id'])
        self.assertEqual(third['retry_of_attempt_id'], second['attempt_id'])

    def test_primary_index_never_looks_at_a_result_with_an_agent(self):
        blocked = {'status': 'BLOCKED', 'invocation': {'status': 'not_started', 'attempted_stages': 0}, 'agents': []}
        failed = {'status': 'FAIL', 'invocation': {'status': 'invalid', 'attempted_stages': 1}, 'agents': []}
        launched = {**blocked, 'invocation': {'status': 'not_started', 'attempted_stages': 1}}
        passed = {'status': 'PASS', 'invocation': {'status': 'verified', 'attempted_stages': 1}, 'agents': [{}]}
        interrupted = {**blocked, 'status': 'INTERRUPTED'}
        for results, wanted in (([], 0), ([interrupted, passed], 0), ([failed, passed], 0), ([launched, passed], 0), ([blocked, failed, passed], 1),
                                ([blocked, blocked, passed], 2), ([blocked, blocked], 0), ([blocked, None], 1), ([None, passed], 0)):
            with self.subTest(results=results):
                self.assertEqual(experiments.primary_index(results), wanted)

    def test_the_lock_wait_reaches_every_trial_and_the_recovery(self):
        self.prepare()
        root = self.root / 'prepared'
        seen = []
        experiments.execute(root, lab, runner=self.runner(seen, {0: 'host-admission-busy'}), lock_wait_seconds=7)
        with mock.patch.object(experiments, 'reconcile', wraps=experiments.reconcile) as reconcile:
            experiments.execute(root, lab, resume=True, runner=self.runner(seen), lock_wait_seconds=7)
        self.assertEqual([args.lock_wait_seconds for args in seen], [7] * 4)
        self.assertEqual(reconcile.call_args.args[-1], 7)

    def test_the_commands_pass_the_lock_wait_on(self):
        for op in ('experiment-run', 'experiment-resume'):
            for argv, wanted in (([], 0), (['--lock-wait-seconds', '9'], 9)):
                with self.subTest(op=op, wanted=wanted), contextlib.redirect_stdout(io.StringIO()), \
                        mock.patch.object(experiments, 'execute', return_value={'exit_code': 0}) as execute:
                    experiments.command(lab.parser().parse_args([op, '--experiment', 'x', *argv]), lab)
                    self.assertEqual(execute.call_args.kwargs['lock_wait_seconds'], wanted)

    def test_a_parallel_experiment_gets_the_lock_wait(self):
        self.prepare()
        metadata = self.root / 'prepared/experiment.json'
        value = json.loads(metadata.read_text())
        import parallel_execution
        with mock.patch.object(experiments, 'verify'), \
                mock.patch.object(experiments, 'read_json', return_value={**value, 'schema': 2}), \
                mock.patch.object(parallel_execution, 'execute') as execute:
            experiments.execute(self.root / 'prepared', lab, lock_wait_seconds=11)
        self.assertEqual(execute.call_args.args[-1], 11)

    def test_a_serial_experiment_freezes_endpoint_only_and_refuses_native_budgets(self):
        self.definition['execution']['network'] = 'endpoint-only'
        self.write('experiment.json', self.definition)
        self.prepare()
        root = self.root / 'prepared'
        metadata, matrix = experiments.verify(root, lab)
        args = experiments.trial_args(root, metadata, matrix['cells'][0], lab, None)
        self.assertEqual(args.network, 'endpoint-only')
        self.definition['budgets'].update(max_tool_calls=5, reporting_reserve_calls=1, reporting_reserve_seconds=1)
        self.write('experiment.json', self.definition)
        with self.assertRaises(lab.LabError) as caught:
            self.validate()
        self.assertEqual(caught.exception.reason, 'feature-conflict')

    def test_an_endpoint_that_cannot_be_relayed_is_refused_at_validation(self):
        self.definition['execution']['network'] = 'endpoint-only'
        for base in ('http://127.0.0.1:1/v1', 'http://localhost:1/v1', 'https://192.0.2.1/v1'):
            self.write('endpoint.json', {**self.endpoint, 'base_url': base})
            with self.subTest(base=base), self.assertRaises(lab.LabError) as caught:
                self.validate(self.definition)
            self.assertEqual(caught.exception.reason, 'egress-route-unsupported')

    def test_an_unconfirmed_relay_removal_blocks_until_the_recovery(self):
        self.prepare()
        root = self.root / 'prepared'
        base = self.controlled_runner([])
        def run(args, initial_record):
            initial_record['network'] = {'mode': 'endpoint-only', 'cleanup': {'confirmed': False}}
            return base(args, initial_record)
        result = experiments.execute(root, lab, runner=run)
        self.assertEqual((result['status'], result['completed_this_call'], result['exit_code']), ('blocked', 1, 2))
        cleanup = mock.Mock(return_value=[{'cleanup': 'synthetic_confirmed'}])
        resumed = experiments.execute(root, lab, resume=True, runner=self.runner([]), cleanup=cleanup)
        cleanup.assert_called_once()
        self.assertEqual((resumed['status'], resumed['completed_this_call']), ('completed', 3))

    def test_a_failure_after_the_agent_started_does_not_pause(self):
        self.prepare()
        base = self.controlled_runner([])
        def run(args, initial_record):
            initial_record['infrastructure']['reason'] = 'endpoint-unreachable'
            return base(args, initial_record)
        self.assertEqual(experiments.execute(self.root / 'prepared', lab, runner=run)['completed_this_call'], 4)

    def test_the_image_check_and_the_recovery_wait_for_the_lease(self):
        self.prepare()
        root = self.root / 'prepared'
        class Asked(Exception):
            pass
        with mock.patch.object(experiments.platform, 'machine', return_value='arm64'), \
                mock.patch.object(experiments.resources, 'admission_lock', side_effect=Asked) as lock:
            with self.assertRaises(Asked):
                experiments.execute(root, lab, lock_wait_seconds=13)
            self.assertEqual(lock.call_args.args[1], 13)
            metadata, matrix = experiments.verify(root, lab)
            experiments.reserve_attempt(root, metadata, matrix['cells'][0])
            with self.assertRaises(Asked):
                experiments.reconcile(root, metadata, matrix, lab, None, 14)
            self.assertEqual(lock.call_args.args[1], 14)

    def test_every_parallel_executor_waits_for_the_lease(self):
        import ast
        for name in ('parallel_execution', 'indexed_parallel', 'application_parallel_execution'):
            tree = ast.parse((Path(experiments.__file__).parent / (name + '.py')).read_text())
            waits = [ast.unparse(node.args[1]) for node in ast.walk(tree)
                     if isinstance(node, ast.Call) and ast.unparse(node.func) == 'resources.admission_lock']
            self.assertEqual(waits, ['lock_wait_seconds'], name)

    def test_call_counts(self):
        blocked = {'status': 'BLOCKED', 'invocation': {'status': 'not_started', 'attempted_stages': 0}, 'agents': []}
        started = {'status': 'BLOCKED', 'invocation': {'status': 'invalid', 'attempted_stages': 1}, 'agents': []}
        self.assertEqual(experiments.call_counts([blocked, started, {'status': 'PASS'}]),
                         {'passed_this_call': 1, 'blocked_this_call': 2, 'agent_not_started_this_call': 1})


class ComparisonTests(unittest.TestCase):
    def test_a_replaced_blocked_attempt_is_reported_and_is_no_retry_cohort(self):
        from test_comparisons import expected, record, row
        blocked = record(status='BLOCKED')
        blocked['infrastructure']['status'] = 'failed'
        blocked['invocation']['status'] = 'not_started'
        blocked['scoring']['status'] = 'skipped'
        blocked['task_result'] = {'status': 'unknown', 'score': None}
        rows = [row('baseline', 0, blocked, retry=record()), row('candidate', 0, record(0, 'FAIL'), retry=record())]
        rows[0]['primary_attempt_id'] = rows[0]['attempts'][1]['attempt_id']
        report = comparisons.comparison({'experiment_id': 'synthetic', 'name': 'outage', 'baseline': 'baseline', 'repetitions': 1},
                                        rows, {r['trial_id']: expected() for r in rows})
        groups = report['cases'][0]['variants']
        for name, successful, replaced, cohort in (('baseline', 1, 1, 0), ('candidate', 0, 0, 1)):
            with self.subTest(variant=name):
                counts = groups[name]['counts']
                self.assertEqual((counts['successful'], counts.get('blocked_attempts_replaced', 0), counts['retries'],
                                  groups[name]['cohorts']['retries']['attempts']), (successful, replaced, 1, cohort))
        self.assertEqual(report['cases'][0]['pairs'][0]['score_differences']['mean'], -1)


if __name__ == '__main__':
    unittest.main()
