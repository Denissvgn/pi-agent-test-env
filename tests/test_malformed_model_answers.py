"""An answer of the model server that is no answer: the runner names it in its own words, on the host and in the container."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import threading
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import delegate  # noqa: E402
import lab_env  # noqa: E402
import no_redirects  # noqa: E402
import pi_lab as lab  # noqa: E402
from test_interrupt_and_preflight_causes import KEY, Runner  # noqa: E402
from test_unreadable_outbox import ESCAPES, controls_in, strict  # noqa: E402

TEXT = 'text-that-only-the-server-wrote'


def answer(body, head=b'HTTP/1.1 200 OK'):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return head + b'\r\nContent-Length: %d\r\n\r\n' % len(raw) + raw


class RawServer:
    """Sends the bytes `data` for every path that ends with `where`, and a listing of the model for every other one."""

    LISTING = answer({'data': [{'id': 'fixture-model', 'context_window': 8192}]})

    def __init__(self, data, where=''):
        self.data, self.where = data, where
        self.socket = socket.create_server(('127.0.0.1', 0))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            with connection, contextlib.suppress(OSError, IndexError):
                connection.settimeout(20)
                request = b''
                while b'\r\n\r\n' not in request and (more := connection.recv(65536)):
                    request += more
                connection.sendall(self.data if request.split()[1].decode().endswith(self.where) else self.LISTING)

    def close(self):
        # Closing alone does not wake a thread that waits in accept() on Linux.
        with contextlib.suppress(OSError):
            self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()


# Status lines: those that begin like a line of the worker, and others.
STATUS_LINES = [start + TEXT for start, _ in lab.PREFLIGHT_LINES] + [
    'HTTP 401 from /' + TEXT, 'HTTP 403 from /' + TEXT, 'HTTP 500 from /' + TEXT, no_redirects.MARK + TEXT + '.example',
    'PI_LAB_ERROR: HTTP 401 from /' + TEXT, TEXT, '\x1b]0;' + TEXT + '\x07', 'HTTP/9.' + TEXT + ' 200 OK', 'HTTP/1.1 ' + TEXT + ' OK']
OTHER = {'nothing': b'', 'a wrong chunk': b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n' + TEXT.encode() + b'\r\n',
         'too many headers': b'HTTP/1.1 200 OK\r\n' + (TEXT + ': x\r\n').encode() * 200 + b'\r\n',
         'nested JSON': answer(b'[' * 200_000), 'no UTF-8': answer(b'"\xff\xfe' + TEXT.encode() + b'"')}
ANSWERS = {**{line: line.encode('latin-1') + b'\r\n\r\n' for line in STATUS_LINES}, **OTHER}


class Container(Runner):
    def ask(self, data, command, where=''):
        server = RawServer(data, where)
        try:
            name = f'{command}-{server.port}'
            self.endpoint(name + '.json', server.port)
            words = self.words(command, self.root / name, name + '.json')
            words[words.index('--lock-file') + 1] = str(self.root / (name + '.lease'))
            return self.line(words)
        finally:
            server.close()

    def same(self, where, commands, answers):
        cases = [(name, command) for name in answers for command in commands]
        with ThreadPoolExecutor(4) as pool:
            found = list(pool.map(lambda case: self.ask(answers[case[0]], case[1], where), cases))
        for (name, command), done in zip(cases, found):
            with self.subTest(answer=name, command=command):
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertEqual(controls_in(done.stdout + done.stderr), [])
                failure, document = self.failure(done.stderr), strict(done.stdout)
                self.assertEqual((failure['status'], failure['reason'], failure['remedy']),
                                 ('BLOCKED', 'preflight-failed', lab.remedy('preflight-failed')))
                recorded = document if command == 'preflight' else document['infrastructure']
                self.assertEqual((recorded['reason'], recorded['remedy']), (failure['reason'], failure['remedy']))
                self.assertNotIn(TEXT, json.dumps([failure, recorded['reason'], recorded['remedy'], document.get('verdict')]))

    def test_run_names_a_malformed_answer_in_its_own_words(self):
        self.same('/models', ('run',), ANSWERS)

    def test_smoke_names_a_malformed_answer_in_its_own_words(self):
        self.same('/models', ('smoke',), ANSWERS)

    def test_preflight_names_a_malformed_answer_in_its_own_words(self):
        self.same('/models', ('preflight',), ANSWERS)

    def test_a_malformed_answer_to_a_later_request_is_named_alike(self):
        lines = {name: ANSWERS[name] for name in STATUS_LINES}
        self.same('/props', ('preflight',), lines)
        self.same('/chat/completions', ('preflight',), {**lines, **OTHER})


class Host(Runner):
    """The commands that ask the server from the host."""

    ANSWERS = {
        'status line': ('HTTP 401 from /' + TEXT + '\x1b[2J').encode() + b'\r\n\r\n', 'nested JSON': answer(b'[' * 200_000),
        'nested value': answer(b'{"data": [{"id": "fixture-model", "meta": {"n_params": ' + b'[' * 3000 + b']' * 3000 + b'}}]}'),
        'infinite number': answer(b'{"data": [{"id": "fixture-model", "context_window": 8192, "meta": {"n_params": NaN, "size": 1e999}}]}'),
        'no UTF-8': answer(b'\xff\xfe\xff'), 'an object as id': answer({'data': [{'id': {'a': 1}}]}),
        'an object as listing': answer({'data': {'a': 1}}), 'half of a character': answer({'data': [{'id': 'm\ud800', 'context_window': 8192}]}),
        'an option as id': answer({'data': [{'id': '--no-verify', 'context_window': 8192}]}),
        'control characters': answer({'data': [{'id': TEXT + ESCAPES + str(number), 'context_window': 8192} for number in range(2)]}),
    }

    def commands(self, port):
        base, own = f'http://127.0.0.1:{port}/v1', f'http://host.docker.internal:{port}/v1'
        quickstart = ['quickstart', '--base-url', own, '--host-base-url', base, '--yes']
        return {'discover': ['env', 'discover', '--base-url', base],
                'save': ['env', 'save', '--base-url', own, '--host-base-url', base, '--model', 'fixture-model', '--session', 's'],
                'doctor': ['doctor', '--endpoint', str(self.root / 'raw.json'), '--lock-file', str(self.root / 'lease'), '--format', 'json'],
                'doctor text': ['doctor', '--endpoint', str(self.root / 'raw.json'), '--lock-file', str(self.root / 'lease')],
                'quickstart': quickstart, 'quickstart json': [*quickstart, '--format', 'json']}

    def test_doctor_env_and_quickstart_print_plain_text_and_valid_json(self):
        for name, data in self.ANSWERS.items():
            server = RawServer(data)
            self.endpoint('raw.json', server.port)
            try:
                for command, words in self.commands(server.port).items():
                    with self.subTest(answer=name, command=command):
                        done = self.line(words, PI_API_KEY=KEY, PI_LAB_SESSION='s')
                        shown = done.stdout + done.stderr
                        self.assertNotIn(done.returncode, (1, 70), shown)
                        self.assertEqual(controls_in(shown), [])
                        self.assertNotIn('Traceback', shown)
                        if command in ('discover', 'doctor', 'quickstart json'):
                            document = strict(done.stdout)
                            self.assertNotIn(TEXT, json.dumps([document.get('reason'), document.get('remedy')]))
                        if name == 'status line':
                            self.assertNotIn(TEXT, shown)
            finally:
                server.close()

    def test_a_saved_environment_is_checked_against_a_malformed_answer(self):
        server = RawServer(RawServer.LISTING)
        self.addCleanup(server.close)
        saved = self.line([*self.commands(server.port)['save'], '--no-verify', '--context-window', '8192'], PI_API_KEY=KEY)
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        server.data = self.ANSWERS['status line']
        for words in (['env', 'check', '--session', 's'], ['env', 'status', '--session', 's']):
            with self.subTest(command=words[1]):
                done = self.line(words, PI_API_KEY=KEY)
                self.assertEqual((done.returncode, controls_in(done.stdout + done.stderr)), (12, []), done.stdout + done.stderr)
                self.assertNotIn(TEXT, done.stdout + done.stderr)
                strict(done.stdout)

    def test_the_text_of_an_http_failure_is_left_out(self):
        import http.client
        for failure in (http.client.BadStatusLine(TEXT), http.client.LineTooLong(TEXT), http.client.UnknownProtocol(TEXT)):
            self.assertNotIn(TEXT, ' '.join(lab_env.classify_http(failure)))
            self.assertIn(type(failure).__name__, lab_env.cause(failure))


if __name__ == '__main__':
    unittest.main()
