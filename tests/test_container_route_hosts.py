# Extra checks for container_route: how a host is read from a URL.
#
# The protected specification (tests/test_container_route.py) leaves these
# traps open, so they are pinned here:
#   * only the ASCII digits 0-9 make a dotted number an IPv4 address, and the
#     whole host must match (no trailing line break, no other digit script);
#   * letter case is folded for ASCII letters only, so a non-ASCII letter that
#     str.lower() maps onto an ASCII one never turns another name into a
#     special one;
#   * a docker host name inside square brackets is replaced between the
#     brackets, which stay;
#   * no exception text holds the URL or any part of it (a URL can hold a
#     password), including the text of chained exceptions.

import sys
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent / "skill" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.append(str(_SCRIPTS))

import container_route  # noqa: E402

SECRET = "pw-4f9c1e7a"


def _chain_text(exc):
    """Return the text of exc and of every exception chained to it."""
    parts = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(str(exc))
        parts.append(repr(exc.args))
        exc = exc.__cause__ or exc.__context__
    return "\n".join(parts)


class IPv4DigitTests(unittest.TestCase):
    def test_other_digit_scripts_are_not_an_ipv4_address(self):
        for digit in ("\u0661", "\u0967", "\uff11", "\u00b9"):
            for host in (
                "127.0.0." + digit,
                digit + "27.0.0.1",
                "127.0." + digit + ".1",
                "\uff11\uff12\uff17.0.0.1",
            ):
                with self.subTest(host=host):
                    url = "http://" + host + "/"
                    self.assertEqual(container_route.classify(url), "other")
                    self.assertEqual(container_route.host_route(url), url)

    def test_whole_host_must_match(self):
        for tail in ("\n", "\r", "\r\n", "\t", " ", "\x00"):
            with self.subTest(tail=repr(tail)):
                url = "http://127.0.0.1" + tail + "/x"
                self.assertEqual(container_route.classify(url), "other")
                url = "http://127.0.0.1" + tail
                self.assertEqual(container_route.classify(url), "other")

    def test_ascii_loopback_addresses_still_loopback(self):
        for host in ("127.0.0.0", "127.0.0.1", "127.255.255.255"):
            with self.subTest(host=host):
                self.assertEqual(
                    container_route.classify("http://" + host + "/"), "loopback"
                )


class AsciiCaseTests(unittest.TestCase):
    def test_non_ascii_letters_do_not_fold_onto_special_names(self):
        # U+212A KELVIN SIGN lower-cases to "k"; U+0130 and U+0131 are the
        # dotted capital I and the dotless small i.
        for host in (
            "host.doc\u212ber.internal",
            "gateway.doc\u212ber.internal",
            "HOST.DOC\u212aER.INTERNAL",
            "host.docker.\u0130nternal",
            "host.docker.\u0131nternal",
            "host.docker.internal\u212a",
            "loca\u017fhost",
        ):
            with self.subTest(host=host):
                url = "http://" + host + "/p"
                self.assertEqual(container_route.classify(url), "other")
                self.assertEqual(container_route.host_route(url), url)

    def test_ascii_upper_case_still_folds(self):
        self.assertEqual(
            container_route.classify("HTTP://Host.DOCKER.Internal:80/"),
            "docker-host",
        )
        self.assertEqual(
            container_route.classify("http://LOCALHOST"), "loopback"
        )


class BracketedHostRouteTests(unittest.TestCase):
    def test_brackets_stay_around_the_replaced_host(self):
        self.assertEqual(
            container_route.host_route("http://u:p@[host.docker.internal]:80/x?y#z"),
            "http://u:p@[127.0.0.1]:80/x?y#z",
        )
        self.assertEqual(
            container_route.host_route("https://[Gateway.Docker.Internal]"),
            "https://[127.0.0.1]",
        )


class ErrorTextTests(unittest.TestCase):
    BAD_URLS = (
        "ftp://user:%s@localhost/p?q=%s" % (SECRET, SECRET),
        "gopher://%s@host.docker.internal/%s" % (SECRET, SECRET),
        "%s@localhost/%s" % (SECRET, SECRET),
        "//user:%s@localhost/" % SECRET,
        "%s://localhost/" % SECRET,
        "http://user:%s@[::1/%s" % (SECRET, SECRET),
        "http://user:%s@[::1]x/%s" % (SECRET, SECRET),
        "http://user:%s@:8080/%s" % (SECRET, SECRET),
        "http://user:%s@/%s" % (SECRET, SECRET),
        "http:///%s" % SECRET,
        "http://%s@" % SECRET,
        "%s" % SECRET,
    )

    def _errors(self, url):
        for func in (container_route.classify, container_route.host_route):
            with self.assertRaises(ValueError) as caught:
                func(url)
            yield _chain_text(caught.exception)

    def test_every_rejection_is_a_value_error(self):
        for url in self.BAD_URLS:
            with self.subTest(url=url):
                list(self._errors(url))

    def test_no_exception_text_holds_user_information_or_the_url(self):
        for url in self.BAD_URLS:
            with self.subTest(url=url):
                for text in self._errors(url):
                    self.assertNotIn(SECRET, text)
                    self.assertNotIn("user:", text)
                    self.assertNotIn(url, text)
                    self.assertNotIn("localhost", text)
                    self.assertNotIn("docker", text)

    def test_non_text_argument_names_only_its_type(self):
        for value in (None, 5, b"http://localhost/"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as caught:
                    container_route.classify(value)
                self.assertNotIn("localhost", _chain_text(caught.exception))


if __name__ == "__main__":
    unittest.main()
