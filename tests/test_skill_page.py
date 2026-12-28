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
# An option that the text names on its own does not say which command it belongs to: this list does, per section.
LONE_OPTIONS = {
    'Rules for the parent': {'--allow-failed': ['apply'], '--endpoint': ['run'], '--in-place': ['run'],
                             '--platform': ['run'], '--yes': ['quickstart']},
    'Setup once (environment gate)': {'--base-url': ['quickstart'], '--host-gateway': ['env save'],
                                      '--image-input': ['env save'], '--context-window': ['env save'],
                                      '--max-tokens': ['env save'],
                                      '--no-auth': ['quickstart', 'env save'],
                                      '--pi-version': ['quickstart', 'ensure-image'],
                                      '--reasoning-level': ['env save'], '--yes': ['quickstart']},
    'Delegate one task': {'--apply': ['delegate'], '--check': ['delegate'], '--format': ['delegate'],
                          '--protect': ['delegate'], '--run': ['status']},
    'Run a plan': {'--allow-check-network': ['run'], '--allow-setup-network': ['run'], '--in-place': ['run']},
    'Experiments': {'--retry-trial': ['experiment-resume']},
    'Read and report': {'--agent-text': ['report'], '--check': ['apply'], '--yes': ['runs prune']},
}
# Named twice in their section, all others once: an option that changes into another listed one is noticed too.
TWICE = {('Setup once (environment gate)', '--max-tokens'), ('Setup once (environment gate)', '--yes')}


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
                tokens = shlex.split(line.removesuffix(' &&'))  # `&&` chains a line to the next one
                start = next(i for i, token in enumerate(tokens) if token.endswith('/pi_lab.py')) + 1
                command = command_of(tokens[start:], commands)
                self.assertTrue(command, 'unknown command')
                self.assertEqual([t for t in tokens[start:] if t.startswith('--') and t not in commands[command]], [])
                with contextlib.redirect_stderr(io.StringIO()):
                    lab.parser().parse_args(tokens[start:])

    def test_every_command_and_option_in_the_text_exists(self):
        commands = command_options()
        lone = collections.Counter()
        for section in re.split(r'^## ', BLOCK.sub('', PAGE), flags=re.MULTILINE):
            title = section.partition('\n')[0]
            for span in re.findall(r'`([^`\n]+)`', section):
                words = span.split()
                runner = next((end for end, word in enumerate(words, 1) if word.strip('"').endswith('pi_lab.py')), 0)
                words = words[runner:]
                if not words:
                    continue
                command = command_of(words, commands)
                options = [word for word in words if word.startswith('--')]
                if command:
                    with self.subTest(span=span):
                        self.assertEqual([option for option in options if option not in commands[command]], [])
                elif words[0].startswith('--'):
                    lone.update((title, option) for option in options)
                else:
                    self.assertFalse(runner, f'unknown command: {span}')
        # Exactly the listed ones: an option that changes into another one, known elsewhere, is noticed.
        self.assertEqual(lone, collections.Counter({(title, option): 2 if (title, option) in TWICE else 1
                                                    for title, options in LONE_OPTIONS.items() for option in options}))
        for title, options in LONE_OPTIONS.items():
            for option, about in options.items():
                for name in about:
                    with self.subTest(section=title, option=option, command=name):
                        self.assertIn(option, commands[tuple(name.split())])

    def test_every_code_fence_opens_a_bash_block(self):
        # The tests of the blocks read bash fences only: a command in any other fence would go unchecked.
        fences = [line for line in PAGE.splitlines() if line.lstrip().startswith(('```', '~~~'))]
        self.assertEqual(fences, ['```bash', '```'] * (len(fences) // 2))
        self.assertNotRegex(BLOCK.sub('', PAGE), r'(?m)^ {4,}.*pi_lab\.py', 'an indented block is not read either')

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
