"""The campaign cells of the repeated-tool-call guard and of direct-endpoint transient retries.

Planning, oracles over synthetic records sealed by the runner's own outcome code, and the scripted
service on loopback. No Docker, Pi, model endpoint or real secret store is used.
"""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools/qualification'), str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime'), str(ROOT / 'tests')]
import fixtures
import indexed
import indexed_contract
import outcomes
import ownership_registry
import pi_contract
import release_contracts
import service
from test_indexed_contract import config
from tool_repetition import REPEATED_TOOL_CALL_LIMIT

NEWEST = release_contracts.RELEASES[-1]
RUNS = ('repeated-tool-call', 'changing-results', 'retry-recovered', 'retry-exhausted')
CEILING = {'containers': 1600, 'networks': 256}


def guard_rows(rows):
    return [row for row in rows if row['lane'] in indexed.GUARD_CELLS]


class MatrixTests(unittest.TestCase):
    def test_one_release_holds_the_five_cells_in_collection_b(self):
        for release in pi_contract.TRANSIENT_RETRY_RELEASES:
            with self.subTest(release=release):
                rows = guard_rows(indexed.matrix([release]))
                self.assertEqual([row['id'] for row in rows], ['b-' + release + '-' + kind for kind in indexed.GUARD_CELLS])
                self.assertEqual(len(rows), 5)
                for row in rows:
                    self.assertEqual((row['collection'], row['cells'], row['real_model']), ('B', 1, False))
                    self.assertEqual(row['segments_ceiling'], 1 if row['kind'] in RUNS else 0)
        self.assertEqual(indexed.matrix(), indexed.matrix([NEWEST]))
        self.assertIn(NEWEST, pi_contract.TRANSIENT_RETRY_RELEASES)

    def test_a_release_without_reviewed_retries_plans_no_retry_run(self):
        for release in set(release_contracts.RELEASES) - set(pi_contract.TRANSIENT_RETRY_RELEASES):
            with self.subTest(release=release):
                self.assertEqual([row['kind'] for row in guard_rows(indexed.matrix([release]))],
                                 ['repeated-tool-call', 'changing-results', 'indexed-retries-refused'])

    def test_the_new_counts_and_every_ceiling_for_one_release(self):
        rows = indexed.matrix()
        counts = indexed.campaign_counts(rows)
        whole = indexed.launch_derivation(rows)['whole']
        self.assertEqual((counts['planned_cells'], counts['segments_ceiling'], counts['expected_segments']), (115, 160, 150))
        self.assertEqual((whole['containers'], whole['networks'], whole['segments']), (747, 98, 160))
        self.assertLessEqual(whole['containers'], CEILING['containers'])
        self.assertLessEqual(whole['networks'], CEILING['networks'])
        self.assertLessEqual(whole['containers'] + whole['networks'], ownership_registry.MAX_RECORDS)
        two = indexed.launch_derivation(indexed.matrix(release_contracts.RELEASES[-2:]))['whole']
        self.assertLessEqual(two['containers'], CEILING['containers'])
        self.assertLessEqual(two['networks'], CEILING['networks'])
        with self.assertRaises(indexed.CeilingRefused):
            indexed.launch_derivation(indexed.matrix(['all']))

    def test_the_cells_add_four_direct_runs_one_service_and_no_network(self):
        rows = indexed.matrix()
        without = [row for row in rows if row['lane'] not in indexed.GUARD_CELLS]
        added = {key: indexed.launch_derivation(rows)['B'][key] - indexed.launch_derivation(without)['B'][key]
                 for key in ('containers', 'networks', 'segments')}
        # Each run: image probe, boundary, preflight, scorer and one Pi segment; one scripted service for all.
        self.assertEqual(added, {'containers': 4 * 5 + 1, 'networks': 0, 'segments': 4})
        details = {row['id']: row for row in indexed.launch_derivation(rows)['batches']}
        self.assertEqual(details['b-' + NEWEST + '-indexed-retries-refused']['containers'], 0)
        counts = indexed.campaign_counts(rows)
        self.assertEqual(counts['expected_scripted_segments'] - indexed.campaign_counts(without)['expected_scripted_segments'], 4)

    def test_the_ceiling_check_in_the_tool_is_the_one_stated(self):
        import inspect
        source = inspect.getsource(indexed.launch_derivation)
        self.assertIn("totals['whole']['containers']>1600 or totals['whole']['networks']>256", source)


def sealed(record):
    """Seal a synthetic record with the runner's own status and verdict code."""
    record['status'], record['exit_code'] = outcomes.status(record)
    record['verdict'] = outcomes.verdict(record)
    return record


def expected_record(kind):
    """The record a guard or retry run seals when it behaves as designed."""
    evidence = {'tool_repetition': {'longest_identical_run': 1, 'limit': REPEATED_TOOL_CALL_LIMIT},
                'provider_retries': {'allowed': 0, 'attempts': 0, 'retried_errors': []},
                'policy_errors': [], 'unsuccessful_messages': [], 'agent_invocation_verified': True, 'completion_verified': True}
    process = {'exit_code': 0, 'termination_reason': 'completed', 'cleanup_confirmed': True,
               'segments': [{'segment_id': 'one', 'process': {'cleanup_confirmed': True}, 'evidence': evidence}],
               'evidence': {'completion_verified': True, 'agent_invocation_verified': True, 'successful_tools': {'read': 1}}}
    agent = {'name': 'diagnostic', 'logs': 'agent-1-diagnostic', 'process': process}
    record = outcomes.initial()
    # The runner runs the checks after every launched stage (pi_lab.py score_artifacts), also after a failed one.
    check = {'name': 'independent', 'logs': 'check-1-independent',
             'process': {'exit_code': 0, 'termination_reason': 'completed', 'cleanup_confirmed': True},
             'scorer': {'schema': 1, 'scorer_id': 'qualification', 'status': 'completed', 'reason': None, 'task_status': 'pass', 'score': 1}}
    record.update(agents=[agent], checks=[check], protected_inputs={'status': 'unchanged'})
    record['infrastructure'].update(status='ready', phase='finished')
    record['invocation'].update(status='verified', attempted_stages=1)
    record['termination'].update(reason='completed', process_exit_code=0)
    record['scoring'].update(status='completed')
    record['task_result'].update(status='pass', score=1)
    if kind == 'repeated-tool-call':
        evidence.update(tool_repetition={'longest_identical_run': 6, 'limit': REPEATED_TOOL_CALL_LIMIT},
                        agent_invocation_verified=False, completion_verified=False)
        process.update(exit_code=124, termination_reason='repeated_tool_call', supervisor_termination_reason='process_error',
                       observed_budget_counts={'turns': 7, 'known_reported_tokens': 210, 'longest_identical_tool_run': 6})
        process['evidence'].update(completion_verified=False, agent_invocation_verified=False, successful_tools={'read': 1, 'bash': 6})
        record['invocation']['status'] = 'invalid'
        record['termination'].update(reason='repeated_tool_call', process_exit_code=124)
    elif kind == 'changing-results':
        process['evidence']['successful_tools']['bash'] = service.POLLS
    elif kind in indexed.RETRY_CELLS:
        evidence.update(provider_retries={'allowed': 1, 'attempts': 1, 'retried_errors': ['Stream ended without finish_reason']},
                        unsuccessful_messages=['error'])
        agent['provider_retries'] = 1
        if kind == 'retry-exhausted':
            evidence.update(unsuccessful_messages=['error', 'error'], agent_invocation_verified=False, completion_verified=False,
                            policy_errors=['Provider retries exhausted', 'No successful final assistant/process completion'])
            process['evidence'].update(completion_verified=False, agent_invocation_verified=False)
            record['invocation']['status'] = 'invalid'
    return sealed(record)


OBSERVED = {'repeated-tool-call': {}, 'changing-results': {}, 'retry-recovered': {'dropped_streams': 1},
            'retry-exhausted': {'dropped_streams': 2}}


class OracleTests(unittest.TestCase):
    def assertAccepted(self, kind, record, observation=None):
        indexed.guard_oracle(kind, record, OBSERVED[kind] if observation is None else observation)

    def assertRejected(self, kind, record, observation=None):
        with self.assertRaises(RuntimeError):
            indexed.guard_oracle(kind, record, OBSERVED[kind] if observation is None else observation)

    def test_the_runner_seals_the_expected_records_as_designed(self):
        statuses = {kind: (expected_record(kind)['status'], expected_record(kind)['verdict']['outcome']) for kind in RUNS}
        self.assertEqual(statuses, {'repeated-tool-call': ('FAIL', 'repeated_tool_call'), 'changing-results': ('PASS', 'pass'),
                                    'retry-recovered': ('PASS', 'pass'), 'retry-exhausted': ('FAIL', 'endpoint_error')})

    def test_each_oracle_accepts_its_expected_record(self):
        for kind in RUNS:
            with self.subTest(kind=kind):
                self.assertAccepted(kind, expected_record(kind))

    def test_each_oracle_rejects_another_cells_record(self):
        for kind in RUNS:
            for other in RUNS:
                if other == kind: continue
                with self.subTest(kind=kind, record=other):
                    self.assertRejected(kind, expected_record(other), {**OBSERVED[other], **OBSERVED[kind]})

    def test_loop_stop_rejects_a_wrong_termination_reason(self):
        for reason in ('completed', 'turn_limit', 'process_error'):
            with self.subTest(reason=reason):
                record = expected_record('repeated-tool-call')
                record['termination']['reason'] = reason
                record['agents'][0]['process']['termination_reason'] = reason
                self.assertRejected('repeated-tool-call', sealed(record))
        record = expected_record('repeated-tool-call')
        record['agents'][0]['process']['termination_reason'] = 'process_error'
        self.assertRejected('repeated-tool-call', record)

    def test_loop_stop_rejects_a_missing_or_short_observed_run(self):
        for counts in (None, {'turns': 7}, {'longest_identical_tool_run': REPEATED_TOOL_CALL_LIMIT}, {'longest_identical_tool_run': '6'}):
            with self.subTest(counts=counts):
                record = expected_record('repeated-tool-call')
                if counts is None: del record['agents'][0]['process']['observed_budget_counts']
                else: record['agents'][0]['process']['observed_budget_counts'] = counts
                self.assertRejected('repeated-tool-call', record)

    def test_loop_stop_rejects_a_passing_scoring_state(self):
        record = expected_record('repeated-tool-call')
        record.update(status='PASS', exit_code=0)
        self.assertRejected('repeated-tool-call', record)
        record = expected_record('repeated-tool-call')
        record['invocation']['status'] = 'verified'
        self.assertRejected('repeated-tool-call', record)

    def test_changing_results_rejects_an_early_stop_and_too_few_polls(self):
        record = expected_record('changing-results')
        record['termination']['reason'] = 'repeated_tool_call'
        record['agents'][0]['process']['termination_reason'] = 'repeated_tool_call'
        self.assertRejected('changing-results', sealed(record))
        record = expected_record('changing-results')
        record['agents'][0]['process']['segments'][0]['evidence']['tool_repetition']['longest_identical_run'] = REPEATED_TOOL_CALL_LIMIT + 1
        self.assertRejected('changing-results', record)
        record = expected_record('changing-results')
        record['agents'][0]['process']['evidence']['successful_tools']['bash'] = REPEATED_TOOL_CALL_LIMIT
        self.assertRejected('changing-results', record)

    def test_changing_results_rejects_a_scoring_state_other_than_a_pass(self):
        for field, value in (('scoring', 'skipped'), ('task_result', 'fail')):
            with self.subTest(field=field):
                record = expected_record('changing-results')
                record[field]['status'] = value
                self.assertRejected('changing-results', sealed(record))

    def test_retries_reject_a_wrong_retry_count(self):
        for kind in indexed.RETRY_CELLS:
            for count in (0, 2):
                with self.subTest(kind=kind, count=count):
                    record = expected_record(kind)
                    record['agents'][0]['process']['segments'][0]['evidence']['provider_retries']['attempts'] = count
                    self.assertRejected(kind, record)
                    record = expected_record(kind)
                    record['agents'][0]['provider_retries'] = count
                    self.assertRejected(kind, record)
            with self.subTest(kind=kind, allowed=2):
                record = expected_record(kind)
                record['agents'][0]['process']['segments'][0]['evidence']['provider_retries']['allowed'] = 2
                self.assertRejected(kind, record)
            with self.subTest(kind=kind, field='missing'):
                record = expected_record(kind)
                del record['agents'][0]['provider_retries']
                self.assertRejected(kind, record)

    def test_retries_reject_a_service_that_dropped_another_number_of_streams(self):
        for kind, dropped in (('retry-recovered', 0), ('retry-recovered', 2), ('retry-exhausted', 1), ('retry-exhausted', None)):
            with self.subTest(kind=kind, dropped=dropped):
                self.assertRejected(kind, expected_record(kind), {} if dropped is None else {'dropped_streams': dropped})

    def test_recovered_retry_rejects_a_scoring_or_invocation_state_other_than_verified_pass(self):
        for change in ({'invocation': 'invalid'}, {'scoring': 'skipped'}, {'task_result': 'fail'}):
            with self.subTest(change=change):
                record = expected_record('retry-recovered')
                for field, value in change.items(): record[field]['status'] = value
                self.assertRejected('retry-recovered', sealed(record))
        record = expected_record('retry-recovered')
        record['termination']['reason'] = 'process_error'
        self.assertRejected('retry-recovered', sealed(record))

    def test_exhausted_retries_reject_a_verified_stage_or_a_missing_exhaustion(self):
        record = expected_record('retry-exhausted')
        record['invocation']['status'] = 'verified'
        self.assertRejected('retry-exhausted', sealed(record))
        record = expected_record('retry-exhausted')
        record.update(status='PASS', exit_code=0)
        self.assertRejected('retry-exhausted', record)
        record = expected_record('retry-exhausted')
        record['agents'][0]['process']['segments'][0]['evidence']['policy_errors'] = ['No successful final assistant/process completion']
        self.assertRejected('retry-exhausted', record)

    def test_exhausted_retries_reject_a_wrong_termination_reason(self):
        # Pi in JSON mode exits 0 after an error stop (pi-0.87.1.examples.json, PI-1.2.0.md); the supervisor seals `completed`.
        for reason in ('timeout', 'turn_limit', 'process_error', 'repeated_tool_call', 'token_limit'):
            with self.subTest(reason=reason):
                record = expected_record('retry-exhausted')
                record['termination']['reason'] = reason
                record['agents'][0]['process']['termination_reason'] = reason
                self.assertRejected('retry-exhausted', sealed(record))
                record = expected_record('retry-exhausted')
                record['agents'][0]['process']['termination_reason'] = reason
                self.assertRejected('retry-exhausted', record)

    def test_exhausted_retries_reject_a_wrong_scoring_state(self):
        for field, value in (('scoring', 'skipped'), ('scoring', 'error'), ('scoring', 'not_started'),
                             ('task_result', 'fail'), ('task_result', 'unknown')):
            with self.subTest(field=field, value=value):
                record = expected_record('retry-exhausted')
                record[field]['status'] = value
                self.assertRejected('retry-exhausted', sealed(record))

    def test_exhausted_retries_reject_another_verdict(self):
        record = expected_record('retry-exhausted')
        self.assertEqual((record['termination']['reason'], record['scoring']['status'], record['task_result']['status'],
                          record['verdict']['outcome']), ('completed', 'completed', 'pass', 'endpoint_error'))
        for outcome in ('agent_incomplete', 'infrastructure_fault', 'pass'):
            with self.subTest(outcome=outcome):
                changed = copy.deepcopy(record); changed['verdict']['outcome'] = outcome
                self.assertRejected('retry-exhausted', changed)
        # Without an unabsorbed provider error the runner would name another outcome.
        changed = copy.deepcopy(record)
        changed['agents'][0]['process']['segments'][0]['evidence']['unsuccessful_messages'] = ['error']
        self.assertRejected('retry-exhausted', sealed(changed))

    def test_changing_results_rejects_a_provider_retry(self):
        for budget in ({'allowed': 1, 'attempts': 1}, {'allowed': 0, 'attempts': 1}, {'allowed': 1, 'attempts': 0}):
            with self.subTest(budget=budget):
                record = expected_record('changing-results')
                record['agents'][0]['process']['segments'][0]['evidence']['provider_retries'].update(budget)
                self.assertRejected('changing-results', record)
        record = expected_record('changing-results')
        record['agents'][0]['provider_retries'] = 1
        self.assertRejected('changing-results', record)
        record = expected_record('repeated-tool-call')
        record['agents'][0]['process']['segments'][0]['evidence']['provider_retries'].update(allowed=1, attempts=1)
        self.assertRejected('repeated-tool-call', record)

    def test_every_cell_rejects_unconfirmed_check_cleanup(self):
        for kind in RUNS:
            for change in ('unconfirmed', 'missing', 'none'):
                with self.subTest(kind=kind, change=change):
                    record = expected_record(kind)
                    if change == 'unconfirmed':
                        record['checks'][0]['process']['cleanup_confirmed'] = False
                        record = sealed(record)
                    elif change == 'missing': del record['checks'][0]['process']['cleanup_confirmed']
                    else: record['checks'] = []
                    self.assertRejected(kind, record)

    def test_retry_counts_must_be_integers(self):
        for kind in indexed.RETRY_CELLS:
            for place in ('agent', 'attempts', 'allowed', 'dropped'):
                with self.subTest(kind=kind, place=place):
                    record = expected_record(kind); observation = dict(OBSERVED[kind])
                    budget = record['agents'][0]['process']['segments'][0]['evidence']['provider_retries']
                    if place == 'agent': record['agents'][0]['provider_retries'] = True
                    elif place == 'attempts': budget['attempts'] = True
                    elif place == 'allowed': budget['allowed'] = True
                    elif kind == 'retry-recovered': observation['dropped_streams'] = True
                    else: observation['dropped_streams'] = 2.0
                    self.assertRejected(kind, record, observation)
        record = expected_record('changing-results')
        record['agents'][0]['process']['segments'][0]['evidence']['provider_retries']['attempts'] = False
        self.assertRejected('changing-results', record)

    def test_every_oracle_rejects_unconfirmed_cleanup_and_an_incoherent_seal(self):
        for kind in RUNS:
            with self.subTest(kind=kind):
                for change in ('stage', 'segment', 'segments'):
                    record = expected_record(kind);process = record['agents'][0]['process']
                    if change == 'stage': process['cleanup_confirmed'] = False
                    elif change == 'segment': process['segments'][0]['process']['cleanup_confirmed'] = None
                    else: process['segments'] = []
                    self.assertRejected(kind, record)
                record = expected_record(kind)
                record['exit_code'] = 1 - record['exit_code']
                self.assertRejected(kind, record)
                record = expected_record(kind)
                record['agents'].append(copy.deepcopy(record['agents'][0]))
                self.assertRejected(kind, record)

    def test_refusal_oracle_needs_the_reason_and_no_launch(self):
        indexed.refusal_oracle({'reason': 'transient-retries-unsupported', 'launches': 0})
        for record in ({'reason': None, 'launches': 0}, {'reason': 'unsupported-api-adapter', 'launches': 0},
                       {'reason': 'transient-retries-unsupported', 'launches': 1}, {'reason': 'transient-retries-unsupported'}):
            with self.subTest(record=record), self.assertRaises(RuntimeError):
                indexed.refusal_oracle(record)


class RefusalCellTests(unittest.TestCase):
    """The indexed profile cell runs the catalog's real registration with Docker trapped."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = Path(self.tmp).resolve()
        (self.root / 'private').mkdir(mode=0o700); (self.root / 'store').mkdir(mode=0o700)
        configuration = indexed_contract.configuration(config(), indexed.lab.normalize_endpoint)
        self.manifest = {'profiles': {'a': {'configuration': configuration}}, 'private_root': str(self.root / 'private'),
                         'store': str(self.root / 'store')}
        self.counts = {phase: {'containers': 3, 'networks': 1, 'segments': 2} for phase in ('infrastructure', 'A', 'B')}
        indexed.controls.atomic(self.root / 'budget.json', {'counts': self.counts})
        self.batch = {'id': 'b-' + NEWEST + '-indexed-retries-refused', 'kind': 'indexed-retries-refused', 'release': NEWEST}

    def test_the_profile_is_refused_before_any_launch(self):
        folder = self.root / 'batches' / self.batch['id']; folder.mkdir(parents=True)
        with patch.object(indexed.predecessor, 'command', side_effect=AssertionError('No Docker permitted')):
            result = indexed.retries_refusal(self.root, self.batch, self.manifest, folder)
        self.assertEqual((result['passed'], result['segments'], result['statuses']), (True, 0, ['refused']))
        self.assertEqual(json.loads((folder / 'refusal.json').read_text()), {'reason': 'transient-retries-unsupported', 'launches': 0})
        self.assertNotIn('transient_retries', json.dumps(self.manifest['profiles']))

    def test_a_launch_counted_during_the_refusal_fails_the_cell(self):
        folder = self.root / 'batches' / self.batch['id']; folder.mkdir(parents=True)
        original = indexed.inference_catalog.Catalog.register
        def launching(catalog, *args, **kwargs):
            self.counts['B']['containers'] += 1; indexed.controls.atomic(self.root / 'budget.json', {'counts': self.counts})
            return original(catalog, *args, **kwargs)
        with patch.object(indexed.inference_catalog.Catalog, 'register', launching):
            with self.assertRaisesRegex(RuntimeError, 'launched before the refusal'):
                indexed.retries_refusal(self.root, self.batch, self.manifest, folder)

    def test_an_accepted_profile_fails_the_cell(self):
        folder = self.root / 'batches' / self.batch['id']; folder.mkdir(parents=True)
        with patch.object(indexed.inference_catalog.Catalog, 'register', return_value={}):
            with self.assertRaisesRegex(RuntimeError, 'not refused'):
                indexed.retries_refusal(self.root, self.batch, self.manifest, folder)


class RunWiringTests(unittest.TestCase):
    """guard_cell drives one direct run with the cell's mode and endpoint, and holds its record to the oracle."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = Path(self.tmp).resolve()
        self.manifest = {'images': {'core-' + NEWEST: {'id': 'sha256:' + 'c' * 64}}, 'private_root': str(self.root / 'private'),
                         'store': str(self.root / 'campaign-store'), 'catalog': str(self.root / 'catalog'), 'lock_file': None}

    class Service:
        child = 'http://host.docker.internal:40000'; host = 'http://127.0.0.1:40000'; store = Path('/synthetic/scripted-store')
        def __init__(self, observation): self.modes = []; self.observation = observation
        def mode(self, value): self.modes.append(value)
        def snapshot(self): return self.observation

    def run_cell(self, kind, record, observation):
        batch = {'id': 'b-' + NEWEST + '-' + kind, 'kind': kind, 'release': NEWEST, 'segments_ceiling': 1}
        calls = []
        def invoke(root, label, argv, timeout, env=None, control=None):
            calls.append(argv)
            run = Path(argv[argv.index('--results-dir') + 1]) / '0f2c7a52-1d1e-4c55-9a43-6b1f3e0d8a10'
            (run / 'stages/stage-one/segments').mkdir(parents=True)
            (run / 'stages/stage-one/segments/one.json').write_text('{}')
            (run / 'result.json').write_text(json.dumps(record))
            return {'exit_code': record['exit_code']}
        scripted = self.Service(observation)
        with patch.object(indexed.predecessor, 'invoke', side_effect=invoke), \
             patch.object(indexed, 'qualification_environment', return_value={}):
            result = indexed.guard_cell(self.root, batch, self.manifest, scripted, indexed.time.monotonic() + 60)
        return result, scripted, calls[0]

    def test_each_run_uses_its_mode_its_endpoint_and_the_release_image(self):
        for kind in RUNS:
            with self.subTest(kind=kind):
                result, scripted, argv = self.run_cell(kind, expected_record(kind), OBSERVED[kind])
                self.assertEqual(scripted.modes, [indexed.SERVICE_MODES[kind]])
                self.assertEqual(argv[argv.index('--image') + 1], 'sha256:' + 'c' * 64)
                self.assertEqual(argv[argv.index('--secrets-dir') + 1], str(self.Service.store))
                endpoint = json.loads(Path(argv[argv.index('--endpoint') + 1]).read_text())
                self.assertEqual(endpoint.get('transient_retries'), 1 if kind in indexed.RETRY_CELLS else None)
                self.assertEqual(endpoint['base_url'], self.Service.child + '/v1')
                self.assertEqual((result['passed'], result['segments'], result['statuses']), (True, 1, [expected_record(kind)['status']]))
                plan = json.loads(Path(argv[argv.index('--plan') + 1]).read_text())
                self.assertEqual(plan['agents'][0]['require_tools'], ['read'] if kind in indexed.RETRY_CELLS else ['read', 'bash'])
                shutil.rmtree(self.root / 'batches')

    def test_a_record_the_oracle_rejects_fails_the_run(self):
        record = expected_record('changing-results')
        with self.assertRaises(RuntimeError):
            self.run_cell('repeated-tool-call', record, {})

    def test_the_endpoints_are_valid_and_the_retry_budget_needs_a_reviewed_pi_release(self):
        for kind in RUNS:
            with self.subTest(kind=kind):
                endpoint = indexed.lab.normalize_endpoint(indexed.guard_endpoint(kind, 'http://child:1', 'http://127.0.0.1:1'))
                if kind in indexed.RETRY_CELLS:
                    self.assertEqual(endpoint['transient_retries'], 1)
                    for release in pi_contract.TRANSIENT_RETRY_RELEASES:
                        settings = pi_contract.model_configuration(endpoint, release)[1]
                        self.assertEqual(settings['retry']['maxRetries'], 1)
                    with self.assertRaises(ValueError):pi_contract.model_configuration(endpoint, '0.87.1')
                else:
                    self.assertNotIn('transient_retries', endpoint)

    def test_the_loop_plans_allow_more_turns_than_the_guard_allows_identical_calls(self):
        for kind in ('repeated-tool-call', 'changing-results'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                unused, path = fixtures.prepare(Path(folder) / 'fixture', kind, 'nonce')
                stage = json.loads(path.read_text())['agents'][0]
                calls = len(service.sequence(kind))
                # The read, every planned call and a final answer fit; the repeated call is still stopped by the guard.
                self.assertGreaterEqual(stage['max_turns'], calls + 1)
        self.assertGreater(service.REPEATS, REPEATED_TOOL_CALL_LIMIT + 1)
        self.assertGreater(service.POLLS, REPEATED_TOOL_CALL_LIMIT + 1)


class GuardSemanticsTests(unittest.TestCase):
    """The runner's own guard over the calls each loop mode scripts, with the results its commands print."""
    def stops_at(self, mode):
        from tool_repetition import RepetitionGuard
        guard = RepetitionGuard()
        for number, call in enumerate(service.sequence(mode)):
            text = 'task' if call['name'] == 'read' else 'UNCHANGED\n' if call['arguments']['command'] == service.UNCHANGED else 'POLL %d\n' % number
            guard.observe({'type': 'tool_execution_start', 'toolCallId': str(number), 'toolName': call['name'], 'args': call['arguments']})
            if guard.observe({'type': 'tool_execution_end', 'toolCallId': str(number), 'toolName': call['name'],
                              'result': {'content': [{'type': 'text', 'text': text}]}, 'isError': False}):
                return number
        return None

    def test_the_repeated_call_trips_the_guard_and_changing_results_do_not(self):
        self.assertEqual(self.stops_at('repeated-tool-call'), REPEATED_TOOL_CALL_LIMIT + 1)
        self.assertIsNone(self.stops_at('changing-results'))


class ServiceTests(unittest.TestCase):
    """The service modes on loopback: the same requests give the same scripted sequence after every reset."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name); self.control = self.root / 'control.json'
        self.settings = {'mode': 'repeated-tool-call', 'nonce': 'nonce', 'app_keys': {}, 'inference_key': 'synthetic-inference-key',
                         'observer_key': 'synthetic-observer-key'}
        self.control.write_text(json.dumps(self.settings))
        self.server = service.Server(('127.0.0.1', 0), service.handler(service.Authority(self.control, self.root / 'observations.json')))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .05}, daemon=True); self.thread.start()
        self.addCleanup(self.stop)
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)

    def stop(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=5)

    def post(self, path, body, headers):
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(request, timeout=5) as response: return response.read().decode()

    def mode(self, value):
        self.settings['mode'] = value; self.control.write_text(json.dumps(self.settings))
        self.post('/reset', {}, {'X-Qualification-Observer': self.settings['observer_key']})

    def observed(self):
        request = urllib.request.Request(self.base + '/observer', headers={'X-Qualification-Observer': self.settings['observer_key']})
        with urllib.request.urlopen(request, timeout=5) as response: return json.load(response)

    def turn(self, completed):
        """One streamed request after `completed` tool results: the reply as (calls, finish reason, done marker)."""
        body = {'model': 'qualification-diagnostic', 'stream': True,
                'messages': [{'role': 'user', 'content': 'task'}] + [{'role': 'tool', 'content': 'result'}] * completed}
        wire = self.post('/v1/chat/completions', body, {'Authorization': 'Bearer ' + self.settings['inference_key']})
        packets = [json.loads(line[6:]) for line in wire.splitlines() if line.startswith('data: {')]
        calls = [(call['function']['name'], json.loads(call['function']['arguments']))
                 for packet in packets for call in packet['choices'][0]['delta'].get('tool_calls', [])]
        finish = [packet['choices'][0]['finish_reason'] for packet in packets if packet['choices'][0]['finish_reason']]
        return calls, finish, 'data: [DONE]' in wire

    def conversation(self, mode):
        """Play the mode to its end as an agent would: a dropped stream is retried, every call is answered."""
        self.mode(mode)
        replies = []; completed = 0
        for unused in range(20):
            calls, finish, done = self.turn(completed)
            replies.append((calls, finish, done))
            if finish == ['stop']: break
            completed += len(calls)
        return replies, self.observed()

    def test_repeated_tool_call_repeats_one_identical_call_more_often_than_the_guard_allows(self):
        first, observed = self.conversation('repeated-tool-call')
        self.assertEqual(first, self.conversation('repeated-tool-call')[0])
        calls = [call for reply in first for call in reply[0]]
        self.assertEqual(calls[0], ('read', {'path': '/workspace/TASK.md'}))
        self.assertEqual(calls[1:], [('bash', {'command': service.UNCHANGED})] * service.REPEATS)
        self.assertGreater(service.REPEATS, REPEATED_TOOL_CALL_LIMIT)
        self.assertEqual([reply[1] for reply in first], [['tool_calls']] * (service.REPEATS + 1) + [['stop']])
        self.assertNotIn('dropped_streams', observed)

    def test_changing_results_repeats_one_call_whose_result_changes(self):
        first, unused = self.conversation('changing-results')
        self.assertEqual(first, self.conversation('changing-results')[0])
        calls = [call for reply in first for call in reply[0]]
        self.assertEqual(calls[1:], [('bash', {'command': service.POLL})] * service.POLLS)
        with tempfile.TemporaryDirectory() as workspace:
            outputs = [subprocess.run(['sh', '-c', service.POLL], cwd=workspace, capture_output=True, text=True, timeout=30).stdout
                       for unused in range(service.POLLS)]
            same = [subprocess.run(['sh', '-c', service.UNCHANGED], cwd=workspace, capture_output=True, text=True, timeout=30).stdout
                    for unused in range(2)]
        self.assertEqual(outputs, ['POLL %d\n' % number for number in range(1, service.POLLS + 1)])
        self.assertEqual(same, ['UNCHANGED\n'] * 2)

    def test_drop_first_stream_ends_only_the_first_stream_early(self):
        first, observed = self.conversation('drop-first-stream')
        self.assertEqual(first, self.conversation('drop-first-stream')[0])
        self.assertEqual(first, [([], [], False), ([('read', {'path': '/workspace/TASK.md'})], ['tool_calls'], True), ([], ['stop'], True)])
        self.assertEqual(observed['dropped_streams'], 1)

    def test_drop_two_streams_ends_the_first_two_streams_early(self):
        first, observed = self.conversation('drop-two-streams')
        self.assertEqual(first, self.conversation('drop-two-streams')[0])
        self.assertEqual(first[:3], [([], [], False), ([], [], False), ([('read', {'path': '/workspace/TASK.md'})], ['tool_calls'], True)])
        self.assertEqual(observed['dropped_streams'], 2)

    def test_a_dropped_stream_carries_one_chunk_without_finish_reason(self):
        self.mode('drop-first-stream')
        body = {'model': 'qualification-diagnostic', 'stream': True, 'messages': []}
        wire = self.post('/v1/chat/completions', body, {'Authorization': 'Bearer ' + self.settings['inference_key']})
        packets = [json.loads(line[6:]) for line in wire.splitlines() if line.startswith('data: ')]
        self.assertEqual([packet['choices'] for packet in packets], [[{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}]])

    def test_requests_that_are_not_streamed_are_never_dropped_or_counted(self):
        self.mode('drop-two-streams')
        headers = {'Authorization': 'Bearer ' + self.settings['inference_key']}
        for unused in range(3):
            self.assertIn('"finish_reason": "stop"', self.post('/v1/chat/completions', {'model': 'qualification-diagnostic', 'stream': False, 'messages': []}, headers))
        self.assertEqual(self.turn(0), ([], [], False))
        self.assertEqual(self.observed()['dropped_streams'], 1)


if __name__ == '__main__':
    unittest.main()
