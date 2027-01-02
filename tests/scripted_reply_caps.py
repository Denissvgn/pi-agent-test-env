#!/usr/bin/env python3
"""Observe real Pi requests on loopback with the newest reviewed Pi already installed.

Run with `python3 tests/scripted_reply_caps.py --pi /path/to/pi` in an offline
environment that allows loopback. The first-run fixture supplies the image
boundary while setting up environments. The request check then invokes the
candidate's worker and real Pi directly. Only the container paths are adapted.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import uuid

from test_environment import REPLY_LIMIT_CASES
from test_first_run import KEY, Machine, NEWEST, SKILL
from evidence import analyze
import reply_diagnostics


MODEL = 'my-model'
OVERFLOW = 'Synthetic context window exceeded'
WORKER = '''
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import worker

root = Path.cwd()
select_cwd, agent_pi_arguments = worker.select_cwd, worker.agent_pi_arguments
worker.select_cwd = lambda task: select_cwd(task, workspace=root)
worker.control_dirs = lambda: (root / 'inbox', root / 'outbox')

def local_arguments(*args):
    return [str(Path(sys.argv[1]) / 'workspace-boundary.mjs') if arg == '/opt/pi-lab/workspace-boundary.mjs' else arg
            for arg in agent_pi_arguments(*args)]

worker.agent_pi_arguments = local_arguments
endpoint, task = json.load(sys.stdin)
task['release_contract'] = worker.release_contracts.identity(task['pi_release'])
sys.exit(worker.agent(endpoint, task))
'''


def word_count(content):
    if isinstance(content, str):
        return len(content.split())
    return sum(len(part['text'].split()) for part in (content or []) if part['type'] == 'text')


def complete(handler, body, observations, context, provider_cap=None):
    if handler.path != '/v1/chat/completions' or body.get('model') != MODEL:
        return handler.send({'error': 'Unexpected request'}, 400)
    if not body.get('stream'):
        return handler.send({'choices': [{'message': {'content': 'OK'}}]})

    # Define a small scripted provider's accounting, using only the actual request.
    # The allowance is always read off the wire. Counting words here is a fixture
    # contract and does not model a real provider's tokenizer.
    messages = body['messages']
    prompt_tokens = sum(word_count(message['content']) + 4 for message in messages)
    prompt_tokens += len(json.dumps(body.get('tools', []), separators=(',', ':')).encode())
    caps = {field: body[field] for field in ('max_tokens', 'max_completion_tokens') if field in body}
    cap = next(iter(caps.values())) if len(caps) == 1 else None
    valid = type(cap) is int and cap > 0
    fits = valid and prompt_tokens + cap <= context
    observations.append({'model': body['model'], **caps, 'prompt_tokens': prompt_tokens,
                         'window': context, 'http_status': 200 if fits else 400})
    if not fits:
        return handler.send({'error': {'message': OVERFLOW if valid else 'Expected one positive reply cap',
                                       'code': 'context_length_exceeded' if valid else 'invalid_request_error'}}, 400)

    stop = 'length' if provider_cap is not None else 'stop'
    output = min(cap, provider_cap) if provider_cap is not None else 1
    observations[-1].update(provider_stop=stop, provider_output_tokens=output)
    handler.send_response(200)
    handler.send_header('Content-Type', 'text/event-stream')
    handler.end_headers()
    for delta, finish in (({'role': 'assistant', 'content': 'OK'}, None), ({}, stop)):
        chunk = {'id': 'cap-check', 'object': 'chat.completion.chunk', 'created': 0, 'model': MODEL,
                 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        if finish:
            chunk['usage'] = {'prompt_tokens': prompt_tokens, 'completion_tokens': output, 'total_tokens': prompt_tokens + output}
        handler.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
    handler.wfile.write(b'data: [DONE]\n\n')


class ScriptedReplyCaps(Machine):
    def setUp(self):
        super().setUp()
        self.observations = []
        self.worker_bin = self.top / 'worker-bin'
        self.worker_bin.mkdir()
        (self.worker_bin / 'pi').symlink_to(self.pi_binary)
        (self.worker_bin / 'node').symlink_to(self.node_binary)
        self.saved_path = Path(self.environment['PI_LAB_CONFIG_DIR']) / 'endpoint.json'

    def listing(self, context, *, multiple=True, provider_cap=None):
        self.server.models = ([{'id': 'other-model', 'max_model_len': 8192}] if multiple else []) + [
            {'id': MODEL, 'max_model_len': context}]
        self.server.complete = lambda handler, body: complete(handler, body, self.observations, context, provider_cap)

    def saved(self):
        return json.loads(self.saved_path.read_bytes())

    def save(self, *options):
        result = self.pi('env', 'save', '--base-url', self.base, '--model', MODEL, *options)
        return json.loads(result.stdout)

    def start(self, *options):
        report = json.loads(self.pi('quickstart', '--base-url', self.base, '--yes', '--format', 'json', *options).stdout)
        detail = report['steps'][1]['detail']
        self.assertEqual((detail['model'], detail['max_tokens']), (MODEL, 10240))
        self.assertEqual(detail['defaults']['context_window']['source'], 'reported by the server as max_model_len')
        self.assertIn('at least 32768', detail['defaults']['max_tokens']['source'])
        return report['session']

    def observe(self, case, endpoint, words, expected_cap, *, exact=False, overflow=False, truncated=False):
        start = len(self.observations)
        worker_root = self.top / str(uuid.uuid4())
        worker_root.mkdir()
        for folder in ('inbox', 'outbox'):
            (worker_root / folder).mkdir()
        # Inside the offline container the scripted provider is reachable on loopback.
        config = {**endpoint, 'base_url': endpoint['host_base_url']}
        task = {'pi_release': NEWEST, 'session_id': str(uuid.uuid4()), 'prompt': 'Reply with OK.' + ' word' * words,
                'access': 'ro', 'tools': ['read'], 'max_turns': 2, 'max_total_tokens': 2 * config['context_window'],
                'timeout_seconds': 30}
        env = {**self.environment, 'PATH': str(self.worker_bin) + os.pathsep + os.defpath,
               'PI_CODING_AGENT_DIR': str(worker_root / 'agent'), 'PI_LAB_API_KEY': KEY, 'PI_OFFLINE': '1'}
        result = subprocess.run([sys.executable, '-c', WORKER, str(SKILL / 'runtime')], cwd=worker_root,
                                env=env, input=json.dumps([config, task]), capture_output=True, text=True, timeout=40)
        wire = self.observations[start:]
        events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
        replies = [event['message'] for event in events if event['type'] == 'message_end'
                   and event['message']['role'] == 'assistant']
        stops = [reply.get('stopReason') for reply in replies]
        print(json.dumps({'case': case, 'release': NEWEST, 'saved_cap': endpoint['max_tokens'],
                          'worker_exit': result.returncode, 'assistant_stops': stops, 'requests': wire}), flush=True)
        field = endpoint['compat']['maxTokensField']
        if overflow:
            for request in wire:
                self.assertEqual(request['http_status'], 400)
                self.assertGreater(request['prompt_tokens'] + request[field], config['context_window'])
            self.assertEqual(stops, ['error'], result.stderr)
            if wire:
                self.assertIn(OVERFLOW, replies[0].get('errorMessage', ''))
            else:
                self.assertRegex(replies[0].get('errorMessage', ''), r'(?i)context|token')
            return
        if not truncated:
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stops, ['length' if truncated else 'stop'], result.stderr)
        self.assertEqual(len(wire), 1)
        request = wire[0]
        self.assertEqual(request['http_status'], 200, request)
        cap = request[field]
        self.assertGreaterEqual(cap, 1)
        self.assertLessEqual(cap, expected_cap)
        self.assertGreaterEqual(request['prompt_tokens'], words)
        self.assertLessEqual(request['prompt_tokens'] + cap, config['context_window'])
        if exact:
            self.assertEqual(cap, expected_cap)
        if truncated:
            trace = worker_root / 'stdout.jsonl'
            trace.write_text(result.stdout)
            evidence = analyze(trace, MODEL, [], result.returncode, release=NEWEST,
                               requested_reply_cap=endpoint['max_tokens'])
            self.assertTrue(evidence['protocol_valid'], evidence['errors'])
            self.assertFalse(evidence['completion_verified'])
            self.assertEqual(evidence['unsuccessful_messages'], ['length'])
            self.assertEqual(evidence['length_stop_output_tokens'], [request['provider_output_tokens']])
            row, = reply_diagnostics.findings({'reply_cap_source': 'saved-environment',
                                               'agents': [{'name': 'reviewer', 'process': {'evidence': evidence}}]})
            self.assertEqual(row['requested_reply_cap'], expected_cap)
            self.assertEqual(row['reported_output_tokens'], [request['provider_output_tokens']])
            expected_remedy = 'remaining context' if request['provider_output_tokens'] < cap else 'env save --max-tokens'
            self.assertIn(expected_remedy, row['remedy'])
            print(json.dumps({'case': case, 'diagnostic': row}), flush=True)

    def test_cut_at_requested_and_lower_provider_caps(self):
        for provider_cap in (1024, 768):
            with self.subTest(provider_cap=provider_cap):
                self.listing(32768, provider_cap=provider_cap)
                self.save('--max-tokens', '1024')
                self.observe('provider-length-stop', self.saved(), 0, 1024, exact=True, truncated=True)

    def test_quickstart_and_saved_choice(self):
        self.listing(32768, multiple=False)
        session = self.start()
        self.observe('quickstart-default', self.saved(), 0, 10240, exact=True)

        self.listing(32768)
        legacy = self.save('--max-tokens', '4096', '--session', session)
        self.assertNotIn('max_tokens', legacy['defaults'])
        before = self.saved_path.read_bytes()
        again = json.loads(self.pi('quickstart', '--base-url', self.base, '--model', MODEL, '--format', 'json',
                                  PI_LAB_SESSION=session).stdout)
        self.assertEqual(again['steps'][1]['detail']['action'], 'reused')
        self.assertEqual(self.saved_path.read_bytes(), before)
        self.observe('reused-previous-default', self.saved(), 0, 4096, exact=True)

        explicit = self.save('--max-tokens', '6144', '--max-tokens-field', 'max_completion_tokens')
        self.assertNotIn('max_tokens', explicit['defaults'])
        self.observe('explicit', self.saved(), 0, 6144, exact=True)

    def test_quickstart_with_multiple_models_uses_the_selected_window(self):
        self.listing(32768)
        self.start('--model', MODEL)
        self.observe('quickstart-selected-model', self.saved(), 0, 10240, exact=True)

    def test_env_save_short_long_and_overflow(self):
        for context, cap in REPLY_LIMIT_CASES:
            with self.subTest(context=context):
                self.listing(context)
                saved = self.save()
                self.assertEqual(saved['defaults']['context_window']['value'], context)
                self.assertEqual(saved['defaults']['context_window']['source'], 'reported by the server as max_model_len')
                self.assertEqual(saved['defaults']['max_tokens']['value'], cap)
                endpoint = self.saved()
                self.assertEqual((endpoint['context_window'], endpoint['max_tokens']), (context, cap))
                self.observe('env-save-short', endpoint, 0, cap, exact=True)
                self.observe('env-save-long', endpoint, context - cap - 2048, cap)
                self.observe('env-save-overflow', endpoint, context, cap, overflow=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pi', required=True, type=Path, help=f'Executable for reviewed Pi {NEWEST}')
    args = parser.parse_args()
    ScriptedReplyCaps.pi_binary = args.pi.absolute()
    node = shutil.which('node')
    if not os.access(ScriptedReplyCaps.pi_binary, os.X_OK) or node is None:
        parser.error('An executable Pi and node on PATH are required')
    ScriptedReplyCaps.node_binary = Path(node).absolute()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ScriptedReplyCaps)
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
