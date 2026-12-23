"""A plan names the file of a prompt only in its own directory.

The text of a prompt goes to the model endpoint and into the evidence of the run, and a plan may come from
somebody else. Every command that reads a plan applies one rule; these tests ask the function for every rule
and the real command line for every command.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts')]
import fake_docker  # noqa: E402
import input_rules  # noqa: E402
import pi_lab as lab  # noqa: E402

CANARY = 'canary-of-a-private-file'
LIMIT = 128 * 1024


class PlanDirectory(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.base = self.root / 'plans'
        (self.base / 'parts').mkdir(parents=True)
        self.private = self.root / 'private.txt'
        self.private.write_text(CANARY)

    def plan(self, prompt_file):
        return {'schema': 1, 'agents': [{'name': 'dev', 'prompt_file': prompt_file, 'require_tools': []}],
                'checks': [{'name': 'oracle', 'argv': ['true']}]}

    def prompt(self, prompt_file, base=None):
        return lab.validate_plan(self.plan(prompt_file), base or self.base)['agents'][0]['prompt']

    def assertRefused(self, prompt_file, rule, base=None):
        with self.assertRaises(lab.LabError) as caught:
            self.prompt(prompt_file, base)
        self.assertEqual(caught.exception.reason, 'invalid-plan')
        self.assertIn(rule, str(caught.exception))
        self.assertIn('agent dev', str(caught.exception))
        self.assertNotIn(CANARY, str(caught.exception))


class RuleTests(PlanDirectory):
    def test_a_file_under_the_directory_of_the_plan_is_read(self):
        (self.base / 'prompt.md').write_bytes('Lies die Spezifikation \u00fc\r\nline\rlast\n'.encode())
        (self.base / 'parts' / 'deep.md').write_text('deep')
        (self.base / 'alias.md').symlink_to('parts/deep.md')
        (self.base / 'folder').symlink_to('parts')
        os.link(self.base / 'parts' / 'deep.md', self.base / 'second-name.md')
        self.assertEqual(self.prompt('prompt.md'), 'Lies die Spezifikation \u00fc\nline\nlast\n')
        for name in ('parts/deep.md', './parts/deep.md', 'parts/../parts/deep.md', '../plans/parts/deep.md', 'alias.md',
                     'folder/deep.md', 'second-name.md'):
            with self.subTest(name=name):
                self.assertEqual(self.prompt(name), 'deep')
        (self.root / 'link-to-plans').symlink_to('plans')
        self.assertEqual(self.prompt('folder/deep.md', self.root / 'link-to-plans'), 'deep')

    @unittest.skipIf(os.getuid() == 0, 'root reads every directory')
    def test_a_directory_that_can_be_entered_but_not_listed_is_no_obstacle(self):
        (self.base / 'parts' / 'deep.md').write_text('deep')
        self.addCleanup((self.base / 'parts').chmod, 0o700)
        (self.base / 'parts').chmod(0o100)
        self.assertEqual(self.prompt('parts/deep.md'), 'deep')

    def test_the_largest_prompt_is_read_and_one_byte_more_is_refused(self):
        (self.base / 'full.md').write_bytes(b'x' * LIMIT)
        self.assertEqual(len(self.prompt('full.md')), LIMIT)
        (self.base / 'over.md').write_bytes(b'x' * (LIMIT + 1))
        self.assertRefused('over.md', 'larger than 128 KiB')

    def test_an_absolute_path_is_refused_even_inside_the_directory(self):
        (self.base / 'prompt.md').write_text('inside')
        for path in ('/etc/hosts', str(self.private), str(self.base / 'prompt.md'), '/dev/stdin'):
            with self.subTest(path=path):
                self.assertRefused(path, 'absolute path')

    def test_a_path_that_leaves_the_directory_is_refused(self):
        (self.base / 'link.md').symlink_to(self.private)
        (self.base / 'up').symlink_to('..')
        (self.root / 'plans-of-a-neighbour').mkdir()
        (self.root / 'plans-of-a-neighbour' / 'p.md').write_text(CANARY)
        for path in ('../private.txt', 'parts/../../private.txt', 'link.md', 'up/private.txt', '../plans-of-a-neighbour/p.md',
                     '../absent.txt'):
            with self.subTest(path=path):
                self.assertRefused(path, 'outside the directory of the plan')

    def test_only_a_regular_file_is_read_and_a_fifo_does_not_block(self):
        os.mkfifo(self.base / 'fifo.md')
        (self.base / 'alias-of-fifo.md').symlink_to('fifo.md')
        for path in ('fifo.md', 'alias-of-fifo.md', 'parts', '.'):
            with self.subTest(path=path):
                self.assertRefused(path, 'not a regular file')

    def test_a_file_that_is_not_utf_8_or_cannot_be_read_is_refused_without_its_text(self):
        (self.base / 'latin.md').write_bytes(CANARY.encode() + b'\xff')
        (self.base / 'loop.md').symlink_to('loop.md')
        self.assertRefused('latin.md', 'UTF-8 text: UnicodeDecodeError')
        self.assertRefused('absent.md', 'UTF-8 text: FileNotFoundError')
        self.assertRefused('a\0b', 'UTF-8 text: ValueError')
        self.assertRefused('loop.md', 'prompt file of agent dev')
        with self.assertRaisesRegex(lab.LabError, 'string path'):
            self.prompt(7)

    def test_a_link_that_replaces_the_file_after_the_check_is_not_followed(self):
        """The file, then a directory above it, becomes a link between the check and the open."""
        target = self.base / 'parts' / 'deep.md'
        real = input_rules._open_below

        def swapped(change):
            def opening(root, path):
                change()
                return real(root, path)
            return mock.patch.object(input_rules, '_open_below', opening)

        def replace_file():
            target.unlink()
            target.symlink_to(self.private)

        def replace_directory():
            target.unlink(missing_ok=True)
            (self.base / 'parts').rmdir()
            (self.root / 'elsewhere').mkdir()
            (self.root / 'elsewhere' / 'deep.md').write_text(CANARY)
            (self.base / 'parts').symlink_to(self.root / 'elsewhere')

        for change in (replace_file, replace_directory):
            target.unlink(missing_ok=True)
            target.write_text('deep')
            with self.subTest(change=change.__name__), swapped(change):
                self.assertRefused('parts/deep.md', 'was replaced while it was read')

    def test_another_file_or_a_fifo_that_takes_its_place_is_refused(self):
        target = self.base / 'parts' / 'deep.md'
        real = input_rules._open_below

        def another():
            (self.base / 'new.md').write_text(CANARY)
            os.replace(self.base / 'new.md', target)

        def fifo():
            target.unlink()
            os.mkfifo(target)

        for change in (another, fifo):
            target.write_text('deep')
            with self.subTest(change=change.__name__), \
                    mock.patch.object(input_rules, '_open_below', lambda root, path: (change(), real(root, path))[1]):
                self.assertRefused('parts/deep.md', 'replaced while it was read')


class CommandLineTests(PlanDirectory):
    """Every command that reads a plan, as a real process with a fake docker."""

    def setUp(self):
        super().setUp()
        self.home = self.root / 'home'
        self.project = self.root / 'project'
        self.home.mkdir()
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        _, self.state, self.environment = fake_docker.install(self.root)
        self.environment['FIXTURE_API_KEY'] = 'fixture-key-0123456789abcdef'
        self.endpoint = self.root / 'endpoint.json'
        self.endpoint.write_text(json.dumps({'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
                                             'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'}))
        self.file = self.base / 'plan.json'

    def command(self, *argv):
        return fake_docker.run_command_line(argv, home=self.home, environment=self.environment, timeout=60)

    def run_options(self):
        return ('run', '--project', self.project, '--plan', self.file, '--endpoint', self.endpoint,
                '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease')

    def test_every_command_refuses_the_private_file_and_starts_nothing(self):
        self.file.write_text(json.dumps(self.plan('../private.txt')))
        for argv in (('validate-plan', '--plan', self.file), self.run_options(), (*self.run_options(), '--dry-run')):
            with self.subTest(argv=argv[0], dry='--dry-run' in argv):
                done = self.command(*argv)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn('BLOCKED [invalid-plan]', done.stderr)
                self.assertIn('outside the directory of the plan', done.stderr)
                self.assertNotIn(CANARY, done.stdout + done.stderr)
                self.assertFalse((self.root / 'results').exists())
                self.assertEqual(fake_docker.read_lines(self.state / 'launches.jsonl'), [])

    def test_every_command_reads_a_file_beside_the_plan(self):
        (self.base / 'prompt.md').write_text('Read the specification')
        plan = self.plan('prompt.md')
        plan['agents'][0]['require_tools'] = ['read']
        self.file.write_text(json.dumps(plan))
        self.assertEqual(self.command('validate-plan', '--plan', self.file).returncode, 0)
        preview = self.command(*self.run_options(), '--dry-run')
        self.assertEqual(json.loads(preview.stdout)['plan']['agents'][0]['prompt'], 'Read the specification')
        done = self.command(*self.run_options())
        self.assertNotIn('BLOCKED', done.stderr)
        self.assertEqual([item['operation'][0] for item in fake_docker.read_lines(self.state / 'launches.jsonl')][-2:], ['agent', 'check'])
        run = Path(json.loads(done.stdout)['run_dir'])
        self.assertEqual(json.loads((run / 'plan.json').read_text())['agents'][0]['prompt'], 'Read the specification')


if __name__ == '__main__':
    unittest.main()
