"""Every command with --format json ends in one document or one failure object, whatever the ending.

The commands come from the parser, so a command that is added needs a row here before the suite passes. Each
row says where the command documents a refusal, a usage error and an interrupt: `both` (one document on stdout
and the failure object on stderr), `stdout` (the document only) or `stderr` (the failure object only). Most
checks run in this process with an empty PATH (no Docker), a private HOME and private XDG_*, PI_LAB_* variables;
the real signals go to a child process that this module starts and ends. No container, no model endpoint.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SCRIPTS = ROOT / 'skill' / 'scripts'
for _path in (str(SCRIPTS), str(ROOT / 'skill' / 'runtime'), str(TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import command_modules
import delegate
import pi_lab as lab
import quickstart
import run_changes
import runs_command
import fake_docker
import test_dry_run_matches_launches as dry
import test_json_output as sibling

FAILURE_FIELDS = {'status', 'reason', 'phase', 'message', 'remedy', 'exit_code'}
# A value that looks like a key. It is made here and belongs to nothing.
INVENTED = ('sk-' + 'invented-', 'a1b2c3d4e5f60718')
KEYS = [INVENTED[0] + INVENTED[1] + str(index) for index in range(5)]
# The commands whose document is printed on stdout when the command line is rejected.
DOCUMENT_ON_USAGE_ERROR = ('doctor', 'ensure-image', 'preflight', 'smoke', 'run', 'delegate')

# (where a refusal is documented, argument words of a command line that is refused, exit code, where an interrupt is
# documented). A refusal needs no Docker, no model and no file that this module does not make.
MISSING = '{root}/missing'
ROWS = {
    ('env', 'new-session'): (None, [], None, 'stderr'),
    ('env', 'status'): ('stdout', [], 2, 'stderr'),
    ('env', 'confirm'): ('stdout', [], 2, 'stderr'),
    ('env', 'discover'): ('stdout', ['--base-url', 'ftp://nowhere/v1'], 2, 'stderr'),
    ('env', 'save'): ('stdout', ['--base-url', 'http://127.0.0.1:1/v1', '--model', 'm', '--context-window', '1000',
                                 '--max-tokens', '100'], 2, 'stderr'),
    ('env', 'check'): ('stdout', [], 10, 'stderr'),
    ('env', 'clear'): (None, [], None, 'stderr'),
    ('env', 'path'): (None, [], None, 'stderr'),
    ('env', 'list'): ('stdout', ['--catalog-dir', '{root}/afile'], 2, 'stderr'),
    ('env', 'inspect'): ('stdout', ['--id', 'nosuch'], 2, 'stderr'),
    ('env', 'register'): ('stdout', ['--id', 'x', '--config', MISSING + '.json'], 2, 'stderr'),
    ('env', 'update'): ('stdout', ['--id', 'x', '--config', MISSING + '.json', '--expected-revision', '1'], 2, 'stderr'),
    ('env', 'revoke'): ('stdout', ['--id', 'x', '--expected-revision', '1'], 2, 'stderr'),
    ('env', 'delete'): ('stdout', ['--id', 'x', '--expected-revision', '1'], 2, 'stderr'),
    ('doctor',): ('stdout', ['--skip-network'], 2, 'both'),
    ('ensure-image',): ('both', [], 2, 'both'),
    ('preflight',): ('both', [], 2, 'both'),
    ('smoke',): ('both', [], 2, 'both'),
    ('run',): ('both', [], 2, 'both'),
    ('status',): ('stderr', ['--run', MISSING], 2, 'stderr'),
    ('steer',): ('stderr', ['--run', MISSING, '--message', 'Continue'], 2, 'stderr'),
    ('extend-budget',): ('stderr', ['--run', MISSING, '--turns', '+2'], 2, 'stderr'),
    ('defaults', 'show'): ('both', ['--config', MISSING + '.json'], 2, 'stderr'),
    ('delegate',): ('both', ['--project', '{root}/project', '--task', 'x', '--check', 'true'], 2, 'both'),
    ('quickstart',): ('both', [], 2, 'stderr'),
    ('diff',): ('both', ['--run', MISSING], 2, 'both'),
    ('apply',): ('both', ['--project', '{root}/project', '--run', MISSING], 2, 'both'),
    ('runs', 'list'): (None, [], None, 'both'),
    ('runs', 'show'): ('both', ['nosuch'], 2, 'both'),
    ('runs', 'prune'): ('both', [], 2, 'both'),
    ('validate-experiment',): ('stderr', ['--definition', MISSING + '.json'], 2, 'stderr'),
}
# Commands whose success needs no Docker and no model: their command line, and what stdout then holds.
SUCCESS = {
    ('env', 'new-session'): ([], 'bare'),
    ('env', 'path'): ([], 'bare'),
    ('env', 'list'): ([], 'document'),
    ('env', 'clear'): ([], 'document'),
    ('defaults', 'show'): ([], 'document'),
    ('runs', 'list'): ([], 'document'),
    ('runs', 'prune'): (['--keep', '1'], 'document'),
    ('status',): (['--run', '{root}/results/run-fixture'], 'document'),
}
# The success of the others needs Docker or a project run: the test of this suite that proves it (file, test).
SUCCESS_EVIDENCE = {
    ('doctor',): ('test_json_output', 'test_doctor_document_carries_schema_type_and_v411_fields'),
    ('ensure-image',): ('test_json_output', 'test_ensure_image_reuse_prints_receipt_document_on_stdout'),
    ('preflight',): ('test_json_output', 'test_success_path_has_the_v411_fields_and_schema'),
    ('smoke',): ('test_json_output', 'test_smoke_prints_one_run_result_with_v411_fields'),
    ('run',): ('test_run_validation', 'test_a_dry_run_through_the_command_line_needs_no_docker'),
    ('delegate',): ('test_delegate', 'test_a_passing_run_prints_the_document_and_leaves_report_and_patch'),
    ('quickstart',): ('test_quickstart', 'test_one_document_with_the_seven_steps_and_their_results'),
    ('validate-experiment',): ('test_interrupt_and_preflight_causes',
                               'test_validate_experiment_still_accepts_a_named_endpoint_and_a_saved_environment'),
    ('diff',): ('test_run_changes', 'test_json_document_and_failed_run'),
    ('apply',): ('test_run_changes', 'test_the_command_line_finds_the_latest_run'),
    ('runs', 'show'): ('test_runs_command', 'test_show_prints_the_status_view_of_a_run_by_id_latest_or_directory'),
    ('steer',): ('test_command_outputs', 'test_an_active_run_queues_both_controls'),
    ('extend-budget',): ('test_command_outputs', 'test_an_active_run_queues_both_controls'),
}
# The commands of the saved environment and of the catalog, which succeed on files of this module's temporary home.
ENVIRONMENT_COMMANDS = {('env', 'save'), ('env', 'status'), ('env', 'confirm'), ('env', 'check'), ('env', 'discover'),
                        ('env', 'inspect'), ('env', 'register'), ('env', 'update'), ('env', 'revoke'), ('env', 'delete')}
PROFILE = ROOT / 'skill' / 'assets' / 'inference-profile.example.json'


def json_commands():
    """The words of every command whose parser has --format, read from the parser."""
    found = []

    def walk(parser, words):
        children = lab.subcommands(parser)
        for name, child in children.items():
            walk(child, words + (name,))
        if not children and any('--format' in action.option_strings for action in parser._actions):
            found.append(words)
    walk(lab.parser(), ())
    return found


class Isolated(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name in ('home', 'empty', 'project'):
            (self.root / name).mkdir()
        (self.root / 'afile').write_text('x')
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('PI_APP_', 'PI_LAB_', 'XDG_')) and key not in ('PI_API_KEY', 'DOCKER_HOST', 'PATH')}
        env.update(HOME=str(self.root / 'home'), PATH=str(self.root / 'empty'),
                   XDG_CONFIG_HOME=str(self.root / 'xdg-config'), XDG_STATE_HOME=str(self.root / 'xdg-state'),
                   XDG_DATA_HOME=str(self.root / 'xdg-data'), PI_LAB_SECRETS_DIR=str(self.root / 'secrets'),
                   PI_LAB_RESULTS_DIR=str(self.root / 'results'), PI_LAB_LOCK_FILE=str(self.root / 'lease'))
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def fill(self, words):
        return [word.format(root=self.root) for word in words]

    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(lab.OUTPUT), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(lab.secret_store, 'has_terminal', return_value=False):
            try:
                code = lab.cli(argv)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def one(self, text, what):
        """The one JSON object that a stream holds: two documents in a row, or text around one, do not parse."""
        try:
            value = json.loads(text)
        except ValueError:
            self.fail(f'{what} is not exactly one JSON document: {text[:300]!r}')
        self.assertIsInstance(value, dict, what)
        return value

    def failure_object(self, text, code):
        failure = self.one(text, 'stderr')
        self.assertEqual(set(failure), FAILURE_FIELDS)
        self.assertEqual(failure['exit_code'], code)
        return failure


class TableCoversTheParserTests(unittest.TestCase):
    def test_every_command_with_a_format_option_has_a_row_and_success_evidence(self):
        commands = set(json_commands())
        self.assertEqual(commands, set(ROWS), 'a command was added or removed: give it a row')
        self.assertEqual(commands, set(SUCCESS) | set(SUCCESS_EVIDENCE) | ENVIRONMENT_COMMANDS)
        self.assertFalse(set(SUCCESS) & set(SUCCESS_EVIDENCE))

    def test_the_success_evidence_names_tests_that_exist(self):
        for words, (module, name) in sorted(SUCCESS_EVIDENCE.items()):
            with self.subTest(command=' '.join(words)):
                text = (TESTS / f'{module}.py').read_text(encoding='utf-8')
                self.assertIn(f'    def {name}(self', text)


class UsageErrorTests(Isolated):
    FORMS = (['--format', 'json'], ['--format=json'], ['--form', 'json'], ['--fo=json'], ['--f', 'json'])

    def test_a_usage_error_is_one_failure_object_also_when_format_is_abbreviated(self):
        for words in json_commands():
            for form in self.FORMS:
                argv = [*words, *form, '--no-such-option']
                with self.subTest(argv=' '.join(argv)):
                    code, out, err = self.invoke(argv)
                    self.assertEqual(code, 2)
                    failure = self.failure_object(err, 2)
                    self.assertEqual((failure['reason'], failure['phase']), ('invalid-arguments', None))
                    self.assertNotIn('usage:', err)
                    if words[0] in DOCUMENT_ON_USAGE_ERROR:
                        self.assertEqual(self.one(out, 'stdout').get('exit_code'), 2)
                    else:
                        self.assertEqual(out, '')

    def test_the_remedy_of_a_usage_error_names_the_command_that_was_typed(self):
        for words in json_commands():
            with self.subTest(command=' '.join(words)):
                _, _, err = self.invoke([*words, '--form', 'json', '--no-such-option'])
                remedy = json.loads(err)['remedy']
                self.assertIn(f'pi_lab.py" {" ".join(words)} --help', remedy)
                self.assertNotIn('--project', remedy)
                self.assertNotIn('--plan', remedy)

    def test_an_option_that_is_not_the_format_is_not_taken_for_it(self):
        # `--for` fits only --format here, but a value that is not json leaves the text format in place.
        code, out, err = self.invoke(['status', '--form', 'text', '--no-such-option'])
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(err.startswith('usage: '), err)

    def test_an_ambiguous_abbreviation_is_a_usage_error_under_json(self):
        code, out, err = self.invoke(['doctor', '--pro', 'x', '--format', 'json'])
        self.assertEqual((code, self.failure_object(err, 2)['reason']), (2, 'invalid-arguments'))

    def test_the_text_format_keeps_the_usage_text(self):
        for argv in (['status', '--no-such-option'], ['doctor', '--no-such-option']):
            with self.subTest(argv=argv):
                code, out, err = self.invoke(argv)
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(err.startswith('usage: '), err)
                self.assertIn('error: unrecognized arguments: --no-such-option', err)


class UnknownArgumentTests(Isolated):
    """A key that was pasted into an unknown argument is not echoed by the usage error."""

    def lines(self, words):
        key, other, third, fourth, fifth = KEYS
        return [
            [*words, '--no-such-option', f'--api-key={key}', other],
            [*words, '--api-key', key, third],
            [*words, other],
            [*words, f'--{third}', fourth],
            [*words, f'--format={fifth}'],
            [*words, '--format', fifth],
            [*words, f'--no-such-flag={key}'],
        ]

    def test_no_unknown_argument_is_printed_in_either_format_for_any_command(self):
        for words in json_commands():
            for extra in ([], ['--format', 'json'], ['--form=json']):
                for argv in self.lines(words):
                    with self.subTest(argv=' '.join(argv).replace(KEYS[0], 'KEY0')):
                        code, out, err = self.invoke([*argv[:len(words)], *extra, *argv[len(words):]])
                        self.assertEqual(code, 2)
                        for key in KEYS:
                            self.assertNotIn(key, out + err)
                        self.assertNotIn(INVENTED[1], out + err)

    def test_the_values_of_known_options_that_argparse_rejects_are_not_printed(self):
        key = KEYS[0]
        for argv in (['doctor', '--lock-wait-seconds', key], ['doctor', f'--skip-network={key}'],
                     ['doctor', f'--pro={key}'], [key], ['status', '--interval', key, '--watch']):
            for extra in ([], ['--format', 'json']):
                with self.subTest(argv=[word.replace(key, 'KEY') for word in argv], extra=extra):
                    code, out, err = self.invoke([*argv, *extra])
                    self.assertEqual(code, 2)
                    self.assertNotIn(key, out + err)

    def test_what_stays_is_the_name_of_the_unknown_option_and_the_count_of_the_rest(self):
        _, _, err = self.invoke(['status', '--format', 'json', '--no-such-option', f'--api-key={KEYS[0]}', KEYS[1]])
        message = json.loads(err)['message']
        self.assertEqual(message, 'unrecognized arguments: --no-such-option --api-key (1 not shown)')


class OutcomeTableTests(Isolated):
    def test_a_refusal_is_documented_where_the_table_says(self):
        for words, (channel, argv, code, _) in sorted(ROWS.items()):
            if channel is None:
                continue
            with self.subTest(command=' '.join(words)):
                got, out, err = self.invoke([*words, '--format', 'json', *self.fill(argv)])
                self.assertEqual(got, code)
                if channel in ('stdout', 'both'):
                    self.assertEqual(self.one(out, 'stdout').get('exit_code', got), got)
                else:
                    self.assertEqual(out, '')
                if channel in ('stderr', 'both'):
                    self.failure_object(err, got)
                else:
                    self.assertEqual(err, '')

    def test_a_refusal_with_an_abbreviated_format_is_the_same_as_with_the_whole_word(self):
        for words, (channel, argv, code, _) in sorted(ROWS.items()):
            if channel is None:
                continue
            with self.subTest(command=' '.join(words)):
                whole = self.invoke([*words, '--format', 'json', *self.fill(argv)])
                short = self.invoke([*words, '--fo=json', *self.fill(argv)])
                self.assertEqual(whole[0], short[0])
                self.assertEqual((whole[1] == '', whole[2] == ''), (short[1] == '', short[2] == ''))

    def test_a_command_that_can_succeed_offline_prints_one_document_or_one_bare_value(self):
        sibling.sealed_run(self.root)
        for words, (argv, kind) in sorted(SUCCESS.items()):
            with self.subTest(command=' '.join(words)):
                code, out, err = self.invoke([*words, '--format', 'json', *self.fill(argv)])
                self.assertEqual((code, err), (0, ''))
                if kind == 'document':
                    self.one(out, 'stdout')
                else:
                    self.assertEqual(len(out.splitlines()), 1)
                    self.assertRaises(ValueError, json.loads, out)

    def test_the_commands_of_the_environment_and_the_catalog_print_one_document_when_they_succeed(self):
        catalog = ['--catalog-dir', str(self.root / 'catalog')]
        save = ['--no-verify', '--base-url', 'http://host.docker.internal:1/v1', '--model', 'm', '--context-window', '1000',
                '--max-tokens', '100', '--session', 's1']
        steps = [(('env', 'save'), save), (('env', 'status'), ['--session', 's1', '--no-check']),
                 (('env', 'confirm'), ['--session', 's2']), (('env', 'check'), []), (('env', 'discover'), ['--base-url', 'http://127.0.0.1:1/v1']),
                 (('env', 'register'), ['--id', 'one', '--config', str(PROFILE), *catalog]),
                 (('env', 'inspect'), ['--id', 'one', *catalog]),
                 (('env', 'update'), ['--id', 'one', '--expected-revision', '1', '--config', str(PROFILE), *catalog]),
                 (('env', 'revoke'), ['--id', 'one', '--expected-revision', '2', *catalog]),
                 (('env', 'register'), ['--id', 'two', '--config', str(PROFILE), *catalog]),
                 (('env', 'delete'), ['--id', 'two', '--expected-revision', '1', *catalog])]
        self.assertEqual({words for words, _ in steps}, ENVIRONMENT_COMMANDS)
        with mock.patch.dict(os.environ, {'PI_API_KEY': 'invented-test-value'}), \
                mock.patch.object(lab.lab_env, 'health_check', return_value={'models': 1}), \
                mock.patch.object(lab.lab_env, 'discover', return_value={'models': []}):
            repeatable = {('env', 'status'), ('env', 'confirm'), ('env', 'check'), ('env', 'discover')}
            runs = [(step, ['--format', 'json']) for step in steps]
            runs += [(step, ['--fo=json']) for step in steps if step[0] in repeatable]
            for (words, argv), form in runs:
                with self.subTest(command=' '.join(words), form=form):
                    code, out, err = self.invoke([*words, *form, *argv])
                    self.assertEqual((code, err), (0, ''), out)
                    self.one(out, 'stdout')

    def test_an_interrupt_is_documented_where_the_table_says(self):
        for words, (_, argv, _, channel) in sorted(ROWS.items()):
            with self.subTest(command=' '.join(words)), contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(lab, 'execute', side_effect=KeyboardInterrupt))
                code, out, err = self.invoke([*words, '--format', 'json', *self.fill(argv)])
                self.assertEqual(code, 130)
                failure = self.failure_object(err, 130)
                self.assertEqual((failure['status'], failure['reason']), ('INTERRUPTED', 'interrupted'))
                self.assertTrue(failure['remedy'])
                if words[0] in DOCUMENT_ON_USAGE_ERROR:
                    document = self.one(out, 'stdout')
                    self.assertEqual(document.get('exit_code'), 130)
                    self.assertIn('INTERRUPTED', (document.get('status'), document.get('outcome')))
                else:
                    self.assertEqual(out, '')

    def test_a_command_that_makes_its_own_document_makes_it_once_when_it_is_interrupted(self):
        seams = {('delegate',): (delegate, 'delegate'), ('diff',): (run_changes, 'show'),
                 ('apply',): (run_changes, 'apply_run'), ('runs', 'list'): (runs_command, 'list_runs'),
                 ('runs', 'show'): (runs_command, 'show_run'), ('runs', 'prune'): (runs_command, 'prune_runs')}
        for words, (module, name) in sorted(seams.items()):
            _, argv, _, channel = ROWS[words]
            with self.subTest(command=' '.join(words)), mock.patch.object(module, name, side_effect=KeyboardInterrupt):
                code, out, err = self.invoke([*words, '--fo=json', *self.fill(argv)])
                self.assertEqual(code, 130)
                self.failure_object(err, 130)
                document = self.one(out, 'stdout')
                self.assertEqual(document['exit_code'], 130)
                self.assertIn('INTERRUPTED', (document.get('status'), document.get('outcome')))
                if 'reason' in document:
                    self.assertEqual(document['reason'], 'interrupted')

    def test_quickstart_and_the_defaults_report_leave_the_failure_object_only_when_interrupted(self):
        with mock.patch.object(quickstart.Quickstart, '__call__', side_effect=KeyboardInterrupt):
            code, out, err = self.invoke(['quickstart', '--format', 'json'])
        self.assertEqual((code, out), (130, ''))
        self.failure_object(err, 130)


def marked(path):
    """The child's marker is there with its content, not only created."""
    return path.exists() and path.read_text() == 'ready'


class ChildSignalTests(unittest.TestCase):
    """Real signals, sent to a child process that this test started: its own process id and no other."""

    DRIVER = '''
import os, signal, sys, time
signal.alarm(60)  # no handler: the default action ends a hung child
sys.path.insert(0, {scripts!r})
import pi_lab, resources
def wait(*arguments, **options):
    with open(os.environ['READY_FILE'], 'w') as marker:  # closed before the signal: one that arrives while Python
        marker.write('ready')                             # closes a forgotten file is dropped
    time.sleep(50)
    raise SystemExit('the signal never came')
setattr(pi_lab, {seam!r}, wait)
resources.install_interrupt_handlers()
sys.exit(pi_lab.cli(sys.argv[1:]))
'''
    COMMANDS = (('doctor', 'cmd_doctor', 'doctor_report'), ('preflight', 'preflight_only', 'preflight_report'),
                ('ensure-image', 'ensure_image', 'image_receipt'))

    def test_a_signal_during_doctor_preflight_and_ensure_image_leaves_one_document_and_one_object(self):
        for command, seam, kind in self.COMMANDS:
            for sent in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(command=command, signal=sent.name), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory).resolve()
                    (root / 'home').mkdir()
                    (root / 'empty').mkdir()
                    env = {key: value for key, value in os.environ.items()
                           if not key.startswith(('PI_APP_', 'PI_LAB_', 'XDG_')) and key not in ('PI_API_KEY', 'DOCKER_HOST', 'PATH')}
                    env.update(HOME=str(root / 'home'), PATH=str(root / 'empty'), XDG_CONFIG_HOME=str(root / 'c'),
                               XDG_STATE_HOME=str(root / 's'), XDG_DATA_HOME=str(root / 'd'), PYTHONDONTWRITEBYTECODE='1',
                               PI_LAB_SECRETS_DIR=str(root / 'secrets'), PI_LAB_RESULTS_DIR=str(root / 'results'),
                               PI_LAB_LOCK_FILE=str(root / 'lease'), READY_FILE=str(root / 'ready'),
                               PYTHONPATH=str(SCRIPTS))
                    program = self.DRIVER.format(scripts=str(SCRIPTS), seam=seam)
                    with (root / 'out').open('w') as out, (root / 'err').open('w') as err:
                        child = subprocess.Popen([sys.executable, '-c', program, command, '--format', 'json'], env=env,
                                                 stdin=subprocess.DEVNULL, stdout=out, stderr=err)
                        try:
                            deadline = time.monotonic() + 40
                            while not marked(root / 'ready') and child.poll() is None and time.monotonic() < deadline:
                                time.sleep(0.05)
                            self.assertTrue(marked(root / 'ready'), (root / 'err').read_text())
                            child.send_signal(sent)
                            code = child.wait(timeout=40)
                        finally:
                            if child.poll() is None:
                                child.kill()
                                child.wait()
                    self.assertEqual(code, 130, (root / 'err').read_text())
                    document = json.loads((root / 'out').read_text())
                    self.assertEqual((document['document_type'], document['status'], document['reason'], document['exit_code']),
                                     (kind, 'INTERRUPTED', 'interrupted', 130))
                    failure = json.loads((root / 'err').read_text())
                    self.assertEqual(set(failure), FAILURE_FIELDS)
                    self.assertEqual((failure['status'], failure['reason'], failure['exit_code']), ('INTERRUPTED', 'interrupted', 130))

    def test_the_text_format_prints_the_word_and_no_document(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {'HOME': directory}), \
                mock.patch.object(lab, 'execute', side_effect=KeyboardInterrupt), mock.patch.dict(lab.OUTPUT), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(lab.cli(['doctor']), 130)
        self.assertEqual((out.getvalue(), err.getvalue()), ('', 'INTERRUPTED\n'))


class RunInterruptTests(unittest.TestCase):
    """A run that has started is sealed INTERRUPTED: exit 2, one document, no failure object (not 130 and `interrupted`).

    A real signal goes to a child process that this test starts, while the launch of its agent stage is under way
    (the fake docker of tests/fake_docker.py; no container, no model)."""

    PRELUDE = '''
import os, signal, sys, time
sys.path.insert(0, {scripts!r})
import pi_lab, resources
resources.install_interrupt_handlers()
signal.alarm(120)  # no handler: the default action ends a hung child
real = pi_lab.stream_run
def stall(argv, *arguments, **options):
    if '/opt/pi-lab/worker.py' in argv and argv[argv.index('/opt/pi-lab/worker.py') + 1:][:1] == ['agent']:
        with open(os.environ['READY_FILE'], 'w') as marker:
            marker.write('ready')
        time.sleep(100)
    return real(argv, *arguments, **options)
pi_lab.stream_run = stall
'''

    def test_a_signal_during_the_agent_stage_leaves_one_interrupted_document_and_exit_code_2(self):
        for sent in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sent.name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                for name in ('home', 'project', 'secrets'):
                    (root / name).mkdir()
                (root / 'secrets').chmod(0o700)
                (root / 'project' / 'SPEC.md').write_text('specification')
                (root / 'plan.json').write_text(json.dumps(dry.PLAN))
                (root / 'endpoint.json').write_text(json.dumps(dry.ENDPOINT))
                _, state, environment = fake_docker.install(root)
                env = {key: value for key, value in os.environ.items()
                       if not key.startswith(('PI_APP_', 'PI_LAB_', 'XDG_')) and key not in ('PI_API_KEY', 'DOCKER_HOST', 'PATH')}
                env.update(PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE='1', HOME=str(root / 'home'),
                           FIXTURE_ENDPOINT_API_KEY='fixture-key-0123456789abcdef', READY_FILE=str(root / 'ready'), **environment)
                program = self.PRELUDE.format(scripts=str(SCRIPTS)) + fake_docker.WRAPPER.format(scripts=str(SCRIPTS))
                argv = ['run', '--project', str(root / 'project'), '--plan', str(root / 'plan.json'), '--endpoint',
                        str(root / 'endpoint.json'), '--results-dir', str(root / 'results'), '--lock-file', str(root / 'lease'),
                        '--secrets-dir', str(root / 'secrets'), '--format', 'json']
                with (root / 'out').open('w') as out, (root / 'err').open('w') as err:
                    child = subprocess.Popen([sys.executable, '-c', program, *argv], env=env, stdin=subprocess.DEVNULL,
                                             stdout=out, stderr=err)
                    try:
                        deadline = time.monotonic() + 60
                        while not marked(root / 'ready') and child.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.05)
                        self.assertTrue(marked(root / 'ready'), (root / 'err').read_text())
                        child.send_signal(sent)
                        code = child.wait(timeout=60)
                    finally:
                        if child.poll() is None:
                            child.kill()
                            child.wait()
                self.assertEqual(code, 2, (root / 'err').read_text())
                document = json.loads((root / 'out').read_text())
                self.assertEqual((document['document_type'], document['status'], document['exit_code'], document['sealed']),
                                 ('run_result', 'INTERRUPTED', 2, True))
                self.assertEqual((root / 'err').read_text(), '')


class ModuleErrorTests(Isolated):
    """A command module that cannot be loaded is a blocked run (exit code 2) that names the module."""

    def with_module(self, name, source):
        directory = self.root / 'modules'
        directory.mkdir(exist_ok=True)
        (directory / f'{name}.py').write_text(source, encoding='utf-8')
        patches = (mock.patch.object(sys, 'path', [str(directory), *sys.path]),
                   mock.patch.object(command_modules, 'COMMAND_MODULES', (name,)),
                   mock.patch.dict(sys.modules))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        sys.modules.pop(name, None)

    def blocked(self, argv, name, *words):
        code, out, err = self.invoke(argv)
        self.assertEqual(code, 2, err)
        self.assertTrue(err.startswith('BLOCKED [internal-error]'), err)
        self.assertNotIn('Traceback', err)
        self.assertIn(repr(name), err)
        for word in words:
            self.assertIn(word, err)
        return out, err

    def test_a_module_that_is_not_there_exits_2_and_names_itself(self):
        with mock.patch.object(command_modules, 'COMMAND_MODULES', ('module_that_is_not_there',)):
            self.blocked(['status'], 'module_that_is_not_there', 'ModuleNotFoundError')

    def test_an_import_error_without_text_still_says_what_it_is(self):
        self.with_module('silent_import_error', 'raise ImportError()\n')
        self.blocked(['status'], 'silent_import_error', 'ImportError')

    def test_a_module_whose_register_takes_no_argument_exits_2_and_names_itself(self):
        self.with_module('register_without_argument', 'def register():\n    pass\n')
        self.blocked(['status'], 'register_without_argument', 'TypeError')

    def test_a_module_whose_register_fails_exits_2_and_names_itself(self):
        self.with_module('register_that_fails', 'def register(subparsers):\n    raise KeyError("boom")\n')
        self.blocked(['status'], 'register_that_fails', 'KeyError', 'boom')

    def test_a_module_that_is_not_callable_still_exits_2(self):
        self.with_module('register_that_is_a_number', 'register = 5\n')
        self.blocked(['status'], 'register_that_is_a_number', 'int')

    def test_the_failure_is_one_object_under_json_and_the_command_keeps_its_document(self):
        self.with_module('register_without_argument', 'def register():\n    pass\n')
        code, out, err = self.invoke(['doctor', '--format', 'json'])
        self.assertEqual(code, 2)
        failure = self.failure_object(err, 2)
        self.assertEqual(failure['reason'], 'internal-error')
        self.assertIn("'register_without_argument'", failure['message'])
        self.assertEqual(self.one(out, 'stdout')['document_type'], 'doctor_report')

    def test_the_process_exits_with_2(self):
        directory = self.root / 'modules'
        directory.mkdir()
        (directory / 'register_without_argument.py').write_text('def register():\n    pass\n', encoding='utf-8')
        program = ("import sys, command_modules\n"
                   "command_modules.COMMAND_MODULES = ('register_without_argument',)\n"
                   "import pi_lab\n"
                   "sys.exit(pi_lab.cli(['status']))\n")
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': os.pathsep.join((str(directory), str(SCRIPTS)))}
        done = subprocess.run([sys.executable, '-c', program], env=env, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
        self.assertEqual((done.returncode, done.stdout), (2, ''), done.stderr)
        self.assertIn("command module 'register_without_argument'", done.stderr)


class StatusOfAMissingRunTests(Isolated):
    def test_a_directory_that_does_not_exist_is_blocked_with_exit_code_2_in_both_formats(self):
        for extra in ([], ['--format', 'json'], ['--watch', '--interval', '0.01']):
            with self.subTest(extra=extra):
                code, out, err = self.invoke(['status', '--run', str(self.root / 'missing'), *extra])
                self.assertEqual((code, out), (2, ''))
                self.assertIn('run-not-found', err)

    def test_a_file_in_place_of_the_directory_is_blocked_too(self):
        code, out, err = self.invoke(['status', '--run', str(self.root / 'afile'), '--format', 'json'])
        self.assertEqual((code, out), (2, ''))
        self.assertEqual(self.failure_object(err, 2)['reason'], 'run-not-found')


class RunControlTargetTests(Isolated):
    CONTROLS = (('steer', '--message', 'Continue'), ('extend-budget', '--turns', '+2'))

    def command(self, words, output_format, *extra, history_limits=None):
        entry = [str(SCRIPTS / 'pi_lab.py')]
        if history_limits is not None:
            events, size = history_limits
            entry = ['-c', f'import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import pi_lab; '
                     f'pi_lab.controls.PARENT_EVENTS = {events}; pi_lab.controls.HISTORY_BYTES = {size}; '
                     'sys.exit(pi_lab.cli(sys.argv[1:]))']
        return subprocess.run([sys.executable, *entry, *words, '--format', output_format, *map(str, extra)],
                              cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)

    def snapshot(self, root):
        records = {}
        for path in root.rglob('*'):
            try:
                content = path.read_bytes() if path.is_file() else None
            except PermissionError:
                content = 'unreadable'
            records[path.relative_to(root)] = (path.stat().st_mode, content)
        return records

    def assert_refused(self, reason, results, *extra, commands=CONTROLS, selector_args=None, history_limits=None):
        selector_args = ('--results-dir', results) if selector_args is None else selector_args
        for words in commands:
            for output_format in ('text', 'json'):
                with self.subTest(command=words[0], format=output_format, selector=selector_args, target=extra):
                    before = self.snapshot(results)
                    done = self.command(words, output_format, *selector_args, *extra, history_limits=history_limits)
                    self.assertEqual(self.snapshot(results), before)
                    self.assertEqual((done.returncode, done.stdout), (2, ''), done.stderr)
                    if output_format == 'json':
                        failure = self.failure_object(done.stderr, 2)
                        self.assertEqual((failure['status'], failure['reason']), ('BLOCKED', reason))
                    else:
                        refusals = [line for line in done.stderr.splitlines() if line.startswith('BLOCKED [')]
                        self.assertEqual(len(refusals), 1, done.stderr)
                        self.assertTrue(refusals[0].startswith(f'BLOCKED [{reason}]'), done.stderr)

    def test_missing_target_does_not_fall_back_to_an_existing_run(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        prepare(results)
        before = self.snapshot(results)
        self.assert_refused('run-not-found', results, '--run', results / 'missing')
        self.assertEqual(self.snapshot(results), before)

    def test_explicit_run_path_requires_each_component_to_exist(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, _ = prepare(results)
        path = run / 'absent-directory' / '..'
        self.assertFalse(path.exists())
        self.assert_refused('run-not-found', results, '--run', path)

    def test_empty_selector_does_not_fall_back_to_an_active_run(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, desc = prepare(results, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        (results / 'latest').symlink_to(run.name)
        self.assert_refused('run-not-found', results, '--run', '')
        self.assertEqual(lab.controls.history(run), [])
        self.assertFalse((Path(desc['inbox']) / 'directives').exists())
        self.assertFalse((run / 'stages' / desc['stage_id'] / 'budget-requests').exists())

    def test_absent_and_empty_results_select_no_run(self):
        results = self.root / 'results'
        self.assert_refused('run-not-found', results)
        self.assertFalse(results.exists())
        results.mkdir()
        self.assert_refused('run-not-found', results)
        self.assertEqual(list(results.iterdir()), [])

    def test_invalid_results_selector_does_not_select_an_active_run(self):
        from test_controls import prepare

        run, _ = prepare(self.root, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        (self.root / 'latest').symlink_to(run.name)
        selectors = ('', Path('absent-directory') / '..')
        for selector in selectors:
            self.assert_refused('run-not-found', run, selector_args=('--results-dir', selector))

    def test_configured_invalid_selectors_do_not_select_an_active_run(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, _ = prepare(results, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        (results / 'latest').symlink_to(run.name)
        config = self.root / 'project' / 'defaults.json'
        user = lab.lab_env.config_dir() / 'defaults.json'
        user.parent.mkdir(parents=True)
        for reason, suffix in (('run-not-found', 'absent-directory/..'),
                               ('invalid-stage-control', '../afile/../results')):
            with self.subTest(source='environment', selector=suffix):
                with mock.patch.dict(os.environ, {'PI_LAB_RESULTS_DIR': f'results/{suffix}'}):
                    self.assert_refused(reason, run, selector_args=())
            for path, args in ((user, ()), (config, ('--config', config))):
                with self.subTest(source=path, selector=suffix):
                    relative = os.path.relpath(results, path.parent)
                    path.write_text(json.dumps({'schema': 1, 'results_dir': f'{relative}/{suffix}'}))
                    with mock.patch.dict(os.environ, {'PI_LAB_RESULTS_DIR': ''}):
                        self.assert_refused(reason, run, selector_args=args)
                    path.unlink()
        config.write_text(json.dumps({'schema': 1, 'results_dir': ''}))
        self.assert_refused('invalid-defaults', run, selector_args=('--config', config))

    def test_malformed_intervention_history_leaves_the_run_unchanged(self):
        from test_controls import prepare

        run, desc = prepare(self.root, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        history = run / 'interventions.jsonl'
        # Refusal must preserve already existing queue entries as well as history.
        for words in self.CONTROLS:
            done = self.command(words, 'json', '--run', run)
            self.assertEqual(done.returncode, 0, done.stderr)
        original = history.read_bytes()
        events = lab.controls.history(run)
        requested = {**events[0], 'sequence': len(events) + 1}
        accepted = {**events[1], 'sequence': requested['sequence']}
        encoded = json.dumps(requested).encode()
        malformed = {
            'partial JSON': b'{\n',
            'partial final record': encoded[:-1],
            'unterminated complete record': encoded,
            'non-object': b'[]\n',
            'only header': b'{"schema":2,"status":"requested","sequence":6}\n',
            'duplicate key': encoded[:-1] + b', "kind": "steer"}\n',
        }
        for name, changes in (
            ('unknown schema', {'schema': 1}),
            ('wrong kind type', {'kind': ['steer']}),
            ('unknown kind', {'kind': 'other'}),
            ('unknown status', {'status': 'pending'}),
            ('unknown field', {'note': 'legacy note'}),
            ('wrong sequence', {'sequence': 1}),
            ('bad timestamp', {'timestamp': 'yesterday'}),
            ('bad identifier', {'id': ''}),
            ('missing command kind', {'kind': None}),
            ('bad hash', {'payload_digest': 'digest'}),
            ('bad revision', {'expected_stage_revision': False}),
            ('bad source', {'authorization_source': 'unknown'}),
            ('status-specific required field', {'status': 'application_error'}),
            ('status-specific forbidden field', {'host_applied': True}),
            ('bad budget limits', {'kind': 'extend_budget', 'status': 'accepted',
                                   'expected_stage_revision': 1, 'expected_budget_revision': 0,
                                   'before': {'timeout_seconds': 600}, 'after': {'timeout_seconds': '700'}}),
            ('bad observation status', {'status': 'observed', 'expected_stage_revision': 1,
                                        'trusted': False, 'observation_digest': 'b' * 64, 'child_status': []}),
            ('unresolved stage with a revision', {'stage_id': None, 'expected_stage_revision': 1}),
            ('unresolved stage with a segment', {'stage_id': None, 'segment_id': requested['stage_id']}),
            ('partial run identity', {'stage_id': None, 'attempt_id': None}),
        ):
            malformed[name] = (json.dumps({**requested, **changes}) + '\n').encode()
        for status in ('rejected', 'application_error'):
            failure = {**requested, 'status': status, 'reason_code': 'control_operation_failed'}
            for key in ('id', 'intervention_id', 'kind', 'payload_digest'):
                malformed[f'{status} without {key}'] = (json.dumps({**failure, key: None}) + '\n').encode()
            aggregate = dict.fromkeys(('id', 'intervention_id', 'kind', 'segment_id', 'payload_digest',
                                       'expected_stage_revision', 'expected_budget_revision'))
            malformed[f'{status} with aggregate identities'] = (json.dumps({**failure, **aggregate}) + '\n').encode()
        applied = {**accepted, 'status': 'applied', 'action': 'interrupt_signal', 'host_applied': True}
        for name, changes in (
            ('unconfirmed interrupt', {'host_applied': False}),
            ('interrupt with continuation fields', {'successor_segment_id': requested['stage_id'],
                                                    'session_sha256': 'c' * 64}),
            ('continuation with interrupt fields', {'action': 'continuation_launch'}),
        ):
            malformed[name] = (json.dumps({**applied, **changes}) + '\n').encode()
        for name, entry in malformed.items():
            with self.subTest(record=name):
                history.write_bytes(original + entry)
                self.assert_refused('invalid-stage-control', run, '--run', run)

    def test_controls_append_to_baseline_unresolved_stage_history(self):
        from test_controls import prepare

        # Captured from the earlier CLI for both commands, before and after
        # creating identity.json, while no stage could be resolved.
        original = (TESTS / 'fixtures' / 'intervention-unresolved-history.jsonl').read_bytes()
        run = self.root / 'run'
        run.mkdir()
        last = json.loads(original.splitlines()[-1])
        identity = {key: last[key] for key in ('run_id', 'attempt_id')}
        lab.save(run / 'identity.json', {'schema': 2, **identity})
        _, desc = prepare(self.root, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        history = run / 'interventions.jsonl'
        history.write_bytes(original)
        legacy = lab.controls.history(run)
        self.assertEqual(len(legacy), 8)
        for offset in range(0, len(legacy), 2):
            requested, rejected = legacy[offset:offset + 2]
            self.assertEqual((requested['status'], rejected['status']), ('requested', 'rejected'))
            self.assertEqual(rejected['reason_code'], 'control_operation_failed')
            self.assertEqual(requested['kind'], ('steer', 'extend_budget')[offset // 2 % 2])
            for key in lab.controls.HISTORY_CONTEXT:
                self.assertEqual(requested[key], rejected[key])
            for key in ('run_id', 'attempt_id'):
                self.assertEqual(requested[key], identity[key] if offset >= 4 else None)
            for key in ('stage_id', 'segment_id', 'expected_stage_revision', 'expected_budget_revision'):
                self.assertIsNone(requested[key])

        expected = []
        for output_format in ('text', 'json'):
            for words in self.CONTROLS:
                with self.subTest(command=words[0], format=output_format):
                    done = self.command(words, output_format, '--run', run)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    expected.extend(('requested', 'accepted', 'queued') if words[0] == 'steer' else ('requested', 'queued'))
        self.assertTrue(history.read_bytes().startswith(original))
        appended = lab.controls.history(run)[len(legacy):]
        self.assertEqual([row['status'] for row in appended], expected)
        self.assertEqual([row['stage_id'] for row in appended], [desc['stage_id']] * len(expected))

    def test_controls_append_to_historical_schema_two_records(self):
        from test_controls import prepare

        run, desc = prepare(self.root, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        history = run / 'interventions.jsonl'
        # Independently encode the historical writer's schema, including the
        # second-only timestamp and both shapes of observation.
        context = {key: desc[key] for key in ('run_id', 'attempt_id', 'stage_id', 'segment_id')}
        steer = {**context, 'id': '00000000-0000-4000-8000-000000000001',
                 'intervention_id': '00000000-0000-4000-8000-000000000002', 'kind': 'steer',
                 'payload_digest': 'a' * 64, 'expected_stage_revision': 1, 'expected_budget_revision': None}
        budget = {**steer, 'id': '00000000-0000-4000-8000-000000000003',
                  'intervention_id': '00000000-0000-4000-8000-000000000004',
                  'kind': 'extend_budget', 'expected_budget_revision': 0}
        limits = {'before': {'timeout_seconds': 60}, 'after': {'timeout_seconds': 120}}
        patch = {**steer, 'id': '00000000-0000-4000-8000-000000000005',
                 'intervention_id': '00000000-0000-4000-8000-000000000006', 'kind': 'patch'}
        failed_patch = {**patch, 'stage_id': None, 'segment_id': None, 'expected_stage_revision': None}
        summary = {**dict.fromkeys(steer), **context, 'segment_id': None, 'trusted': False, 'observations_left_out': 2}
        events = [
            ('requested', {**steer, 'expected_stage_revision': None}),
            ('accepted', steer), ('queued', steer),
            ('observed', {**steer, 'child_status': 'applied', 'observation_digest': 'b' * 64, 'trusted': False}),
            ('observed', summary),
            ('applied', {**steer, 'action': 'continuation_launch', 'session_sha256': 'c' * 64,
                         'successor_segment_id': '00000000-0000-4000-8000-000000000007'}),
            ('requested', {**budget, 'expected_stage_revision': None, 'expected_budget_revision': None}),
            ('queued', budget), ('accepted', {**budget, **limits}),
            ('applied', {**budget, **limits, 'budget_revision': 1, 'host_applied': True}),
            ('observed', {**budget, 'child_status': 'applied', 'observation_digest': 'e' * 64,
                          'child_budget_revision': 1, 'trusted': False}),
            ('rejected', {**budget, 'reason_code': 'budget_rejected'}),
            ('requested', failed_patch),
            ('rejected', {**failed_patch, 'reason_code': 'control_operation_failed'}),
            ('accepted', {**patch, 'patch_sha256': 'd' * 64}),
            ('applied', {**patch, 'patch_sha256': 'd' * 64, 'host_applied': True}),
            ('application_error', {**patch, 'expected_stage_revision': None, 'reason_code': 'control_operation_failed'}),
        ]
        original = ''.join(json.dumps({**record, 'schema': 2, 'sequence': sequence, 'status': status,
                                       'timestamp': '2025-01-01T00:00:00+00:00',
                                       'authorization_source': 'parent_cli'}) + '\n'
                           for sequence, (status, record) in enumerate(events, 1)).encode()
        history.write_bytes(original)
        expected = []
        for output_format in ('text', 'json'):
            for words in self.CONTROLS:
                with self.subTest(command=words[0], format=output_format):
                    done = self.command(words, output_format, '--run', run)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    expected.extend(('requested', 'accepted', 'queued') if words[0] == 'steer' else ('requested', 'queued'))
        self.assertTrue(history.read_bytes().startswith(original))
        appended = lab.controls.history(run)[len(events):]
        self.assertEqual([row['status'] for row in appended], expected)
        self.assertEqual([row['sequence'] for row in appended], list(range(len(events) + 1, len(events) + len(expected) + 1)))

    def test_controls_refuse_when_only_the_first_event_would_fit(self):
        from test_controls import prepare

        run, _ = prepare(self.root, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        for words in self.CONTROLS:
            done = self.command(words, 'json', '--run', run)
            self.assertEqual(done.returncode, 0, done.stderr)
        history = run / 'interventions.jsonl'
        original = history.read_bytes()
        # Leave room for one event but insufficient room for the whole command.
        for limits in ((len(original.splitlines()) + 1, lab.controls.HISTORY_BYTES),
                       (lab.controls.PARENT_EVENTS, len(original) + len(original.splitlines(keepends=True)[0]))):
            with self.subTest(limits=limits):
                self.assert_refused('invalid-stage-control', run, '--run', run, history_limits=limits)

    @unittest.skipIf(os.getuid() == 0, 'file mode does not deny access to root')
    def test_inaccessible_targets_are_refused_without_writes(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, _ = prepare(results)
        (results / 'latest').symlink_to(run.name)
        before = self.snapshot(results)
        for path, mode, target in ((run, 0, ('--run', run)), (results, 0o100, ())):
            original = path.stat().st_mode
            path.chmod(mode)
            try:
                self.assert_refused('invalid-stage-control', results, *target)
            finally:
                path.chmod(original)
            self.assertEqual(self.snapshot(results), before)

    def test_malformed_targets_are_refused_without_writes(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, desc = prepare(results)
        for path, content in ((run / 'stages' / desc['stage_id'] / 'state.json', '{}'),
                              (run / 'active_stage.json', '{')):
            original = path.read_bytes()
            path.write_text(content)
            before = self.snapshot(results)
            self.assert_refused('invalid-stage-control', results, '--run', run)
            self.assertEqual(self.snapshot(results), before)
            path.write_bytes(original)
        before = self.snapshot(results)
        self.assert_refused('invalid-stage-control', results, '--run', self.root / 'afile')
        self.assertEqual(self.snapshot(results), before)
        self.assertEqual((self.root / 'afile').read_text(), 'x')

    def test_implicit_stage_requires_a_supported_schema_and_stage_id(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, desc = prepare(results)
        active = run / 'active_stage.json'
        original = lab.controls.read(active)
        for field, value in (('schema', None), ('schema', 2.0), ('schema', 1),
                             ('stage_id', None), ('stage_id', desc['label'])):
            with self.subTest(field=field, value=value):
                lab.controls.atomic(active, {**original, field: value})
                self.assert_refused('invalid-stage-control', results)
                self.assert_refused('invalid-stage-control', results, '--run', run)

    def test_incomplete_descriptor_and_invalid_lifecycle_leave_the_run_unchanged(self):
        from test_controls import prepare

        results = self.root / 'results'
        results.mkdir()
        run, desc = prepare(results)
        stage = run / 'stages' / desc['stage_id']
        descriptor = stage / 'descriptor.json'
        state = stage / 'state.json'
        lifecycle = lab.controls.read(state)
        for field in ('kind', 'run_id', 'attempt_id'):
            with self.subTest(missing_field=field):
                lab.controls.atomic(descriptor, {k: v for k, v in desc.items() if k != field})
                self.assert_refused('invalid-stage-control', results, '--run', run)
        lab.controls.atomic(descriptor, desc)
        for field, value in (('status', 'unknown'), ('revision', -1), ('segment_id', [])):
            with self.subTest(field=field):
                lab.controls.atomic(state, {**lifecycle, field: value})
                self.assert_refused('invalid-stage-control', results, '--run', run)

    def test_missing_stage_lock_does_not_get_created(self):
        from test_controls import prepare

        run, desc = prepare(self.root)
        (run / 'stages' / desc['stage_id'] / 'lock').unlink()
        self.assert_refused('invalid-stage-control', run, '--run', run)

    def test_missing_or_malformed_budget_record_leaves_the_run_unchanged(self):
        from test_controls import prepare

        run, desc = prepare(self.root)
        budget = lab.controls.budget_path(run, desc)
        original = lab.controls.read(budget)
        budget.unlink()
        extend = self.CONTROLS[1:]
        self.assert_refused('invalid-stage-control', run, '--run', run, commands=extend)
        for value in ('{}', '{', json.dumps({**original, 'effective_limits': {'timeout_seconds': '30'}})):
            with self.subTest(record=value):
                budget.write_text(value)
                self.assert_refused('invalid-stage-control', run, '--run', run, commands=extend)

    @unittest.skipIf(os.getuid() == 0, 'file mode does not deny access to root')
    def test_unreadable_budget_and_unwritable_steering_inbox_leave_the_run_unchanged(self):
        from test_controls import prepare

        run, desc = prepare(self.root)
        history = run / 'interventions.jsonl'
        history.touch()
        before = self.snapshot(run)
        for path, mode, commands in ((lab.controls.budget_path(run, desc), 0, self.CONTROLS[1:]),
                                     (Path(desc['inbox']), 0o500, self.CONTROLS[:1]),
                                     (history, 0, self.CONTROLS)):
            original = path.stat().st_mode
            path.chmod(mode)
            try:
                self.assert_refused('invalid-stage-control', run, '--run', run, commands=commands)
            finally:
                path.chmod(original)
            self.assertEqual(self.snapshot(run), before)

    def test_damaged_control_destinations_leave_the_run_unchanged(self):
        from test_controls import prepare

        run, desc = prepare(self.root)
        stage = run / 'stages' / desc['stage_id']
        inbox = Path(desc['inbox'])
        inbox.rename(inbox.with_name('old-inbox'))
        self.assert_refused('invalid-stage-control', run, '--run', run)
        inbox.with_name('old-inbox').rename(inbox)
        for path, commands in ((inbox / 'directives', self.CONTROLS[:1]),
                               (stage / 'budget-requests', self.CONTROLS[1:]),
                               (stage / 'budget-updates', self.CONTROLS[1:])):
            with self.subTest(destination=path.name):
                path.write_text('fixture')
                self.assert_refused('invalid-stage-control', run, '--run', run, commands=commands)
                path.unlink()

    def test_an_active_run_queues_both_controls(self):
        from test_controls import prepare

        os.environ.pop('PI_LAB_RESULTS_DIR')
        results = Path(lab.default_runs_dir())
        results.mkdir(parents=True)
        run, desc = prepare(results, limits={'max_turns': 10, 'timeout_seconds': 600, 'max_total_tokens': 1000})
        relative_run = run.relative_to(self.root)
        config = self.root / 'project' / 'defaults.json'
        through_run = relative_run / '..'
        config.write_text(json.dumps({'schema': 1, 'results_dir': str(Path('..') / through_run)}))
        invalid = 'absent-directory/..'
        other_config = config.with_name('other.json')
        other_config.write_text(json.dumps({'schema': 1, 'results_dir': invalid}))
        targets = (
            ((), {}),
            (('--results-dir', results), {}),
            (('--results-dir', through_run, '--config', config), {'PI_LAB_RESULTS_DIR': invalid}),
            (('--run', run), {}),
            (('--run', relative_run / 'stages' / '..', '--stage', desc['label']), {}),
            (('--config', other_config), {'PI_LAB_RESULTS_DIR': str(through_run)}),
            (('--config', config), {}),
            (('--config', config), {'PI_LAB_RESULTS_DIR': ''}),
        )
        for target, env in targets:
            for output_format in ('text', 'json'):
                for words in self.CONTROLS:
                    with self.subTest(command=words[0], format=output_format, target=target, env=env):
                        with mock.patch.dict(os.environ, env):
                            done = self.command(words, output_format, *target)
                        self.assertEqual(done.returncode, 0, done.stderr)
                        if output_format == 'json':
                            self.assertEqual(done.stderr, '')
                        queued = self.one(done.stdout, 'stdout')
                        self.assertEqual((queued['status'], queued['stage_id']), ('queued', desc['stage_id']))
                        folder = (Path(desc['inbox']) / 'directives' if words[0] == 'steer'
                                  else run / 'stages' / desc['stage_id'] / 'budget-requests')
                        record = lab.controls.read(folder / (queued['command_id'] + '.json'))
                        self.assertEqual(record['stage_id'], desc['stage_id'])
                        if words[0] == 'steer':
                            self.assertEqual(record['message'], 'Continue')
                        else:
                            self.assertEqual(record['limits']['max_turns'], 12)


if __name__ == '__main__':
    unittest.main()
