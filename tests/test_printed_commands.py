"""A command that is printed to be pasted: a shell gets the same words from it, and the terminal gets plain text."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import cli_defaults  # noqa: E402
import image_contract  # noqa: E402
import lab_env  # noqa: E402
import pi_lab as lab  # noqa: E402
import run_cleanup  # noqa: E402
import secret_store  # noqa: E402
import test_quickstart  # noqa: E402
import test_run_cleanup  # noqa: E402
import untrusted  # noqa: E402
from test_unreadable_outbox import controls_in  # noqa: E402

DENIED = PermissionError(13, 'Permission denied')
# shlex reads these back from the printed line as well as a shell does.
READABLE = {'no-break space': 'projet\xa0: un', 'ideographic space': '東京\u3000案件', 'non-joiner': 'می\u200cشود',
            'joiner': '\U0001f469\u200d\U0001f4bb app', 'quotes': 'it\'s "one" `x` $HOME'}
# The printed line has none of these characters as they are.
WRITTEN = {'tab': 'a\tb', 'escape': 'a\x1b[2J\x07', 'line breaks': "a\n'\r\nb\n", 'C1 and direction': '\x9b1A\u202e\u20667',
           'escape before digits': '\x017', 'separators': 'a\u2028b\x85c\x1cd'}
NAMES = {**READABLE, **WRITTEN}
# The runner refuses a run or results directory with a line break in its name.
IN_A_RUN = {label: name for label, name in NAMES.items() if '\n' not in name}
SHELLS = [path for path in map(shutil.which, ('bash', 'zsh')) if path]


def words(shell, command):
    """The words that this shell gives to the program that the command starts."""
    # Every program that a printed command names is a function here that prints its words.
    script = ('show() { printf "%s\\0" "$@"; }\npython3() { show "$@"; }\nchmod() { show "$@"; }\n' + command + '\n')
    options = ['--noprofile', '--norc'] if shell.endswith('bash') else ['-f']
    done = subprocess.run([shell, *options, '-c', script], capture_output=True, timeout=60)
    if done.returncode or done.stderr:
        raise AssertionError(done.stderr.decode(errors='replace'))
    return [os.fsdecode(word) for word in done.stdout.split(b'\0')[:-1]]


def failure(exc):
    """The text of a failure as the command line prints it."""
    with contextlib.redirect_stderr(io.StringIO()) as err:
        lab.emit_failure(exc)
    return err.getvalue()


def raised(call, *values):
    try:
        call(*values)
    except Exception as exc:  # noqa: BLE001 - the printed text is what is looked at
        return failure(exc)
    raise AssertionError('nothing was refused')


def store_open_to_others(path):
    os.mkdir(path)
    os.chmod(path, 0o755)
    fd = os.open(path, os.O_RDONLY)
    try:
        return raised(secret_store._check_store, fd, path)
    finally:
        os.close(fd)


def store_without_writing(path):
    os.mkdir(path, 0o500)
    with mock.patch.dict(os.environ, {'PI_LAB_SECRETS_DIR': str(path)}):
        return raised(secret_store.write_secret, 'PI_API_KEY', 'fixture-key-' + 'x' * 24)


def key_open_to_others(path):
    os.mkdir(path, 0o700)
    (path / 'PI_API_KEY').write_text('fixture-key-' + 'x' * 24)
    os.chmod(path / 'PI_API_KEY', 0o644)
    with mock.patch.dict(os.environ, {'PI_LAB_SECRETS_DIR': str(path)}):
        return raised(secret_store.read_secret, 'PI_API_KEY')


def unreadable_results(path):
    with mock.patch.object(lab.os, 'scandir', side_effect=DENIED):
        return raised(lab.find_run_dir, argparse.Namespace(run=None, results_dir=str(path)))


def saved_file(path):
    with mock.patch.object(lab_env.os, 'access', return_value=True):
        return failure(lab_env._cannot_reach(path, DENIED, 'read'))


def saved_folder(path):
    return failure(lab_env._cannot_reach(path / 'environment.json', DENIED, 'removed'))


def image_remedy(path):
    with mock.patch.object(image_contract, '_tool_failures', return_value=(['a tool'], [str(path)])):
        clause = next(clause for clause in image_contract.evaluate({'tools': []})['clauses'] if clause['id'] == 'tools-any-uid')
    return failure(lab.LabError('image', 'image-contract-violated', clause['remedy']))


def input_file(path):
    exc = PermissionError(13, 'Permission denied', str(path))
    return failure(lab.LabError('plan', 'invalid-plan', lab.input_file_remedy('invalid-plan', exc)))


def lease_of_the_run(path):
    """A run that names its lease, and a cleanup that was given another one."""
    run = Path(tempfile.mkdtemp(dir=path.parent))
    (run / 'identity.json').write_text(json.dumps({'run_id': str(uuid.uuid4())}))
    (run / 'stages/one').mkdir(parents=True)
    (run / 'stages/one/descriptor.json').write_text(json.dumps({'admission_lock_file': str(path)}))
    return raised(run_cleanup.cmd_cleanup, argparse.Namespace(run=str(run), results_dir=str(run.parent), lock_file=str(run / 'lease')))


# What is printed for a path: (the text, what is before the path in it).
PLACES = {
    'secret store that cannot be read': (lambda path: failure(secret_store._unreadable(path, DENIED, True)), 'chmod 700 '),
    'key that cannot be read': (lambda path: failure(secret_store._unreadable(path, DENIED)), 'chmod 600 '),
    'secret store that cannot be changed': (lambda path: failure(secret_store._cannot_change(path, DENIED)), 'chmod u+rwx '),
    'secret store open to others': (store_open_to_others, 'chmod 700 '),
    'secret store without writing': (store_without_writing, 'chmod u+w '),
    'key open to others': (key_open_to_others, 'chmod 600 '),
    'saved environment file': (saved_file, 'chmod u+rw '),
    'saved environment folder': (saved_folder, 'chmod u+rwx '),
    'results directory': (unreadable_results, 'chmod u+rwx '),
    'tool of an image': (image_remedy, 'chmod a+rx '),
    'plan file': (input_file, 'the plan file ('),
    'lease of the run': (lease_of_the_run, 'Repeat with --lock-file '),
}


class Failures(unittest.TestCase):
    """The commands in failures: each place with each name."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        clean = {name: value for name, value in os.environ.items() if not name.startswith(('PI_', 'XDG_'))}
        patched = mock.patch.dict(os.environ, {**clean, 'HOME': str(self.top)}, clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_command_names_the_path(self):
        commands = {}
        for number, (place, (printed, before)) in enumerate(PLACES.items()):
            for label, name in (IN_A_RUN if place == 'results directory' else NAMES).items():
                path = self.top / str(number) / name
                path.parent.mkdir(exist_ok=True)
                text = printed(path)
                with self.subTest(place=place, name=label):
                    self.assertEqual(controls_in(text), [])
                    found = re.search(re.escape(before) + r"""((?:'[^']*'|"[^"]*"|[^\s'")])+)""", text)
                    self.assertIsNotNone(found, text)
                    command = 'show ' + found[1].removesuffix('.').removesuffix(',')
                    named = path / 'PI_API_KEY' if place == 'key open to others' else path
                    commands[command + f' {number}'] = [str(named), str(number)]
                    if label in READABLE:
                        self.assertEqual(shlex.split(command)[1:], [str(named)])
        self.assertEqual(len(commands), len(PLACES) * len(NAMES) - 1)
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.assertEqual(words(shell, '\n'.join(commands)), [word for row in commands.values() for word in row])

    def test_a_defaults_file_gets_a_command_or_none(self):
        for label, name in NAMES.items():
            with self.subTest(name=label):
                command = cli_defaults.shell_command('chmod', 'o-w', path=self.top / name)
                if command is not None:
                    self.assertEqual(shlex.split(command), ['chmod', '--', 'o-w', str(self.top / name)])
                self.assertEqual(command is None, label != 'quotes')

    def test_every_character_that_is_written_out(self):
        for char in [*map(chr, [*range(1, 32), *range(127, 160)]), *'\u061c\u200e\u200f\u2028\u2029\u202a\u202e\u2066\u2069', '\udcff']:
            name = f"-{char}7{char}'{char}"
            quoted = untrusted.shell_quote(name)
            self.assertEqual(controls_in(quoted), [], repr(char))
            self.assertEqual(untrusted.printable_line(quoted), quoted)
            for shell in SHELLS[:1]:
                self.assertEqual(words(shell, f'show {quoted}'), [name])


class Commands(unittest.TestCase):
    """The commands that are lines of their own."""

    def same_words(self, line, command):
        """The printed line, against the command in the document of the same result."""
        self.assertEqual(controls_in(line), [])
        for shell in SHELLS:
            # An assignment before the program is no word of it.
            self.assertEqual(words(shell, line), [word for word in shlex.split(command)[1:] if word != 'python3'])

    def fixture(self, kind):
        case = kind()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_the_checks_that_init_plan_shows(self):
        with tempfile.TemporaryDirectory() as top:
            for number, (label, name) in enumerate(NAMES.items()):
                check = shlex.join(['show', name])
                with self.subTest(name=label), contextlib.redirect_stdout(io.StringIO()) as out, \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    code = lab.cli(['init-plan', '--project', top, '--task', 'text', '--check', check, '--output', f'{top}/{number}.json'])
                    self.assertEqual(code, 0, err.getvalue())
                    line = next(line for line in out.getvalue().split('\n') if line.startswith('  check '))
                    self.same_words(line.split(': ', 1)[1], check)

    def test_quickstart_and_its_confirm_command(self):
        class Case(test_quickstart.QuickstartCase):
            def runTest(self):
                """Only the set-up is used."""
        case = self.fixture(Case)
        for label, name in NAMES.items():
            with self.subTest(name=label):
                project = case.directory / name
                given = ('--base-url', test_quickstart.BASE, '--model', name, '--project', str(project), '--plan', str(project / 'p.json'))
                code, _, err = case.quickstart(*given)
                self.assertEqual(code, 11, err)
                line = err.split('Confirm command: ', 1)[1].removesuffix('\n')
                document = json.loads(case.quickstart(*given, '--format', 'json')[1])
                expected = document['confirm_command'].replace(' --format json', '')
                self.assertEqual([shlex.split(expected)[-6], shlex.split(expected)[-4], shlex.split(expected)[-2]],
                                 [name, str(project), str(project / 'p.json')])
                expected = re.sub('^PI_LAB_SESSION=[^ ]+ ', 'env ', expected)
                self.same_words(line, expected)
                if label in READABLE:
                    self.assertEqual(shlex.split(line)[1:], shlex.split(expected)[1:])

    def test_quickstart_and_the_commands_after_a_run(self):
        class Case(test_quickstart.QuickstartCase):
            def runTest(self):
                """Only the set-up is used."""
        case = self.fixture(Case)
        for label, name in NAMES.items():
            run = f'/runs/{name}/1'
            with self.subTest(name=label):
                case.host.results['run'] = (0, test_quickstart.run_result(run_dir=run))
                code, out, err = case.quickstart('--base-url', test_quickstart.BASE, '--yes')
                self.assertEqual(code, 0, err)
                self.assertEqual(controls_in(out), [])
                line = next(line for line in out.split('\n') if line.startswith('Next: ')).removeprefix('Next: ')
                self.same_words(line, shlex.join(['env', str(ROOT / 'scripts/pi_lab.py'), 'status', '--run', run]))
                case.host.results['run'] = (124, test_quickstart.run_result('FAIL', 124, run_dir=run))
                code, _, err = case.quickstart('--base-url', test_quickstart.BASE, '--yes')
                self.assertEqual((code, controls_in(err)), (124, []))
                line = re.search(r'`(python3 .* status --run .*)`\.\n', err)[1]
                self.same_words(line, shlex.join(['env', str(ROOT / 'scripts/pi_lab.py'), 'status', '--run', run]))

    def test_status_and_leftovers(self):
        class Case(test_run_cleanup.SupervisorHintTests):
            def runTest(self):
                """Only the set-up is used."""
        case = self.fixture(Case)
        for label, name in IN_A_RUN.items():
            with self.subTest(name=label):
                case.results, case.lease = case.top / name, case.top / (name + ' lease')
                case.results.mkdir()
                attempt = case.running()
                view, text = case.view(attempt)
                self.assertEqual(controls_in(text), [])
                expected = ['env', str(ROOT / 'scripts/pi_lab.py'), 'cleanup', '--run', str(attempt.root), '--lock-file', str(case.lease), '--yes']
                self.assertEqual(shlex.split(view['cleanup_command'])[1:], expected[1:])
                self.same_words(text.split('\nClean up: ', 1)[1].split('\n', 1)[0], shlex.join(expected))
                case.docker(containers=[test_run_cleanup.resource('a', attempt.record['run_id'])])
                text = case.call('leftovers', json_output=False)[1]
                self.assertEqual(controls_in(text), [])
                self.same_words(text.split('\nClean up run ', 1)[1].split('\n', 1)[0].split(': ', 1)[1], shlex.join(expected))
                case.lease.unlink()
                text = case.call('leftovers', json_output=False)[1]
                self.assertEqual(controls_in(text), [])
                for command in re.search(r'`(status --run .*)` shows it; `(cleanup --run .*)` without', text).groups():
                    self.same_words('show ' + command, shlex.join(['show', *command.split(' ')[:2], str(attempt.root)]))


if __name__ == '__main__':
    unittest.main()
