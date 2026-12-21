import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime')]
import release_contracts
import worker

# A child that stays alive for a few seconds and writes nothing, so the worker loop
# runs for several iterations while budget revisions arrive in the inbox.
SLEEPING_PI = 'import time; time.sleep(2.5)'
CONTEXT = {'run_id': 'run-fixture', 'attempt_id': 'attempt-fixture', 'stage_id': 'stage-fixture',
           'segment_id': 'segment-fixture', 'stage_revision': 1}


def revision(number, inbox):
    data = {'schema': 2, 'kind': 'extend_budget', 'id': str(uuid.uuid4()), 'budget_revision': number,
            'expected_stage_revision': CONTEXT['stage_revision'], 'max_turns': 40 + number,
            'timeout_seconds': 600, 'max_total_tokens': 1000000, 'remaining_seconds': 300, **{
                k: CONTEXT[k] for k in ('run_id', 'attempt_id', 'stage_id', 'segment_id')}}
    (inbox / 'limits.json').write_text(json.dumps(data))


class WorkerLimitsLoopTests(unittest.TestCase):
    def test_limits_revisions_are_observed_during_the_loop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / 'agent'
            inbox = root / 'inbox'; inbox.mkdir()
            outbox = root / 'outbox'; outbox.mkdir()
            task = {'pi_release': '1.2.0', 'release_contract': release_contracts.identity('1.2.0'),
                    'tools': ['ls'], 'max_turns': 10, 'max_total_tokens': 1000000, 'timeout_seconds': 60,
                    'session_id': 'fixture', 'prompt': 'Wait.', 'cwd': '.'}

            def publish():
                # Revision 1 lands after the pre-loop sync; revision 2 lands while the loop still runs.
                time.sleep(0.3); revision(1, inbox)
                time.sleep(0.9); revision(2, inbox)

            publisher = threading.Thread(target=publish, daemon=True)
            env = {'PI_CODING_AGENT_DIR': str(home), 'PI_LAB_STAGE_CONTEXT': str(root / 'stage.json')}
            (root / 'stage.json').write_text(json.dumps(CONTEXT))
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(worker, 'execute', return_value='1.2.0'), \
                 mock.patch.object(worker, 'select_cwd', return_value='/workspace'), \
                 mock.patch.object(worker, 'control_dirs', return_value=(inbox, outbox)), \
                 mock.patch.object(worker, 'get_capabilities_manifest', return_value=''), \
                 mock.patch.object(worker, 'model_configuration', return_value=({}, {}, [], {})), \
                 mock.patch.object(worker, 'agent_pi_arguments', return_value=[sys.executable, '-c', SLEEPING_PI]):
                publisher.start()
                code = worker.agent({'model': 'fixture-model'}, task)
                publisher.join(timeout=5)
            ack = json.loads((outbox / 'limits_ack.json').read_text())
        self.assertEqual(code, 0)
        # The acknowledgement of the second revision can only be written by a loop iteration
        # that ran after the first revision had been applied.
        self.assertEqual(ack['budget_revision'], 2)
        self.assertEqual(task['_budget_revision'], 2)
        self.assertEqual(task['max_turns'], 42)


if __name__ == '__main__':
    unittest.main()
