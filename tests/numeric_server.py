"""HTTP servers for tests that bind a numeric address and never look up a name.

HTTPServer.server_bind asks the resolver for the host's full name, which can take longer than a test waits on
a slow runner. These classes keep the bind and skip that lookup. Use them instead of the plain servers.
"""
from http.server import HTTPServer, ThreadingHTTPServer
from socketserver import TCPServer


class _Numeric:
    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class NumericHTTPServer(_Numeric, HTTPServer):
    pass


class NumericThreadingHTTPServer(_Numeric, ThreadingHTTPServer):
    pass
