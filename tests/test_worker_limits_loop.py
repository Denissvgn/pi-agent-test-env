import contextlib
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

    def test_delayed_output_cannot_give_child_another_retry(self):
        child = '''
import { appendFileSync, existsSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
const [guardFile, marker, delaying] = process.argv.slice(1);
let onStart;
const {default: guard} = await import(guardFile);
guard({on(event, callback) {
    if (event === 'agent_start') onStart = callback;
}});
function dispatch(number) {
    onStart();
    appendFileSync(marker, String(number));
}
dispatch(0);
console.log(JSON.stringify({type: 'auto_retry_start'}));
dispatch(1);
console.log(JSON.stringify({type: 'auto_retry_start'}));
for (let i = 0; i < 200 && !existsSync(delaying); i++) await sleep(10);
if (!existsSync(delaying)) process.exit(1);
dispatch(2);
'''
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox = root / 'inbox'; inbox.mkdir()
            outbox = root / 'outbox'; outbox.mkdir()
            marker = root / 'requests'
            delaying = root / 'output-delayed'
            task = {'pi_release': '1.2.0', 'release_contract': release_contracts.identity('1.2.0'),
                    'tools': ['read'], 'max_turns': 12, 'max_total_tokens': 128000, 'timeout_seconds': 10,
                    'session_id': 'fixture', 'prompt': 'Reply with OK.', 'cwd': '.'}
            endpoint = {'model': 'fixture-model', 'base_url': 'http://127.0.0.1:8080/v1',
                        'context_window': 32768, 'max_tokens': 1024, 'transient_retries': 1}
            command = ['node', '--input-type=module', '-e', child,
                       (ROOT/'skill/runtime/workspace-boundary.mjs').as_uri(), str(marker), str(delaying)]

            class DelayedOutput:
                def __init__(self, stream):
                    self.buffer = self
                    self.stream = stream.buffer
                    self.schedules = 0

                def write(self, data):
                    self.schedules += data.count(b'auto_retry_start')
                    self.stream.write(data)

                def flush(self):
                    if self.schedules == 2 and not delaying.exists():
                        delaying.touch()
                        time.sleep(.5)
                    self.stream.flush()

            with (root / 'stdout').open('w+') as stdout, (root / 'stderr').open('w+') as stderr, \
                 contextlib.redirect_stdout(DelayedOutput(stdout)), contextlib.redirect_stderr(stderr), \
                 mock.patch.dict(os.environ, {'PI_CODING_AGENT_DIR': str(root / 'agent')}), \
                 mock.patch.object(worker, 'execute', return_value='1.2.0'), \
                 mock.patch.object(worker, 'select_cwd', return_value=str(root)), \
                 mock.patch.object(worker, 'control_dirs', return_value=(inbox, outbox)), \
                 mock.patch.object(worker, 'get_capabilities_manifest', return_value=''), \
                 mock.patch.object(worker, 'agent_pi_arguments', return_value=command):
                code = worker.agent(endpoint, task)
            self.assertEqual(code, 124)
            self.assertTrue(delaying.exists())
            self.assertEqual(marker.read_text(), '01')
            self.assertEqual((root / 'stdout').read_text().count('auto_retry_start'), 2)
            self.assertIn('transient provider retry budget exhausted', (root / 'stderr').read_text())


if __name__ == '__main__':
    unittest.main()
