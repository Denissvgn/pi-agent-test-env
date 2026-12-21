"""Host spellings that the container route must not count as loopback, and the '@' outside the authority."""
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'skill' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import container_route


class ContainerRouteSpellingTests(unittest.TestCase):
    def test_ipv4_shaped_host_with_arabic_indic_digits_is_not_loopback(self):
        # The digits are not ASCII, so 127.0.0.1 is not what the host names.
        url = 'http://\u0661\u0662\u0667.0.0.1:8080/v1'
        self.assertNotEqual(container_route.classify(url), 'loopback')
        self.assertFalse(container_route.loops_back(url))

    def test_at_sign_in_query_or_fragment_does_not_change_the_host(self):
        for url, expected in (('http://model.example/p?x@localhost', 'other'),
                              ('http://model.example/#@127.0.0.1', 'other'),
                              ('http://model.example/p?u=a@127.0.0.1:9/x', 'other'),
                              ('http://host.docker.internal/?x@127.0.0.1', 'docker-host')):
            with self.subTest(url=url):
                self.assertEqual(container_route.classify(url), expected)
                self.assertFalse(container_route.loops_back(url))

    def test_at_sign_in_query_keeps_the_docker_host_rewrite_to_the_host_only(self):
        self.assertEqual(container_route.host_route('http://host.docker.internal:8080/x?y@z'),
                         'http://127.0.0.1:8080/x?y@z')
        self.assertEqual(container_route.host_route('http://gateway.docker.internal/#@a'),
                         'http://127.0.0.1/#@a')


if __name__ == '__main__':
    unittest.main()
