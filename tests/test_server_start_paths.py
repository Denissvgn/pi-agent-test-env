"""No test in the suite starts a plain HTTP server that looks up the host's name.

HTTPServer.server_bind calls socket.getfqdn. Importing this module (the test loader imports every test module before the
first test runs) wraps socket.getfqdn for the rest of the process: a call made from http.server fails with a message that
names the remedy, in whichever test module it happens, so no list of modules has to be kept. Any other caller of getfqdn
gets the real function. A module run on its own is checked only when this module is loaded with it.
"""
import http.server
import socket
import sys
import threading
from pathlib import Path
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
import numeric_server

MESSAGE = 'a test started a plain HTTP server, which looks up the host name; use tests/numeric_server.py'
_real_getfqdn = getattr(socket.getfqdn, 'real', socket.getfqdn)


def _getfqdn_unless_asked_by_the_http_server(*args, **kwargs):
    if sys._getframe(1).f_globals.get('__name__') == 'http.server':
        raise AssertionError(MESSAGE)
    return _real_getfqdn(*args, **kwargs)


_getfqdn_unless_asked_by_the_http_server.real = _real_getfqdn
socket.getfqdn = _getfqdn_unless_asked_by_the_http_server


class _Handler(http.server.BaseHTTPRequestHandler):
    pass


class ServerStartPathTests(unittest.TestCase):
    def test_the_trap_is_installed_for_the_whole_process(self):
        self.assertIs(socket.getfqdn, _getfqdn_unless_asked_by_the_http_server)

    def test_a_plain_server_fails_to_start_and_a_numeric_one_starts(self):
        for plain in (http.server.HTTPServer, http.server.ThreadingHTTPServer):
            with self.subTest(plain=plain.__name__), self.assertRaisesRegex(AssertionError, 'plain HTTP server'):
                plain(('127.0.0.1', 0), _Handler)
        for cls in (numeric_server.NumericHTTPServer, numeric_server.NumericThreadingHTTPServer,
                    numeric_server.numeric(http.server.HTTPServer)):
            with self.subTest(numeric=cls.__name__):
                server = cls(('127.0.0.1', 0), _Handler)
                server.server_close()

    def test_a_caller_other_than_the_http_server_gets_the_real_function(self):
        calls = []
        with mock.patch(__name__ + '._real_getfqdn', side_effect=lambda *a: calls.append(a) or 'host.example'):
            self.assertEqual(socket.getfqdn('x'), 'host.example')
        self.assertEqual(calls, [('x',)])

    def test_a_server_started_on_a_thread_is_covered_too(self):
        failures = []

        def start():
            try:
                http.server.HTTPServer(('127.0.0.1', 0), _Handler)
            except AssertionError as error:
                failures.append(str(error))

        thread = threading.Thread(target=start)
        thread.start()
        thread.join(30)
        self.assertEqual(failures, [MESSAGE])


if __name__ == '__main__':
    unittest.main()
