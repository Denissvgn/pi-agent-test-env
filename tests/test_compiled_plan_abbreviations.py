"""A compiled plan refuses the options it fixes in every spelling that argparse takes.

argparse accepts an unambiguous prefix of a long option (`--ui 0` is `--uid 0`). The list of prefixes is not
written down here: for each option that the check refuses, every prefix is given to the real parser of `run`, and
each one that the parser reads as that option must be refused like the full name. HOME, XDG_* and PI_LAB_* and
the working directory are temporary; the command-line test runs pi_lab.py with a fake docker first on PATH.
"""
import argparse
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / 'skill' / 'scripts')]
import application_dispatch  # noqa: E402
import cli_defaults  # noqa: E402
import fake_docker  # noqa: E402
import pi_lab  # noqa: E402

BASE = ['run', '--compiled-plan', 'plan.json', '--project', '.']


def run_options():
    root = pi_lab.parser()
    commands = next(action for action in root._actions if isinstance(action, argparse._SubParsersAction))
    return {name: action for action in commands.choices['run']._actions for name in action.option_strings}


def value_for(action):
    if action.nargs == 0:
        return []
    if action.choices:
        return [str(list(action.choices)[0])]
    return ['1' if action.type in (int, float) else 'x']


def typed_as(tokens):
    """The destinations that argparse filled from `tokens`, or None when it refuses them."""
    quiet = pi_lab.parser()
    cli_defaults._without_defaults(quiet)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            return set(vars(quiet.parse_args(tokens)))
    except SystemExit:
        return None


class Isolated(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name in ('home', 'work', 'xdg'):
            (self.root / name).mkdir()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in [name for name in os.environ if name.startswith(('PI_LAB_', 'XDG_'))]:
            del os.environ[name]
        os.environ.update(HOME=str(self.root / 'home'), XDG_CONFIG_HOME=str(self.root / 'xdg'),
                          PI_LAB_STATE_DIR=str(self.root / 'state'))
        before = os.getcwd()
        os.chdir(self.root / 'work')
        self.addCleanup(os.chdir, before)


class AbbreviationTests(Isolated):
    def abbreviations(self):
        """(full name, typed tokens) for every prefix of every refused option that argparse reads as that option."""
        options = run_options()
        found = []
        for name in sorted(application_dispatch.FORBIDDEN):
            action = options[name]
            for length in range(3, len(name) + 1):
                prefix = name[:length]
                for tokens in ([prefix, *value_for(action)], [f'{prefix}={value_for(action)[0]}'] if action.nargs != 0 else None):
                    if tokens and action.dest in (typed_as(BASE + tokens) or ()):
                        found.append((name, tokens))
        return found

    def test_the_list_is_taken_from_the_parser(self):
        found = self.abbreviations()
        self.assertEqual({name for name, _ in found}, set(application_dispatch.FORBIDDEN))
        self.assertIn(('--uid', ['--ui', '1']), found)
        self.assertIn(('--host-gateway', ['--host-gat']), found)
        self.assertGreater(len(found), 3 * len(application_dispatch.FORBIDDEN))

    def test_every_spelling_that_argparse_takes_is_refused_and_named_in_full(self):
        for name, tokens in self.abbreviations():
            with self.subTest(option=name, typed=tokens):
                args = pi_lab.command_args(BASE + tokens)
                with self.assertRaises(pi_lab.LabError) as caught:
                    application_dispatch.check_options(args, pi_lab)
                self.assertEqual(caught.exception.reason, 'invalid-arguments')
                self.assertIn('omit ' + name, str(caught.exception))

    def test_options_that_a_compiled_plan_takes_still_pass_in_any_spelling(self):
        for tokens in (['--results-dir', 'r'], ['--results', 'r'], ['--sess', 'conversation'], ['--lock-f', 'lease'],
                       ['--max-turns', '3'], ['--max-tu', '3'], ['--keep-score-copies']):
            with self.subTest(typed=tokens):
                application_dispatch.check_options(pi_lab.command_args(BASE + tokens), pi_lab)


class CommandLineTests(unittest.TestCase):
    def test_an_abbreviated_option_is_refused_before_anything_is_read(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / 'home').mkdir()
            (root / 'project').mkdir()
            _, state, environment = fake_docker.install(root)
            done = fake_docker.run_command_line(
                ['run', '--compiled-plan', root / 'missing-plan.json', '--project', root / 'project', '--ui', '0',
                 '--results-dir', root / 'results', '--lock-file', root / 'lease'],
                home=root / 'home', environment=environment, cwd=root, timeout=60)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn('BLOCKED [invalid-arguments]', done.stderr)
            self.assertIn('omit --uid', done.stderr)
            self.assertEqual(fake_docker.read_lines(state / 'launches.jsonl'), [])
            self.assertFalse((root / 'results').exists())


if __name__ == '__main__':
    unittest.main()
