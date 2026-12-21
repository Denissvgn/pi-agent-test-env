"""The failures that a caller or the host causes end with the code and the remedy of their own cause.

Each row of the table runs the real command line (a subprocess, with a fake docker first on PATH, a temporary HOME and
the PI_LAB_ directories inside it) and reads the code, the message and the remedy that the user reads. A row fails when
the code is internal-error or not of the table, when the exit code is 0, when the message or the remedy loses the word
that names its cause, and, where the table's own sentence would not fit, when the remedy falls back to it. Rows that need
a folder or file nobody may read are skipped under root, which reads everything: the skip says so.

The compiled-plan rows and the quickstart rows run the same command in this process, with Docker replaced, because
their fixtures are built from the real compiler. `secrets clear` and `env clear` are checked separately: with a store or a
saved environment that cannot be reached they refuse and report nothing as removed.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import pathlib
import re
import stat
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
for _path in (TESTS, ROOT / 'scripts', ROOT / 'runtime'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import fake_docker  # noqa: E402
import lab_env  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import secret_store  # noqa: E402
import test_blocked_causes as blocked_fixture  # noqa: E402
import test_quickstart as quickstart_fixture  # noqa: E402

ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192, 'max_tokens': 1024,
            'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
KEY = 'invented-test-key-' + 'k' * 24  # not a key of anything
NOT_ROOT = unittest.skipIf(os.geteuid() == 0, 'root reads and writes whatever its permissions say: nothing is refused')
FAILURE = re.compile(r'^(BLOCKED|INCOMPLETE|INTERNAL) \[([^\]]+)\](?: phase=\S+)?(?: \(\w+\))?: (.*)$')


class Result:
    """What a command printed: the code of the failure, its message and its remedy, and the two streams."""

    def __init__(self, process):
        self.exit, self.out, self.err = process.returncode, process.stdout, process.stderr
        lines = self.err.splitlines()
        found = next((FAILURE.match(line) for line in lines if FAILURE.match(line)), None)
        self.code, self.message = (found.group(2), found.group(3)) if found else (None, '')
        self.remedy = next((line[len('Remedy: '):] for line in lines if line.startswith('Remedy: ')), '')

    def document(self):
        return json.loads(self.out)

    def row(self, check):
        """A row of the doctor report."""
        rows = {row['check']: row for row in self.document()['checks']}
        found = rows[check]
        self.code, self.message, self.remedy = found.get('reason'), found['detail'], found.get('remedy', '')
        return found


class World:
    """A temporary home with the saved environment, the secret store and the results directory inside it."""

    def __init__(self, case):
        temporary = tempfile.TemporaryDirectory(prefix='pi-remedies-')
        case.addCleanup(temporary.cleanup)
        self.case = case
        self.top = Path(temporary.name).resolve()
        self.home = self.top / 'home'
        self.home.mkdir()
        self.project = self.top / 'project'
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        self.plan = self.top / 'plan.json'
        self.plan.write_text(json.dumps(PLAN))
        self.endpoint = self.top / 'endpoint.json'
        self.endpoint.write_text(json.dumps(ENDPOINT))
        self.store, self.config, self.state = self.top / 'secrets', self.top / 'config', self.top / 'state'
        for folder in (self.store, self.config, self.state):
            folder.mkdir(mode=0o700)
        _, _, self.environment = fake_docker.install(self.top)
        self.environment.update(PI_LAB_SECRETS_DIR=str(self.store), PI_LAB_CONFIG_DIR=str(self.config),
                               PI_LAB_STATE_DIR=str(self.state), PI_LAB_LOCK_FILE=str(self.top / 'lease'),
                               PI_LAB_RESULTS_DIR=str(self.top / 'results'))

    def run(self, *argv, extra=None, input=None, prelude=''):
        process = fake_docker.run_command_line(argv, home=self.home, environment={**self.environment, **(extra or {})},
                                               cwd=self.top, input=input, prelude=prelude, timeout=120)
        return Result(process)

    def lock(self, path, mode=0):
        """Take every right from a folder or file until the test ends."""
        os.chmod(path, mode)
        self.case.addCleanup(os.chmod, path, 0o700)

    def key(self, text=KEY, name='FIXTURE_ENDPOINT_API_KEY'):
        path = self.store / name
        path.write_text(text)
        path.chmod(0o600)
        return path

    def daemon_lost(self):
        """A docker that answers `info` and the context, and then fails every other call like a daemon that went away."""
        script = Path(self.environment['PATH']) / 'docker'
        script.write_text('#!/bin/sh\n'
                          'case "$1" in\n'
                          ' info) echo \'{"ID":"x","ServerVersion":"27.0.0","OSType":"linux","Architecture":"aarch64"}\';;\n'
                          ' context) if [ "$2" = show ]; then echo default; else '
                          'echo \'[{"Endpoints":{"docker":{"Host":"unix:///var/run/docker.sock"}}}]\'; fi;;\n'
                          ' *) echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon '
                          'running?" >&2; exit 1;;\n'
                          'esac\n')

    def experiment(self, **changes):
        """An experiment definition whose files are in the temporary directory; `changes` replace its fields."""
        resources = str(ROOT / 'assets/resources/low-impact.json')
        definition = {'schema': 1, 'name': 'fixture', 'baseline': 'a', 'repetitions': 1,
                      'budgets': {'timeout_seconds': 60, 'max_turns': 5, 'max_total_tokens': 1000},
                      'execution': {'image': 'sha256:' + 'a' * 64, 'platform': 'linux/arm64', 'resources': resources},
                      'policies': {'primary_attempt': 'first', 'assistance': 'exclude', 'on_failure': 'continue', 'max_attempts': 1},
                      'cases': [{'name': 'case', 'project': str(self.project), 'plan': str(self.top / 'no-such-plan.json')}],
                      'variants': [{'name': 'a'}, {'name': 'b'}], **changes}
        path = self.top / 'definition.json'
        path.write_text(json.dumps(definition))
        return path


ROWS = {}


def row(name, code, message=(), remedy=(), own=True, root=False):
    """One failure of the table: its code, words that name its cause in the message and in the remedy, and whether the
    remedy is its own (it differs from the table's sentence for the code). `root` is for a row that root can also meet."""
    def register(function):
        ROWS[name] = (function, code, message, remedy, own, root)
        return function
    return register


# --- the plan, the endpoint and the compiled plan ---------------------------------------------------------------------

@row('run, plan file missing', 'invalid-plan', ('no such file',), ('--plan', 'init-plan'), root=True)
def _(world):
    return world.run('run', '--project', world.project, '--plan', world.top / 'absent.json', '--endpoint', world.endpoint)


@row('run, endpoint file missing', 'invalid-endpoint', ('no such file',), ('--endpoint', 'saved environment'), root=True)
def _(world):
    return world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.top / 'absent.json')


@row('run, environment file missing', 'invalid-environment-file', ('no such file',), ('--environment', 'default project environment'), root=True)
def _(world):
    return world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.endpoint,
                     '--environment', world.top / 'absent.json')


@row('run, plan file unreadable', 'invalid-plan', ('permission denied',), ('read access', 'chmod u+r'))
def _(world):
    world.lock(world.plan)
    return world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.endpoint)


@row('run, saved environment folder unreadable', 'environment-corrupt', ('cannot be', 'permission denied'), ('chmod u+rwx', 'env clear'))
def _(world):
    world.lock(world.config)
    return world.run('run', '--project', world.project, '--plan', world.plan, '--session', 'fixture',
                     extra={'PI_LAB_NO_DEFAULTS': '1'})  # the unreadable folder also holds the defaults file: its own refusal


# --- the stored key and the store ----------------------------------------------------------------------------------------

@row('run, stored key is not UTF-8', 'invalid-secret', ('not utf-8',), ('secrets set FIXTURE_ENDPOINT_API_KEY', 'secrets clear'), root=True)
def _(world):
    (world.store / 'FIXTURE_ENDPOINT_API_KEY').write_bytes(b'\xff\xfe\xfd' * 12)
    (world.store / 'FIXTURE_ENDPOINT_API_KEY').chmod(0o600)
    return world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.endpoint)


@row('run, stored key unreadable', 'secret-store-insecure', ('FIXTURE_ENDPOINT_API_KEY: permission denied',),
     ('chmod 600', 'FIXTURE_ENDPOINT_API_KEY'))
def _(world):
    world.lock(world.key())
    return world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.endpoint)


@row('run, store folder unreadable', 'secret-store-insecure', ('permission denied',), ('chmod 700',))
def _(world):
    world.key()
    world.lock(world.store)
    result = world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.endpoint)
    world.case.assertNotIn('FIXTURE_ENDPOINT_API_KEY', result.message, 'the folder is the cause: the message names it, not a key file')
    world.case.assertIn(f"chmod 700 {world.store}", result.remedy)
    return result


@row('run --prompt-secret, store cannot be written to', 'secret-store-insecure', ('cannot be written to', 'nothing was stored'),
     ('chmod u+w',))
def _(world):
    world.lock(world.store, 0o500)
    prelude = f'import secret_store; secret_store.prompt_secret = lambda name: {KEY!r}\n'
    return world.run('run', '--project', world.project, '--plan', world.plan, '--endpoint', world.endpoint, '--prompt-secret',
                     prelude=prelude)


@row('secrets set, store cannot be written to', 'secret-store-insecure', ('cannot be written to', 'nothing was stored'), ('chmod u+w',))
def _(world):
    world.lock(world.store, 0o500)
    return world.run('secrets', 'set', 'FIXTURE_ENDPOINT_API_KEY', '--stdin', input=KEY)


@row('secrets set, store folder unreadable', 'secret-store-insecure', ('permission denied',), ('chmod 700',))
def _(world):
    world.lock(world.store)
    return world.run('secrets', 'set', 'FIXTURE_ENDPOINT_API_KEY', '--stdin', input=KEY)


# --- experiments ------------------------------------------------------------------------------------------------------------

@row('experiment-prepare, definition missing', 'invalid-experiment', ('experiment definition cannot be read', 'no such file'),
     ('--definition', 'validate-experiment'), root=True)
def _(world):
    return world.run('experiment-prepare', '--definition', world.top / 'absent.json', '--experiment-dir', world.top / 'experiment')


@row('validate-experiment, definition missing', 'invalid-experiment', ('experiment definition cannot be read',),
     ('--definition',), root=True)
def _(world):
    return world.run('validate-experiment', '--definition', world.top / 'absent.json')


@row('experiment-prepare, case plan missing', 'invalid-experiment', ('plan of case case cannot be read', 'no-such-plan.json'),
     ('plan file of the case', 'validate-plan'), root=True)
def _(world):
    return world.run('experiment-prepare', '--definition', world.experiment(), '--experiment-dir', world.top / 'experiment')


# --- doctor ------------------------------------------------------------------------------------------------------------------

@row('doctor, image row while the daemon is lost', 'docker-daemon-unavailable', ('cannot connect',), ('start docker',), own=False, root=True)
def _(world):
    world.daemon_lost()
    result = world.run('doctor', '--skip-network', '--endpoint', world.endpoint, '--format', 'json')
    world.case.assertEqual(result.row('image')['status'], 'fail')
    return result


@row('doctor, environment row, saved environment folder unreadable', 'environment-corrupt', ('cannot be', 'permission denied'),
     ('chmod u+rwx', 'env clear'))
def _(world):
    world.lock(world.config)
    result = world.run('doctor', '--skip-network', '--session', 'fixture')
    result.row('environment')
    return result


@row('doctor, key row, store folder unreadable', 'secret-store-insecure', ('permission denied',), ('chmod 700',))
def _(world):
    world.key()
    world.lock(world.store)
    result = world.run('doctor', '--skip-network', '--endpoint', world.endpoint)
    result.row('endpoint-key')
    world.case.assertNotIn('FIXTURE_ENDPOINT_API_KEY:', result.message, 'the folder is the cause, not the key file')
    return result


@row('doctor, key row, stored key unreadable', 'secret-store-insecure', ('FIXTURE_ENDPOINT_API_KEY: permission denied',),
     ('chmod 600',))
def _(world):
    world.lock(world.key())
    result = world.run('doctor', '--skip-network', '--endpoint', world.endpoint)
    result.row('endpoint-key')
    return result


@row('doctor, endpoint row, endpoint file missing', 'invalid-endpoint', ('no such file',), ('--endpoint', 'saved environment'), root=True)
def _(world):
    result = world.run('doctor', '--skip-network', '--endpoint', world.top / 'absent.json')
    result.row('endpoint-file')
    return result


@row('doctor, defaults row, defaults file damaged', 'invalid-defaults', ('defaults',), ('PI_LAB_NO_DEFAULTS=1', 'defaults show'), own=False, root=True)
def _(world):
    (world.config / 'defaults.json').write_text('{not json')
    result = world.run('doctor', '--skip-network', '--endpoint', world.endpoint)
    result.row('defaults')
    return result


# --- the results directory ---------------------------------------------------------------------------------------------------

for command in ('report', 'diff'):
    @row(f'{command}, results directory unreadable', 'run-not-found', ('results directory cannot be read', 'permission denied'),
         ('chmod u+rwx', '--results-dir'))
    def _(world, command=command):
        results = world.top / 'results'
        results.mkdir(mode=0o700)
        world.lock(results)
        return world.run(command, '--results-dir', results)


class TableTests(unittest.TestCase):
    def test_every_failure_ends_with_a_code_of_the_table_and_a_remedy_that_fits_its_cause(self):
        for name, (function, code, message, remedy, own, root) in ROWS.items():
            with self.subTest(failure=name):
                if os.geteuid() == 0 and not root:
                    continue  # reported by the skip test below: root meets no permission error
                result = function(World(self))
                self.assertNotEqual(result.exit, 0, result.err)
                self.assertEqual(result.code, code, result.err)
                self.assertIn(code, reasons.CODES)
                self.assertNotEqual(result.code, reasons.INTERNAL_ERROR)
                self.assertNotIn('internal-error', result.err)
                for word in message:
                    self.assertIn(word.lower(), result.message.lower())
                for word in remedy:
                    self.assertIn(word.lower(), result.remedy.lower())
                if own:
                    self.assertNotEqual(result.remedy, reasons.remedy(code, name='NAME', image='IMAGE', command='COMMAND'),
                                        'the remedy is the table\'s sentence, which does not fit this cause')

    @unittest.skipUnless(os.geteuid() == 0, 'the rows that need a folder nobody may read run when the user is not root')
    def test_under_root_the_rows_that_need_an_unreadable_folder_are_skipped(self):
        self.assertTrue([name for name, entry in ROWS.items() if not entry[5]])

    def test_the_table_has_a_row_for_every_failure_that_was_named(self):
        for part in ('plan file missing', 'endpoint file missing', 'stored key is not UTF-8', 'stored key unreadable',
                     'store cannot be written to', 'definition missing', 'case plan missing', 'image row', 'environment row',
                     'results directory unreadable', 'defaults file damaged'):
            self.assertTrue([name for name in ROWS if part in name], part)


# --- the compiled plan ------------------------------------------------------------------------------------------------------

class CompiledPlanRows(unittest.TestCase):
    """The real compiler and the real offline check and preparation of `run --compiled-plan`; only Docker is replaced."""
    setUp = blocked_fixture.CompiledPlanCases.setUp  # its fixture, without its tests

    def invoke(self, plan=None, saved=None):
        argv = ['run', '--compiled-plan', str(plan or self.plan), '--results-dir', str(self.root / 'runs'), '--lock-file',
                str(self.root / 'lease'), '--secrets-dir', str(self.store), '--session', 'fixture', '--project', str(self.project)]
        endpoint = lab.normalize_endpoint(saved or self.fixture.endpoint)
        with contextlib.ExitStack() as stack:
            out, err = io.StringIO(), io.StringIO()
            for patch in (mock.patch.object(lab_env, 'evaluate', return_value={'state': 'ready'}),
                          mock.patch.object(lab_env, 'load_saved', return_value=(endpoint, {})),
                          mock.patch.object(lab, 'docker_info', side_effect=lambda: self.docker),
                          mock.patch.object(lab, 'command', side_effect=blocked_fixture.context),
                          mock.patch.object(lab, 'probe_image', side_effect=lambda *a: __import__('copy').deepcopy(self.image)),
                          mock.patch.object(lab, 'run_stage', side_effect=AssertionError('a stage started')),
                          mock.patch.dict(lab.OUTPUT),
                          contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
                stack.enter_context(patch)
            code = lab.cli(argv)
        lines = err.getvalue().splitlines()
        found = next(FAILURE.match(line) for line in lines if FAILURE.match(line))
        remedy = next(line[len('Remedy: '):] for line in lines if line.startswith('Remedy: '))
        return code, found.group(2), found.group(3), remedy

    def test_a_missing_compiled_plan_says_so_and_names_the_compiler(self):
        code, reason, message, remedy = self.invoke(self.plan.parent / 'nowhere' / 'plan.json')
        self.assertEqual((code, reason), (2, 'invalid-plan'))
        self.assertIn('does not exist', message)
        self.assertIn('compile-application-plan', remedy)
        self.assertNotEqual(remedy, reasons.remedy('invalid-plan'))

    def test_a_compiled_plan_that_was_changed_says_so_and_names_the_compiler(self):
        for name in ('inference.json', 'plan.json'):
            with self.subTest(changed=name):
                fresh = pathlib.Path(self.fixture.compile(name='changed-' + name)['root'])
                target = fresh / name
                target.chmod(0o600)
                target.write_text(target.read_text() + ' ')
                code, reason, message, remedy = self.invoke(fresh / 'plan.json')
                self.assertEqual((code, reason), (2, 'invalid-plan'))
                self.assertIn('cannot be used', message)
                self.assertIn('changed', message)
                for word in ('compile-application-plan', 'again', 'new'):
                    self.assertIn(word, remedy)
                self.assertNotEqual(remedy, reasons.remedy('invalid-plan'))

    def test_a_saved_environment_that_changed_since_the_compilation_has_its_own_code_and_remedy(self):
        changed = {**self.fixture.endpoint, 'model': 'another-model'}
        code, reason, message, remedy = self.invoke(saved=changed)
        self.assertEqual((code, reason), (2, 'environment-configuration-changed'))
        self.assertIn('not the one that the compiled plan froze', message)
        for word in ('env save', 'compile-application-plan', '--compiled-plan'):
            self.assertIn(word, remedy)
        self.assertNotEqual(reason, reasons.INTERNAL_ERROR)

    def test_the_saved_environment_of_the_plan_is_not_refused_for_a_change(self):
        """Control: the same command with the unchanged environment reaches the first stage (which the fixture stops)."""
        try:
            _, reason, message, _ = self.invoke()
        except StopIteration:  # no failure line at all
            return
        self.assertNotIn(reason, ('environment-configuration-changed', 'invalid-plan'), message)


# --- quickstart ----------------------------------------------------------------------------------------------------------------

class QuickstartMessages(quickstart_fixture.QuickstartCase):
    """The message and the remedy of the exit-11 stop agree: the endpoint is where the remedy says it is."""

    def setUp(self):
        super().setUp()
        output = mock.patch.dict(lab.OUTPUT)  # lab.cli leaves the output format of its command behind: no later test may see it
        output.start()
        self.addCleanup(output.stop)

    def stop(self, *argv):
        host = quickstart_fixture.ConfirmationTests.refuse_every_side_effect(self)
        code, out, err = self.quickstart(*argv, patches=host)
        self.assertEqual(code, 11, err)
        lines = err.splitlines()
        message = next(line for line in lines if line.startswith('BLOCKED ['))
        remedy = next(line for line in lines if line.startswith('Remedy: '))
        confirm = next(line for line in lines if line.startswith('Confirm command: '))
        return message, remedy, confirm

    def test_a_new_endpoint_is_in_the_confirm_command_and_the_remedy_sends_the_person_there(self):
        message, remedy, confirm = self.stop('--base-url', quickstart_fixture.BASE, '--model', 'unit-model')
        self.assertNotIn('<REDACTED>', message + remedy)
        self.assertIn(quickstart_fixture.BASE, confirm)
        self.assertIn('confirm command', remedy)
        self.assertIn('unit-model', confirm)

    def test_a_saved_environment_is_shown_by_the_command_that_the_remedy_names(self):
        lab_env.save_environment({'base_url': quickstart_fixture.BASE, 'host_base_url': quickstart_fixture.HOST_ROUTE,
                                  'model': 'unit-model', 'api_key_env': 'PI_API_KEY', 'context_window': 32768, 'max_tokens': 4096})
        os.environ['PI_LAB_SESSION'] = 'pl-unit'
        message, remedy, confirm = self.stop()
        self.assertNotIn('<REDACTED>', message + remedy)
        self.assertIn('unit-model', message)
        self.assertIn('env status --session pl-unit --no-check', remedy)
        self.assertIn('env confirm --session pl-unit', confirm)
        # The command that the remedy names prints the endpoint, and contacts nothing.
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(lab_env, 'http_json', side_effect=AssertionError('a server was contacted')):
            self.assertEqual(lab.cli(['env', 'status', '--session', 'pl-unit', '--no-check']), 11)
        self.assertEqual(json.loads(out.getvalue())['environment']['base_url'], quickstart_fixture.BASE)

    def test_the_json_failure_object_agrees_too(self):
        host = quickstart_fixture.ConfirmationTests.refuse_every_side_effect(self)
        code, out, err = self.quickstart('--base-url', quickstart_fixture.BASE, '--format', 'json', patches=host)
        self.assertEqual(code, 11, err)
        record = json.loads(err.splitlines()[-1])
        self.assertNotIn('<REDACTED>', record['message'] + record['remedy'])
        self.assertIn(quickstart_fixture.BASE, record['confirm_command'])


# --- the usage-error remedy fits the command -----------------------------------------------------------------------------------

class UsageRemedies(unittest.TestCase):
    def test_a_command_line_that_is_refused_names_the_help_of_its_own_command(self):
        for words in (('run',), ('delegate',), ('quickstart',), ('experiment-prepare',), ('runs', 'list'), ('env', 'save'),
                      ('secrets', 'set'), ('report',)):
            with self.subTest(command=' '.join(words)):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(lab.OUTPUT):
                    with self.assertRaises(SystemExit):
                        lab.cli([*words, '--format', 'json', '--no-such-option'])
                record = json.loads(err.getvalue().splitlines()[0])
                self.assertEqual(record['reason'], 'invalid-arguments')
                self.assertIn(' '.join(words) + ' --help', record['remedy'])
                for other in ('--project', '--plan', '--compiled-plan'):
                    self.assertNotIn(other, record['remedy'], 'a remedy for one command names the options of another')

    def test_a_run_that_lacks_its_options_names_its_own_help(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(lab.OUTPUT):
            code = lab.cli(['run', '--project', str(TESTS)])
        self.assertEqual(code, 2)
        remedy = next(line for line in err.getvalue().splitlines() if line.startswith('Remedy: '))
        self.assertIn('run --help', remedy)


# --- the defaults remedy points to commands that work -----------------------------------------------------------------------

class DefaultsRemedy(unittest.TestCase):
    def test_the_command_that_the_remedy_names_works_while_the_file_is_damaged_and_defaults_show_does_not(self):
        world = World(self)
        (world.config / 'defaults.json').write_text('{not json')
        shown = world.run('defaults', 'show')
        self.assertEqual((shown.code, shown.exit), ('invalid-defaults', 2), shown.err)
        for word in ('PI_LAB_NO_DEFAULTS=1', 'doctor'):
            self.assertIn(word, shown.remedy)
        self.assertIn('stops at the same refusal', shown.remedy)
        without = world.run('defaults', 'show', extra={'PI_LAB_NO_DEFAULTS': '1'})
        self.assertEqual(without.exit, 0, without.err)
        doctor = world.run('doctor', '--skip-network', '--endpoint', world.endpoint)
        self.assertIn('defaults', {item['check'] for item in doctor.document()['checks'] if item['status'] == 'fail'})
        self.assertGreater(len(doctor.document()['checks']), 3, 'doctor goes on after the refusal')


# --- `secrets clear` and `env clear` -----------------------------------------------------------------------------------------

class ClearRefusals(unittest.TestCase):
    def test_secrets_clear_reports_what_it_did_and_nothing_else(self):
        world = World(self)
        key = world.key()
        cleared = world.run('secrets', 'clear', 'FIXTURE_ENDPOINT_API_KEY')
        self.assertEqual((cleared.exit, cleared.document()), (0, {'cleared': 'FIXTURE_ENDPOINT_API_KEY', 'removed': True}))
        self.assertFalse(key.exists())
        absent = world.run('secrets', 'clear', 'FIXTURE_ENDPOINT_API_KEY')
        self.assertEqual((absent.exit, absent.document()['removed']), (0, False), 'nothing there: nothing removed, and no error')
        nowhere = world.run('secrets', 'clear', 'FIXTURE_ENDPOINT_API_KEY', extra={'PI_LAB_SECRETS_DIR': str(world.top / 'no-store')})
        self.assertEqual((nowhere.exit, nowhere.document()['removed']), (0, False))

    @NOT_ROOT
    def test_secrets_clear_with_a_store_that_cannot_be_reached_refuses_and_removes_nothing(self):
        for name, mode, word in (('unreadable', 0, 'cannot be read'), ('without the write bit', 0o500, 'cannot be changed')):
            with self.subTest(store=name):
                world = World(self)
                key = world.key()
                world.lock(world.store, mode)
                result = world.run('secrets', 'clear', 'FIXTURE_ENDPOINT_API_KEY')
                self.assertEqual(result.code, 'secret-store-insecure', result.err)
                self.assertNotEqual(result.exit, 0)
                self.assertIn(word, result.message)
                self.assertIn('chmod', result.remedy)
                self.assertNotIn('removed', result.out, 'nothing is reported, least of all as removed')
                os.chmod(world.store, 0o700)
                self.assertEqual(key.read_text(), KEY, 'the key is still stored')

    def test_env_clear_reports_what_it_did_and_nothing_else(self):
        world = World(self)
        save = ['env', 'save', '--base-url', ENDPOINT['base_url'], '--model', 'fixture-model', '--context-window', '8192',
                '--max-tokens', '1024', '--api-key-env', 'FIXTURE_ENDPOINT_API_KEY', '--no-verify']
        self.assertEqual(world.run(*save).exit, 0)
        cleared = world.run('env', 'clear')
        self.assertEqual((cleared.exit, cleared.document()['cleared']), (0, True))
        self.assertEqual(list(world.config.iterdir()), [])
        again = world.run('env', 'clear')
        self.assertEqual((again.exit, again.document()['cleared']), (0, False))

    @NOT_ROOT
    def test_env_clear_with_a_saved_environment_that_cannot_be_reached_refuses_and_removes_nothing(self):
        for name, mode in (('unreadable', 0), ('without the write bit', 0o500)):
            with self.subTest(folder=name):
                world = World(self)
                self.assertEqual(world.run('env', 'save', '--base-url', ENDPOINT['base_url'], '--model', 'fixture-model',
                                           '--context-window', '8192', '--max-tokens', '1024', '--api-key-env',
                                           'FIXTURE_ENDPOINT_API_KEY', '--no-verify').exit, 0)
                before = sorted(path.name for path in world.config.iterdir())
                world.lock(world.config, mode)
                result = world.run('env', 'clear')
                document = result.document()
                self.assertEqual(result.exit, lab_env.EXIT_BROKEN, result.out)
                self.assertEqual(document['reason'], 'environment-corrupt')
                self.assertNotIn('cleared', document)
                self.assertIn('chmod u+rwx', document['next'])
                os.chmod(world.config, 0o700)
                self.assertEqual(sorted(path.name for path in world.config.iterdir()), before, 'the saved environment is still there')


# --- an older Python raises where 3.14 answers False -----------------------------------------------------------------------------

def strict_exists(self, *, follow_symlinks=True):
    """Path.exists() of Python before 3.14: only 'not there' is False; a permission error is raised."""
    try:
        os.stat(self) if follow_symlinks else os.lstat(self)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


@NOT_ROOT
class OlderPythonSemantics(unittest.TestCase):
    """The rows above run on the Python of the test run, and in the Linux container on 3.13. This runs the unreachable
    cases in this process with the older Path.exists(), so that the code is also proven on 3.14."""

    def setUp(self):
        self.world = World(self)
        patcher = mock.patch.object(pathlib.Path, 'exists', strict_exists)
        patcher.start()
        self.addCleanup(patcher.stop)
        environ = mock.patch.dict(os.environ, {key: value for key, value in self.world.environment.items() if key.startswith('PI_LAB_')})
        environ.start()
        self.addCleanup(environ.stop)

    def test_a_saved_environment_folder_that_cannot_be_reached_is_an_error_not_a_crash(self):
        self.world.lock(self.world.config)
        with self.assertRaises(lab_env.EnvError) as caught:
            lab_env.load_saved()
        self.assertEqual(caught.exception.reason, 'environment-corrupt')
        with self.assertRaises(lab_env.EnvError):
            lab_env.clear_environment()
        report = lab_env.evaluate('fixture', check=False)
        self.assertEqual((report['state'], report['reason']), ('broken', 'environment-corrupt'))

    def test_a_store_that_cannot_be_reached_is_an_error_not_a_crash(self):
        self.world.key()
        self.world.lock(self.world.store)
        with self.assertRaises(secret_store.SecretError):
            secret_store.delete_secret('FIXTURE_ENDPOINT_API_KEY', self.world.store)
        self.assertFalse(secret_store.status('FIXTURE_ENDPOINT_API_KEY', self.world.store)['store_ok'])


if __name__ == '__main__':
    unittest.main()
