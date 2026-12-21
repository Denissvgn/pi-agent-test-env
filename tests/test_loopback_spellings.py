"""container_route.loops_back counts only a host that is written correctly as loopback.

classify calls a host with a space or a control character in it 'other', and so must loops_back: inet_aton takes
`127.0.0.1` followed by a line break, a tab or a space, but such a host is a wrong host. A host with a character
outside ASCII is never loopback either, not even when name resolution would map it onto ASCII digits and dots.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'skill' / 'scripts'))
import container_route  # noqa: E402


class WrongHostTests(unittest.TestCase):
    def test_a_number_followed_by_a_space_or_a_control_character_is_not_loopback(self):
        for number in ('127.0.0.1', '127.1', '2130706433', '0x7f000001', '0177.0.0.1', '0.0.0.0', '0'):
            for tail in ('\n', '\r', '\r\n', '\t', ' ', '\x0b', '\x0c', '\x00', ' x', '\nlocalhost'):
                for url in (f'http://{number}{tail}:8080/v1', f'http://{number}{tail}/v1', f'http://{number}{tail}'):
                    with self.subTest(url=url):
                        self.assertEqual(container_route.classify(url), 'other')
                        self.assertIs(container_route.loops_back(url), False)

    def test_characters_outside_ascii_are_never_loopback(self):
        for host in ('\uff11\uff12\uff17.0.0.1',            # fullwidth digits
                     '127\u30020\u30020\u30021',            # ideographic full stops
                     '127\uff0e0\uff0e0\uff0e1',            # fullwidth full stops
                     '\uff10',                              # fullwidth zero, the one-number form of 0.0.0.0
                     '\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54',  # fullwidth letters of localhost
                     '\u0661\u0662\u0667.0.0.1'):           # Arabic-Indic digits
            with self.subTest(host=host):
                url = f'http://{host}:8080/v1'
                self.assertEqual(container_route.classify(url), 'other')
                self.assertIs(container_route.loops_back(url), False)

    def test_the_ascii_spellings_still_loop_back(self):
        for host in ('127.0.0.1', '127.1', '2130706433', '0x7f000001', '0177.0.0.1', '0', 'localhost.', 'LOCALHOST',
                     'ip6-localhost', '[::1]', '[::ffff:7f00:1]', '[::]'):
            with self.subTest(host=host):
                self.assertIs(container_route.loops_back(f'http://{host}:8080/v1'), True)


if __name__ == '__main__':
    unittest.main()
