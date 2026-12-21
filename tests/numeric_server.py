"""HTTP servers for tests that bind a numeric address and never look up a name.

HTTPServer.server_bind asks the resolver for the host's full name, which can take longer than a test waits on
a slow runner. These classes keep the bind and skip that lookup. Use them instead of the plain servers.
"""
from http.server import HTTPServer, ThreadingHTTPServer
from socketserver import TCPServer


def _numeric_bind(self):
    TCPServer.server_bind(self)
    self.server_name, self.server_port = self.server_address[:2]


def numeric(base):
    """A subclass of a server class whose bind skips the host name lookup. The base class itself is not changed."""
    return type(base.__name__ + 'Numeric', (base,), {'server_bind': _numeric_bind})


class _Numeric:
    server_bind = _numeric_bind


class NumericHTTPServer(_Numeric, HTTPServer):
    pass


class NumericThreadingHTTPServer(_Numeric, ThreadingHTTPServer):
    pass
