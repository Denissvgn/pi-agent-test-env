"""SKILL.md is what a parent agent acts on: what it names must exist, its blocks must run as written and it stays
short. Offline: the command line is only parsed."""
import argparse
import collections
import contextlib
import io
import json
from pathlib import Path
import re
import shlex
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab

PAGE = (ROOT / 'SKILL.md').read_text(encoding='utf-8')
BLOCK = re.compile(r'^```bash\n(.*?)^```$', re.MULTILINE | re.DOTALL)


def command_options():
    """Each command of pi_lab.py, as a tuple of words, with the options that its --help lists."""
    found = {}

    def walk(parser, words):
        found[words] = {option for action in parser._actions if action.help != argparse.SUPPRESS
                        for option in action.option_strings}
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    walk(child, (*words, name))

    walk(lab.parser(), ())
    return found


def command_of(words, commands):
    """The longest command that these words start with."""
    end = 0
    while end < len(words) and tuple(words[:end + 1]) in commands:
        end += 1
    return tuple(words[:end])


class SkillPageTests(unittest.TestCase):
    def block_lines(self):
        return [line for block in BLOCK.findall(PAGE) for line in block.splitlines() if line.strip()]

    def test_the_page_and_its_description_stay_short_and_match_skill_json(self):
        self.assertLessEqual(len(PAGE.splitlines()), 220)
        self.assertLessEqual(len(PAGE.split()), 3600)
        description = re.search(r'^description: "(.*)"$', PAGE, re.MULTILINE).group(1)
        self.assertLessEqual(len(description), 450)
        self.assertEqual(description, json.loads((ROOT / 'skill.json').read_text())['description'])

    def test_every_command_and_option_in_a_block_exists(self):
        commands = command_options()
        self.assertTrue(self.block_lines())
        for line in self.block_lines():
            with self.subTest(line=line):
                tokens = shlex.split(line)
                start = next(i for i, token in enumerate(tokens) if token.endswith('/pi_lab.py')) + 1
                command = command_of(tokens[start:], commands)
                self.assertTrue(command, 'unknown command')
                self.assertEqual([t for t in tokens[start:] if t.startswith('--') and t not in commands[command]], [])
                with contextlib.redirect_stderr(io.StringIO()):
                    lab.parser().parse_args(tokens[start:])

    def test_every_command_and_option_in_the_text_exists(self):
        commands = command_options()
        anywhere = set().union(*commands.values())
        for span in re.findall(r'`([^`\n]+)`', BLOCK.sub('', PAGE)):
            words = span.split()
            command = command_of(words, commands)
            if command or words[0].startswith('--'):
                allowed = commands[command] if command else anywhere
                with self.subTest(span=span):
                    self.assertEqual([w for w in words if w.startswith('--') and w not in allowed], [])

    def test_every_block_runs_on_its_own(self):
        # A harness shell keeps no variable between calls, the platform depends on the host, and storing a key
        # asks the user at a hidden prompt.
        for line in self.block_lines():
            with self.subTest(line=line):
                self.assertNotIn('$', line)
                self.assertNotIn('--platform', line)
                self.assertNotIn('secrets set', line)

    def test_the_reference_map_lists_every_reference_page_once(self):
        section = PAGE.split('\n## Reference map\n', 1)[1].split('\n## ', 1)[0]
        listed = collections.Counter(re.findall(r'\]\(references/([^)#]+)', section))
        pages = [path.name for path in (ROOT / 'references').iterdir() if path.suffix in ('.md', '.json')]
        self.assertEqual(listed, collections.Counter(pages))


if __name__ == '__main__':
    unittest.main()
