"""HTTP openers that never follow a redirect.

The standard opener repeats a request at the address that a redirect names, with its headers: the key of the
model endpoint goes to whatever host the server, or somebody in front of it, writes into `Location`. Here every
redirect ends the request, also one to the same host. The error names the host of the target and nothing else:
the rest of the address is text of the server and may carry a secret.
"""
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

# How the container side starts its error line, and how the host finds it again.
MARK = 'Endpoint redirected: '


def target_host(location, base):
    """The host that a Location header names, as printable text of one line."""
    try:
        host = urlsplit(urljoin(base, location)).hostname
    except ValueError:
        host = None
    if not location or not host:
        return 'an address without a host'
    shown = ''.join(ch if ch.isprintable() else f'\\x{ord(ch):02x}' if ord(ch) < 256 else f'\\u{ord(ch):04x}' for ch in host)
    return 'host ' + shown[:253]


class EndpointRedirected(URLError):
    """The server answered with a redirect. No second request was sent."""

    def __init__(self, status, location, url):
        super().__init__(f'the server answers with a redirect (HTTP {status}) to {target_host(location, url)}; redirects are not followed')


class _Refuse(HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        location = headers.get('Location') or headers.get('URI') or ''
        fp.close()
        raise EndpointRedirected(code, location, req.full_url) from None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def opener(*handlers):
    """`build_opener` with every redirect refused."""
    return build_opener(*handlers, _Refuse())


def urlopen(url, timeout):
    """`urllib.request.urlopen` with every redirect refused."""
    return opener().open(url, timeout=timeout)
