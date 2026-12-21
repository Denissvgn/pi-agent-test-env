"""Classify a URL by its host and rewrite docker-host URLs to a loopback address.

classify(url) takes a URL string and returns one of 'loopback',
'docker-host' or 'other':

* 'loopback'    - hosts localhost, 0.0.0.0, ::1 and any IPv4 address in
                  127.0.0.0/8.
* 'docker-host' - host.docker.internal and gateway.docker.internal.
* 'other'       - every other host.

The scheme must be http or https (case-insensitive); anything else, a
missing scheme or a URL without a host raises ValueError. Host names are
compared without regard to ASCII letter case; port, path, query, user
information and brackets around IPv6 literals do not affect the class.

host_route(url) returns the URL as text with only the host replaced: for
'docker-host' URLs the host text becomes 127.0.0.1 and every other
character is kept exactly; for 'loopback' and 'other' the URL is returned
unchanged. URLs that classify rejects raise ValueError.

The full specification is the header comment of tests/test_container_route.py.

loops_back(url) answers the question that matters before a URL is used inside a
container: does its host reach the machine that sends the request? It is true
for the class 'loopback' and for the other ASCII spellings that resolvers
accept. A host with a character outside ASCII is never loopback, not even one
that name resolution would map onto ASCII digits (fullwidth digits, an
ideographic full stop), and neither is a host with a space or a control
character in it: such a host is a wrong host, never a spelling of this one.
"""

import ipaddress
import re
import socket

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_IPV4_RE = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){3}")

_LOOPBACK_HOSTS = frozenset(("localhost", "0.0.0.0", "::1"))
_DOCKER_HOSTS = frozenset(("host.docker.internal", "gateway.docker.internal"))

# str.lower() also maps non-ASCII letters (the Kelvin sign to "k") onto ASCII
# ones, which would turn another name into a special one: fold ASCII only.
_ASCII_LOWER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}


def _split_host(url):
    """Return the host of url, ASCII letters lower-cased, or raise ValueError.

    Error messages name the problem only: a URL can hold a password.
    """
    if not isinstance(url, str):
        raise ValueError("url must be a str, not %r" % type(url).__name__)

    match = _SCHEME_RE.match(url)
    if match is None:
        raise ValueError("missing or invalid scheme")
    if match.group(1).lower() not in ("http", "https"):
        raise ValueError("scheme is not http(s)")
    rest = url[match.end():]

    # Authority ends at the first /, ? or #.
    end = len(rest)
    for i, ch in enumerate(rest):
        if ch in "/?#":
            end = i
            break
    authority = rest[:end]

    # Drop user information (everything up to the last '@').
    at = authority.rfind("@")
    if at != -1:
        authority = authority[at + 1:]

    if authority.startswith("["):
        close = authority.find("]")
        if close == -1:
            raise ValueError("unterminated IPv6 literal")
        host = authority[1:close]
        remainder = authority[close + 1:]
        if remainder and not remainder.startswith(":"):
            raise ValueError("invalid authority")
    else:
        # Drop the port, if present.
        host = authority.rsplit(":", 1)[0] if ":" in authority else authority

    if not host:
        raise ValueError("missing host")
    return host.translate(_ASCII_LOWER)


def _is_ipv4_in_loopback(host):
    if _IPV4_RE.fullmatch(host) is None:
        return False
    parts = host.split(".")
    for part in parts:
        if int(part) > 255:
            return False
    return parts[0] == "127"


def classify(url):
    """Return 'loopback', 'docker-host' or 'other' for url.

    Raises ValueError for URLs whose scheme is not http/https or that have
    no host.
    """
    host = _split_host(url)
    if host in _LOOPBACK_HOSTS or _is_ipv4_in_loopback(host):
        return "loopback"
    if host in _DOCKER_HOSTS:
        return "docker-host"
    return "other"


# Docker writes these two into /etc/hosts of every container, beside localhost.
_LOOPBACK_ALIASES = frozenset(("localhost", "ip6-localhost", "ip6-loopback"))
# The characters of the decimal, octal and hex forms of an IPv4 address.
_INET_ATON_RE = re.compile(r"[0-9a-fx.]+")


def loops_back(url):
    """Return whether the host of url is the machine that sends the request.

    Beside what classify calls 'loopback' these are the long and the mapped
    forms of an IPv6 address, the unspecified address, the short, octal, hex and
    one-number forms of an IPv4 address and a final dot, all in ASCII. Raises
    ValueError as classify does. No name is looked up.
    """
    if classify(url) == "loopback":
        return True
    host = _split_host(url).removesuffix(".")
    if not host.isascii():
        return False
    if host in _LOOPBACK_ALIASES:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # inet_aton also takes a number followed by a space, a line break or
        # anything after them: only the characters of its number forms count.
        if _INET_ATON_RE.fullmatch(host) is None:
            return False
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        except (OSError, ValueError):
            return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified


def host_route(url):
    """Return url with only its host replaced by 127.0.0.1 for docker hosts.

    'loopback' and 'other' URLs are returned unchanged. URLs that classify
    rejects raise ValueError.
    """
    cls = classify(url)
    if cls != "docker-host":
        return url

    match = _SCHEME_RE.match(url)
    rest = url[match.end():]

    end = len(rest)
    for i, ch in enumerate(rest):
        if ch in "/?#":
            end = i
            break
    authority = rest[:end]

    at = authority.rfind("@")
    host_text = authority if at == -1 else authority[at + 1:]

    if host_text.startswith("["):
        close = host_text.find("]")
        start, stop = 1, close
    elif ":" in host_text:
        start, stop = 0, host_text.rfind(":")
    else:
        start, stop = 0, len(host_text)

    offset = at + 1  # host_text starts here within authority
    new_authority = (
        authority[:offset + start] + "127.0.0.1" + authority[offset + stop:]
    )
    return url[:match.end()] + new_authority + rest[end:]
