"""The suite and its tools start HTTP servers only through the numeric helper; a plain server fails here."""
import ast
import http.client
import http.server
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import numeric_server

PLAIN = {'HTTPServer', 'ThreadingHTTPServer'}
# The helper itself, the guard that starts the plain servers to show they fail, and the diagnostic that measures
# the plain server's startup cost on purpose.
ALLOWED = {'tests/numeric_server.py', 'tests/test_server_start_paths.py', 'tools/ci/macos_diagnostics.py'}


def violations(source, path):
    """Each use of a plain server class in `source` that is neither a helper base nor an allowed file."""
    tree = ast.parse(source)
    if path in ALLOWED:
        return []
    # A subclass that overrides server_bind is a fix of its own (tools/qualification/service.py); its base is allowed.
    allowed = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(isinstance(item, ast.FunctionDef) and item.name == 'server_bind' for item in node.body):
            allowed.update(id(base) for base in node.bases)
    # Names the plain classes under another name: `from http.server import HTTPServer as H`.
    aliases = {alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == 'http.server'
               for alias in node.names if alias.name in PLAIN and alias.asname}
    found = []
    for node in ast.walk(tree):
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
        if (name in PLAIN or name in aliases) and id(node) not in allowed:
            found.append(f'{path}:{node.lineno} {name}')
        # A name looked up at run time: getattr(http.server, 'HTTPServer').
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr' and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant) and node.args[1].value in PLAIN):
            found.append(f'{path}:{node.lineno} getattr {node.args[1].value}')
    return found


def scanned():
    for pattern in ('tests/*.py', 'tools/**/*.py'):
        for file in sorted(ROOT.glob(pattern)):
            yield file.relative_to(ROOT).as_posix(), file.read_text()


class NumericServerTests(unittest.TestCase):
    def test_no_test_or_tool_uses_a_plain_server_class(self):
        found = [item for path, source in scanned() for item in violations(source, path)]
        self.assertEqual(found, [], 'use tests/numeric_server.py instead of the plain server')

    def test_the_check_refuses_a_plain_server_and_accepts_the_helper_and_a_numeric_override(self):
        plain = 'from http.server import ThreadingHTTPServer\nserver = ThreadingHTTPServer((\"127.0.0.1\", 0), None)\n'
        self.assertEqual(violations(plain, 'tests/test_example.py'), ['tests/test_example.py:2 ThreadingHTTPServer'])
        attribute = 'import http.server\nserver = http.server.HTTPServer((\"127.0.0.1\", 0), None)\n'
        self.assertEqual(len(violations(attribute, 'tools/x.py')), 1)
        aliased = 'from http.server import HTTPServer as H\nserver = H((\"127.0.0.1\", 0), None)\n'
        self.assertEqual(violations(aliased, 'tests/test_example.py'), ['tests/test_example.py:2 H'])
        module_alias = 'import http.server as hs\nserver = hs.HTTPServer((\"127.0.0.1\", 0), None)\n'
        self.assertEqual(len(violations(module_alias, 'tests/test_example.py')), 1)
        looked_up = 'import http.server\nserver = getattr(http.server, \"HTTPServer\")((\"127.0.0.1\", 0), None)\n'
        self.assertEqual(violations(looked_up, 'tests/test_example.py'), ['tests/test_example.py:2 getattr HTTPServer'])
        override = ('from http.server import ThreadingHTTPServer\nclass Server(ThreadingHTTPServer):\n'
                    '    def server_bind(self):\n        pass\n')
        self.assertEqual(violations(override, 'tools/qualification/service.py'), [])
        self.assertEqual(violations('x = numeric_server.NumericHTTPServer', 'tests/test_example.py'), [])
        self.assertEqual(violations(plain, 'tests/numeric_server.py'), [])

    def test_helper_binds_a_numeric_address_without_a_name_lookup(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200);self.send_header('Content-Length', '2');self.end_headers();self.wfile.write(b'ok')
            def log_message(self, *_):
                pass
        for cls in (numeric_server.NumericThreadingHTTPServer, numeric_server.NumericHTTPServer):
            with self.subTest(cls=cls.__name__), mock.patch.object(socket, 'getfqdn', side_effect=AssertionError('name lookup')):
                server = cls(('127.0.0.1', 0), Handler)
                self.addCleanup(server.server_close)
                thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
                thread.start()
                self.addCleanup(server.shutdown)
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
                connection.request('GET', '/')
                self.assertEqual(connection.getresponse().read(), b'ok')
                connection.close()


if __name__ == '__main__':
    unittest.main()
