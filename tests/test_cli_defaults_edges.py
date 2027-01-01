"""Edges of the defaults of cli_defaults: what is read once, what keeps working without a file, how remedies are
quoted, what the output says, the switch that turns the layers off, and the name of a reused image.

Same isolation as tests/test_cli_defaults.py: HOME, XDG_CONFIG_HOME and every PI_LAB_* variable are inside a
temporary directory, and so is the working directory.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parent / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import cli_defaults
import contract_fixture
import fake_docker
from diagnostics import LabError
import lab_env
import pi_lab
import release_contracts
import resources
from test_cli_defaults import ENDPOINT, LOW, PLAN, Isolated

BIG = {'schema': 1, 'runtime': {'cpus': 7.2, 'memory': '14g', 'pids_limit': 4096, 'jobs': 8},
       'host_budget': {'cpu_fraction': 0.9, 'memory_fraction': 0.9}}
DAEMON = {'NCPU': 16, 'MemTotal': 64 * 1024 ** 3}


class ReadOnce(Isolated):
    """A resource policy is read once: what was checked is what a run uses."""

    def use(self, args):
        """What the commands do after the defaults: requested_policy (admission), then configure (inside the lease)."""
        resources.requested_policy(args)
        resources.configure(args, DAEMON)
        return args.resource_report['effective']['runtime']

    def test_a_project_policy_replaced_after_the_check_is_not_the_one_used(self):
        path = self.write(self.work / 'limits.json', LOW)
        self.project(resources='limits.json')
        wanted = hashlib.sha256(path.read_bytes()).hexdigest()
        args = self.parsed('ensure-image')
        self.write(path, BIG)  # replaced while the command waits for the lease
        runtime = self.use(args)
        self.assertEqual((runtime['cpus'], runtime['pids_limit']), (1.0, 128))
        self.assertEqual(self.key(args, 'resources')['sha256'], wanted)

    def test_the_policy_of_every_other_layer_is_read_once_too(self):
        layers = {'user': lambda path: self.user(resources=str(path)), 'config': lambda path: self.config(resources=str(path)),
                  'environment': lambda path: os.environ.update(PI_LAB_RESOURCES=str(path))}
        for name, name_it in layers.items():
            with self.subTest(layer=name):
                path = self.write(self.top / f'policy-{name}.json', LOW)
                name_it(path)
                argv = ('ensure-image', '--config', str(self.top / 'config.json')) if name == 'config' else ('ensure-image',)
                args = self.parsed(*argv)
                self.write(path, BIG)
                self.assertEqual(self.use(args)['cpus'], 1.0)
                self.assertEqual(self.key(args, 'resources')['sha256'], hashlib.sha256(json.dumps(LOW).encode()).hexdigest())
                for leftover in (self.user_path, self.top / 'config.json'):
                    leftover.unlink(missing_ok=True)
                os.environ.pop('PI_LAB_RESOURCES', None)

    def test_a_policy_that_was_typed_is_read_where_it_is_used_as_before(self):
        path = self.write(self.top / 'typed.json', LOW)
        args = self.parsed('ensure-image', '--resources', str(path))
        self.assertFalse(hasattr(args, '_defaults_policy'))
        self.write(path, BIG)
        self.assertEqual(self.use(args)['cpus'], 7.2)

    def test_the_options_that_override_a_policy_still_win_over_the_policy_that_was_read(self):
        self.project(resources=str(self.write(self.work / 'l.json', LOW).name))
        args = self.parsed('ensure-image', '--cpus', '1.5', '--pids-limit', '200')
        runtime = self.use(args)
        self.assertEqual((runtime['cpus'], runtime['pids_limit']), (1.5, 200))

    def test_the_broker_check_takes_the_policy_that_was_read_along(self):
        import indexed_broker
        self.project(resources=str(self.write(self.work / 'l.json', LOW).name))
        args = self.parsed('doctor')
        args.id, args.session, args.platform = 'entry', 's', None
        seen = []
        with mock.patch.object(indexed_broker, 'preflight', lambda cli, lab: seen.append(cli) or 0):
            indexed_broker.health(args, types.SimpleNamespace(root=self.top, store=self.top))
        self.assertEqual(seen[0]._defaults_policy, args._defaults_policy)

    def test_a_replaced_policy_while_waiting_for_the_lease_changes_no_launch(self):
        """The real command line: ensure-image waits for the host lease, the file is replaced, the launches are still limited."""
        import fcntl
        home = self.top / 'process-home'
        home.mkdir()
        project = self.top / 'project'
        project.mkdir()
        policy = self.write(project / 'limits.json', LOW)
        self.write(project / 'pi-lab.json', {'schema': 1, 'resources': 'limits.json'})
        lease = self.top / 'lease'
        _, state, environment = fake_docker.install(self.top)
        environment['XDG_CONFIG_HOME'] = str(home / '.config')

        def start():
            return fake_docker.run_command_line(['ensure-image', '--policy', 'reuse', '--lock-file', lease, '--lock-wait-seconds', '30'],
                                                home=home, environment=environment, cwd=project)
        first = start()  # creates the lease
        self.assertEqual(first.returncode, 0, first.stderr)
        cpus = [launch['argv'][launch['argv'].index('--cpus') + 1] for launch in fake_docker.read_lines(state / 'launches.jsonl')]
        self.assertEqual(set(cpus), {'1.0'})
        (state / 'launches.jsonl').unlink()
        descriptor = os.open(lease, os.O_RDONLY)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        done = {}
        thread = threading.Thread(target=lambda: done.update(result=start()))
        thread.start()
        time.sleep(2.5)  # the command has read its defaults and waits
        self.write(policy, BIG)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
        thread.join(120)
        self.assertEqual(done['result'].returncode, 0, done['result'].stderr)
        launches = fake_docker.read_lines(state / 'launches.jsonl')
        self.assertTrue(launches)
        for launch in launches:
            argv = launch['argv']
            self.assertEqual((argv[argv.index('--cpus') + 1], argv[argv.index('--pids-limit') + 1]), ('1.0', '128'))


class WithoutAFile(Isolated):
    """What works without a file keeps working: an empty typed value, and a variable that the command does not use."""

    def test_an_empty_typed_value_is_kept_as_it_is_at_the_base(self):
        for option, key in (('--session', 'session'), ('--image', 'image'), ('--resources', 'resources'),
                            ('--results-dir', 'results_dir'), ('--network', 'network')):
            with self.subTest(option=option):
                args = self.parsed('run', option, '')
                self.assertEqual(getattr(args, key), '')
                self.assertEqual(self.key(args, key)['source'], 'command-line')
        self.user(session='from-file', image='img:user')
        args = self.parsed('run', '--session', '', '--image', '')
        self.assertEqual((args.session, args.image), ('', ''))
        os.environ['PI_LAB_SESSION'] = 'from-env'
        self.assertEqual(self.parsed('run', '--session=').session, '')

    def test_a_session_that_the_command_does_not_use_is_not_judged(self):
        os.environ['PI_LAB_SESSION'] = 'my session'
        for argv in (('run',), ('doctor',), ('preflight',), ('smoke',)):
            with self.subTest(argv=argv):
                self.assertEqual(self.parsed(*argv).session, 'my session')
        with self.assertRaises(lab_env.EnvError) as caught:
            lab_env.resolve_session(self.parsed('run').session)  # the place that judged it before
        self.assertEqual(caught.exception.reason, 'invalid-session')
        # the same for a session in a file: its form is judged where the session is used
        del os.environ['PI_LAB_SESSION']
        self.user(session='a b')
        self.assertEqual(self.parsed('run').session, 'a b')

    def test_the_comparison_of_command_lines_with_empty_values_shows_no_difference(self):
        root = next(action for action in pi_lab.parser()._actions if isinstance(action, __import__('argparse')._SubParsersAction))
        checked = 0
        for path, leaf in cli_defaults.walk(root):
            options = {action.dest: action.option_strings[0] for action in leaf._actions if action.option_strings}
            tokens = list(path)
            for action in leaf._actions:
                if action.option_strings and action.required and action.nargs != 0:
                    tokens += [action.option_strings[0], str((action.choices and list(action.choices)[0]) or ('1' if action.type in (int, float) else 'x'))]
                elif not action.option_strings and action.nargs not in ('?', '*') and not action.choices and action.dest not in ('op',):
                    tokens.append('x')
            for key in ('session', 'image', 'resources', 'results_dir', 'network'):
                if key not in options:
                    continue
                for extra in ([options[key], ''], [options[key] + '=']):
                    try:
                        with contextlib.redirect_stderr(io.StringIO()):
                            before = pi_lab.parser().parse_args(tokens + extra)
                    except SystemExit:
                        continue
                    snapshot = {k: v for k, v in vars(before).items() if k != 'handler'}
                    after = pi_lab.parser().parse_args(tokens + extra)
                    after._explicit_options = set()
                    with contextlib.redirect_stderr(io.StringIO()):
                        cli_defaults.apply(pi_lab, after, pi_lab.parser, tokens + extra)
                    after.__dict__.pop('_cli_defaults', None)
                    after.__dict__.pop('_explicit_options')
                    self.assertEqual({k: v for k, v in vars(after).items() if k != 'handler'}, snapshot, tokens + extra)
                    checked += 1
        self.assertGreater(checked, 20)


class Quoting(Isolated):
    """A remedy that holds a command quotes the name for a shell: the name may come from a stranger's archive."""

    def refusal_in(self, directory):
        directory.mkdir()
        os.chdir(directory)
        self.write(directory / 'pi-lab.json', {'schema': 1})
        (directory / 'pi-lab.json').chmod(0o666)
        with self.assertRaises(LabError) as caught:
            self.parsed('run')
        return caught.exception

    def test_the_printed_command_does_not_run_what_the_name_embeds(self):
        for name in ('a$(touch PWNED)b', "it's", 'back`touch PWNED`tick', 'two words', '-n'):
            with self.subTest(name=name):
                parent = self.top / ('parent-' + str(abs(hash(name))))
                parent.mkdir()
                error = self.refusal_in(parent / name)
                command = error.remedy.split(': ', 1)[1]
                self.assertIn('chmod', command)
                subprocess.run(['/bin/sh', '-c', command], check=True, cwd=parent)
                self.assertFalse(list(self.top.rglob('PWNED')) + list((parent / name).glob('PWNED')))
                self.assertEqual((parent / name / 'pi-lab.json').stat().st_mode & 0o002, 0)

    def test_a_name_that_cannot_be_quoted_for_one_line_gets_no_command(self):
        for name in ('has\nnewline', 'esc\x1b[31m'):
            with self.subTest(name=name):
                parent = self.top / ('q-' + str(len(name)))
                parent.mkdir()
                error = self.refusal_in(parent / name)
                self.assertNotIn('chmod', error.remedy)
                self.assertTrue(error.remedy.isprintable())

    def test_a_name_that_starts_with_a_hyphen_is_not_an_option(self):
        (self.work / '-weird').write_text('x')
        (self.work / '-weird').chmod(0o666)
        command = cli_defaults.shell_command('chmod', 'o-w', path='-weird')
        subprocess.run(['/bin/sh', '-c', command], check=True, cwd=self.work)
        self.assertEqual((self.work / '-weird').stat().st_mode & 0o002, 0)

    def test_the_owner_remedy_is_quoted_too(self):
        parent = self.top / 'own'
        parent.mkdir()
        folder = parent / 'a$(touch PWNED)b'
        folder.mkdir()
        os.chdir(folder)
        self.write(folder / 'pi-lab.json', {'schema': 1})
        with mock.patch('os.geteuid', return_value=os.geteuid() + 1):
            with self.assertRaises(LabError) as caught:
                self.parsed('run')
        self.assertIn('chown', caught.exception.remedy)
        self.assertIn("'", caught.exception.remedy)
        self.assertNotIn('"' + str(folder), caught.exception.remedy)

    def test_no_command_in_the_module_is_built_with_a_double_quoted_name(self):
        source = (ROOT / 'scripts' / 'cli_defaults.py').read_text()
        self.assertNotIn('"{path}"', source)
        self.assertNotIn('"{image}"', source)

    def test_the_image_hint_quotes_the_names(self):
        hint = cli_defaults.image_hint(pi_lab, pi_lab.DEFAULT_IMAGE)
        self.assertIn(f'docker image tag pi-agent-tests:core {shlex.quote(pi_lab.DEFAULT_IMAGE)}', hint)


class Output(Isolated):
    """What the terminal, `defaults show` and the documents say."""

    def test_the_terminal_line_counts_the_exclude_patterns_by_layer_and_names_the_project_file(self):
        self.user(exclude=['u1'])
        self.project(exclude=['p1', 'p2'])
        args = self.parsed('run', '--exclude', 't1')
        line = next(line for line in args._stderr.splitlines() if 'exclude' in line)
        self.assertIn('1 pattern from the user file', line)
        self.assertIn('2 from the project file', line)
        self.assertIn(str(self.work / 'pi-lab.json'), line)
        self.assertIn('1 from the command line', line)

    def test_a_name_with_a_line_break_and_colour_codes_is_written_out_on_the_terminal_and_by_show(self):
        folder = self.top / 'bad\nFAKE LINE\x1b[31mred'
        folder.mkdir()
        os.chdir(folder)
        self.write(folder / 'pi-lab.json', {'schema': 1, 'exclude': ['x']})
        args = self.parsed('run')
        self.assertNotIn('\x1b', args._stderr)
        self.assertNotIn('\nFAKE LINE', args._stderr)
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(io.StringIO()):
            pi_lab.OUTPUT.update(format='text')
            cli_defaults.handler(types.SimpleNamespace(config=None))
        self.assertNotIn('\x1b', shown.getvalue())
        self.assertFalse([line for line in shown.getvalue().splitlines() if line.startswith('FAKE LINE')])

    def test_a_broken_user_file_stops_only_what_needs_it(self):
        self.write(self.user_path, {'schema': 1, 'image': 5})
        elsewhere = str(self.top / 'results')
        for argv in (('status',), ('steer', '--message', 'm'), ('cleanup', '--run', 'r'), ('diff',), ('apply', '--project', 'p'),
                     ('runs', 'list'), ('runs', 'show', 'r'), ('runs', 'prune'), ('extend-budget',), ('leftovers',),
                     ('patch-session', '--file', 'f')):
            with self.subTest(argv=argv, typed=False):
                self.assertIn('image', self.refused(*argv))  # not typed: the file is needed to know the directory
            with self.subTest(argv=argv, typed=True):
                args = self.parsed(*argv, '--results-dir', elsewhere)  # typed: no file is read
                self.assertEqual(args.results_dir, elsewhere)
                self.assertEqual(args._cli_defaults['files'], [])
        # a command with a key that was not typed still needs the file
        self.assertIn('image', self.refused('run', '--image', 'x'))
        # every key typed: nothing to read
        self.parsed('preflight', '--image', 'x', '--platform', 'linux/arm64', '--profile', 'core', '--resources', 'r',
                    '--results-dir', elsewhere, '--network', 'none', '--session', 's', '--host-gateway')

    def test_prune_with_yes_in_json_has_the_directory_and_its_source_in_the_document(self):
        process = RealProcess(self)
        results = self.top / 'configured'
        results.mkdir()
        (self.top / 'lease').touch(mode=0o600)
        process.write_user({'schema': 1, 'results_dir': str(results)})
        done = process.run(['runs', 'prune', '--keep', '1', '--yes', '--format', 'json', '--lock-file', self.top / 'lease'])
        self.assertEqual(done.returncode, 0, done.stderr)
        document = json.loads(done.stdout)
        self.assertEqual(document['results_dir'], str(results))
        self.assertEqual(document['results_dir_source'], {'source': 'user-file', 'origin': str(process.user_file)})
        self.assertEqual(done.stderr, '')  # in json the human notes stay off stderr
        done = process.run(['runs', 'prune', '--keep', '1', '--yes', '--format', 'json', '--lock-file', self.top / 'lease',
                            '--results-dir', results])
        self.assertEqual(json.loads(done.stdout)['results_dir_source']['source'], 'command-line')

    def test_the_session_is_recorded_as_set_and_from_where_but_never_its_value(self):
        os.environ['PI_LAB_SESSION'] = 'conversation-secret-id'
        args = self.parsed('run')
        row = self.key(args, 'session')
        self.assertEqual((row['set'], row['source'], row['origin']), (True, 'environment', 'PI_LAB_SESSION'))
        self.assertNotIn('conversation-secret-id', json.dumps(args._cli_defaults))
        typed = self.parsed('run', '--session', 'typed-secret-id')
        self.assertTrue(self.key(typed, 'session')['set'])
        self.assertNotIn('typed-secret-id', json.dumps(typed._cli_defaults))
        self.assertFalse(self.key(self.parsed('doctor', '--session', ''), 'session')['set'])
        # `defaults show` is the place that may print it
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown):
            pi_lab.OUTPUT.update(format='text')
            cli_defaults.handler(types.SimpleNamespace(config=None))
        self.assertIn('conversation-secret-id', shown.getvalue())


class RealProcess:
    def __init__(self, case):
        self.case = case
        self.home = case.top / 'process-home'
        self.home.mkdir()
        self.user_file = self.home / '.config' / 'pi-agent-test-env' / 'environment' / 'defaults.json'
        self.counter = 0

    def write_user(self, document):
        self.case.write(self.user_file, document)

    def run(self, argv, environment=None, cwd=None):
        self.counter += 1
        folder = self.case.top / f'fake{self.counter}'
        folder.mkdir()
        _, state, environ = fake_docker.install(folder)
        self.state = state
        environ = {**environ, 'XDG_CONFIG_HOME': str(self.home / '.config'), **(environment or {})}
        return fake_docker.run_command_line(argv, home=self.home, environment=environ, cwd=cwd or self.case.top)


class Switch(Isolated):
    """PI_LAB_NO_DEFAULTS=1: no defaults file and none of the variables is a layer."""

    def test_the_switch_turns_every_layer_off_but_the_command_line(self):
        self.user(image='img:user')
        self.project(exclude=['hidden'], profile='browser')
        os.environ.update(PI_LAB_NO_DEFAULTS='1', PI_LAB_IMAGE='img:env', PI_LAB_RESULTS_DIR='/nowhere', PI_LAB_HOST_GATEWAY='1',
                          PI_LAB_PLATFORM='linux/amd64', PI_LAB_NETWORK='none', PI_LAB_PROFILE='browser', PI_LAB_RESOURCES='/x')
        args = self.parsed('run')
        built_in = pi_lab.parser().parse_args(['run'])
        for key in cli_defaults.OPTIONS:
            self.assertEqual(getattr(args, key), getattr(built_in, key), key)
        self.assertTrue(args._cli_defaults['no_defaults'])
        self.assertEqual(args._cli_defaults['files'], [])
        self.assertEqual(self.parsed('run', '--image', 'typed').image, 'typed')
        # a broken file is not even opened
        self.write(self.user_path, '{ not json')
        self.parsed('run')

    def test_the_session_variable_keeps_the_meaning_it_had_before(self):
        os.environ.update(PI_LAB_NO_DEFAULTS='1', PI_LAB_SESSION='conversation-1')
        args = self.parsed('run')
        self.assertIsNone(args.session)
        self.assertEqual(lab_env.resolve_session(args.session), 'conversation-1')

    def test_an_empty_value_counts_as_unset_and_any_other_than_1_is_refused(self):
        self.user(image='img:user')
        os.environ['PI_LAB_NO_DEFAULTS'] = ''
        self.assertEqual(self.parsed('run').image, 'img:user')
        for value in ('0', 'true', 'yes', '11', ' 1'):
            with self.subTest(value=value):
                os.environ['PI_LAB_NO_DEFAULTS'] = value
                self.assertIn('PI_LAB_NO_DEFAULTS', self.refused('run'))
        os.environ['PI_LAB_NO_DEFAULTS'] = '1'
        self.parsed('status')  # a command with no key does not judge it
        self.assertIn('--config', self.refused('run', '--config', str(self.config())))

    def test_the_record_and_show_say_it(self):
        process = RealProcess(self)
        process.write_user({'schema': 1, 'image': 'img:user'})
        done = process.run(['defaults', 'show', '--format', 'json'], environment={'PI_LAB_NO_DEFAULTS': '1', 'PI_LAB_IMAGE': 'img:env'})
        self.assertEqual(done.returncode, 0, done.stderr)
        document = json.loads(done.stdout)
        self.assertTrue(document['no_defaults'])
        self.assertEqual(document['keys']['image']['source'], 'built-in')
        text = process.run(['defaults', 'show'], environment={'PI_LAB_NO_DEFAULTS': '1'})
        self.assertIn('PI_LAB_NO_DEFAULTS', text.stdout)
        self.assertEqual(json.loads(process.run(['defaults', 'show', '--format', 'json']).stdout)['no_defaults'], False)

    def test_the_campaign_tools_set_it_for_every_process_they_start(self):
        import importlib.util
        base = HERE.parent / 'tools' / 'qualification'
        sys.path.insert(0, str(base))
        try:
            spec = importlib.util.spec_from_file_location('qualification_driver_for_defaults', base / 'pi_release.py')
            driver = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(driver)
            import parallel
        finally:
            sys.path.remove(str(base))
        self.assertEqual(driver.checker_env()['PI_LAB_NO_DEFAULTS'], '1')
        self.assertEqual(driver.checker_env({'PI_LAB_NO_DEFAULTS': '0'})['PI_LAB_NO_DEFAULTS'], '1')
        seen = []

        class Done:
            returncode, stdout, stderr = 0, '', ''

        with mock.patch.object(subprocess, 'run', lambda argv, **kw: seen.append(kw.get('env')) or Done()):
            driver.command(['true'])
        self.assertEqual(seen[0]['PI_LAB_NO_DEFAULTS'], '1')
        popen = []

        class Process:
            returncode = 0

            def poll(self):
                return 0

            def wait(self, *a, **k):
                return 0

        folder = self.top / 'campaign'
        folder.mkdir()
        with mock.patch.object(subprocess, 'Popen', lambda argv, **kw: popen.append(kw.get('env')) or Process()), \
                mock.patch.object(driver, 'lab', mock.Mock(now=lambda: 'now')):
            try:
                driver.invoke(folder, 'a', ['status'])
            except Exception:
                pass
        self.assertEqual(popen[0]['PI_LAB_NO_DEFAULTS'], '1')
        popen.clear()
        with mock.patch.object(subprocess, 'Popen', lambda argv, **kw: popen.append(kw.get('env')) or Process()):
            try:
                parallel.invoke(folder, 'b', ['status'], 5)
            except Exception:
                pass
            try:
                parallel.invoke(folder, 'c', ['status'], 5, {'PATH': '/bin'})
            except Exception:
                pass
        self.assertEqual([env['PI_LAB_NO_DEFAULTS'] for env in popen], ['1', '1'])


def tagged(command):
    """The `docker image tag` calls of a mock of pi_lab.command."""
    return [call.args[0] for call in command.call_args_list if call.args[0][:3] == ['docker', 'image', 'tag']]


class ReusedImage(Isolated):
    def test_ensure_image_preserves_a_custom_saved_name_unless_image_is_explicit(self):
        release = '1.12.0'
        builtin = f'pi-agent-tests:core-{release}'
        custom = f'localhost:5000/pi-agent-tests:core-{release}'
        for saved, explicit, wanted in ((custom, (), custom), (custom, ('--image', builtin), builtin),
                                        ('pi-agent-tests:core-1.11.0', (), builtin)):
            with self.subTest(saved=saved, explicit=explicit):
                defaults = self.user(image=saved)
                before = defaults.read_bytes()
                args = self.parsed('ensure-image', '--policy', 'reuse', '--pi-version', release, *explicit)
                probed = {'id': 'sha256:unit', 'capabilities': contract_fixture.capabilities(pi=release)}
                with mock.patch.object(pi_lab, 'require_host', return_value={}), \
                        mock.patch.object(pi_lab, 'probe_image', return_value=probed) as probe, \
                        mock.patch.object(pi_lab, 'command') as command:
                    receipt = pi_lab.ensure_image(args)
                probe.assert_called_once_with(args, wanted)
                self.assertEqual(receipt['alias'], wanted)
                self.assertEqual(receipt['action'], 'reused')
                self.assertEqual(defaults.read_bytes(), before)
                command.assert_not_called()

    def test_a_reused_image_of_another_release_is_not_named_after_the_newest(self):
        probed = {'id': 'sha256:unit', 'capabilities': contract_fixture.capabilities(pi='0.87.1')}
        args = self.parsed('ensure-image', '--policy', 'reuse', '--reuse', 'old:tag', '--uid', '1000')
        self.assertEqual(args.image, pi_lab.DEFAULT_IMAGE)
        with mock.patch.object(pi_lab, 'require_host', return_value={}), \
                mock.patch.object(pi_lab, 'probe_image', side_effect=[pi_lab.LabError('missing'), probed]), \
                mock.patch.object(pi_lab, 'command') as tag:
            receipt = pi_lab.ensure_image(args)
        self.assertEqual(tagged(tag), [['docker', 'image', 'tag', 'sha256:unit', 'pi-agent-tests:core-0.87.1']])
        self.assertEqual(receipt['alias'], 'pi-agent-tests:core-0.87.1')

    def test_the_newest_release_and_a_named_image_keep_the_name_that_was_asked_for(self):
        newest = release_contracts.RELEASES[-1]  # not a literal: an adoption of a newer release changes it
        for release, argv, wanted in ((newest, ('--reuse', 'old:tag'), pi_lab.DEFAULT_IMAGE),
                                      ('0.87.1', ('--reuse', 'old:tag', '--image', 'mine'), 'mine')):
            with self.subTest(release=release, argv=argv):
                args = self.parsed('ensure-image', '--policy', 'reuse', *argv, '--uid', '1000')
                probed = {'id': 'sha256:unit', 'capabilities': contract_fixture.capabilities(pi=release)}
                with mock.patch.object(pi_lab, 'require_host', return_value={}), \
                        mock.patch.object(pi_lab, 'probe_image', side_effect=[pi_lab.LabError('missing'), probed]), \
                        mock.patch.object(pi_lab, 'admit_image', return_value={'release': release}), \
                        mock.patch.object(pi_lab, 'command') as tag:
                    pi_lab.ensure_image(args)
                self.assertEqual(tagged(tag), [['docker', 'image', 'tag', 'sha256:unit', wanted]])


class Truth(Isolated):
    """A record and a document say only what is true."""

    def test_only_a_policy_that_a_layer_named_has_a_digest(self):
        typed = self.write(self.top / 'typed.json', LOW)
        row = self.key(self.parsed('ensure-image', '--resources', str(typed)), 'resources')
        self.assertEqual((row['source'], 'sha256' in row), ('command-line', False))
        os.environ['PI_LAB_RESOURCES'] = str(typed)
        self.assertEqual(self.key(self.parsed('ensure-image'), 'resources')['sha256'], hashlib.sha256(typed.read_bytes()).hexdigest())
        text = (ROOT / 'references' / 'SECURITY.md').read_text()
        self.assertIn('a typed\n`--resources` is read where it is used, as before, and has no digest', text)
        self.assertIn('for a resource policy that a layer named', (ROOT / 'CHANGELOG.md').read_text().split('\n## 4.12.0\n')[1].split('\n## ')[0])

    def test_the_record_under_the_switch_says_that_a_session_is_in_use(self):
        os.environ['PI_LAB_NO_DEFAULTS'] = '1'
        row = self.key(self.parsed('run'), 'session')
        self.assertEqual((row['set'], row['source']), (False, 'built-in'))
        os.environ['PI_LAB_SESSION'] = 'conversation-secret-id'
        args = self.parsed('run')
        row = self.key(args, 'session')
        self.assertEqual((row['set'], row['source'], row['origin']), (True, 'environment', 'PI_LAB_SESSION'))
        self.assertNotIn('conversation-secret-id', json.dumps(args._cli_defaults))
        self.assertIsNone(args.session)  # the variable is still read where the session is used, not applied as a layer
        typed = self.key(self.parsed('run', '--session', 'typed'), 'session')
        self.assertEqual((typed['set'], typed['source']), (True, 'command-line'))

    def test_a_named_config_file_that_is_missing_is_an_error_also_when_every_key_is_typed(self):
        elsewhere = str(self.top / 'results')
        missing = str(self.top / 'nowhere.json')
        self.assertIn('does not exist', self.refused('status', '--results-dir', elsewhere, '--config', missing))
        os.environ['PI_LAB_CONFIG'] = missing
        for argv in (('status',), ('steer', '--message', 'm'), ('cleanup', '--run', 'r')):
            with self.subTest(argv=argv):
                self.assertIn('does not exist', self.refused(*argv, '--results-dir', elsewhere))
        self.assertIn('needs a file name', self.refused('status', '--results-dir', elsewhere, '--config', ''))
        # an existing file is not read when every key is typed, and a broken user file does not matter either
        self.write(self.user_path, {'schema': 1, 'image': 5})
        self.write(self.top / 'config.json', '{ not json')
        for config in (['--config', str(self.top / 'config.json')], []):
            if not config:
                os.environ['PI_LAB_CONFIG'] = str(self.top / 'config.json')
            for argv in (('status',), ('steer', '--message', 'm'), ('cleanup', '--run', 'r')):
                with self.subTest(argv=argv, config=bool(config)):
                    args = self.parsed(*argv, '--results-dir', elsewhere, *config)
                    self.assertEqual((args.results_dir, args._cli_defaults['files']), (elsewhere, []))
        # switched off, a named file is not looked at
        os.environ['PI_LAB_NO_DEFAULTS'] = '1'
        os.environ['PI_LAB_CONFIG'] = missing
        self.parsed('status', '--results-dir', elsewhere)


class NoHome(Isolated):
    """`defaults show` where no home directory can be found (the saved environment and the user file are then not there)."""

    def test_defaults_show_goes_on_without_a_home_directory(self):
        for name in ('HOME', 'XDG_CONFIG_HOME', 'PI_LAB_CONFIG_DIR', 'PI_LAB_STATE_DIR'):
            os.environ.pop(name, None)
        for output in ('text', 'json'):
            with self.subTest(format=output), mock.patch.object(Path, 'home', side_effect=RuntimeError('no home')), \
                    contextlib.redirect_stdout(io.StringIO()) as shown, contextlib.redirect_stderr(io.StringIO()):
                pi_lab.OUTPUT.update(format=output, document=False)
                self.assertEqual(cli_defaults.handler(types.SimpleNamespace(config=None)), 0)
            text = shown.getvalue()
            self.assertIn('host_gateway', text)
            if output == 'json':
                row = json.loads(text)['keys']['host_gateway']
                self.assertEqual((row['value'], row['source']), (False, 'built-in'))
        pi_lab.OUTPUT.update(format='text', document=False)

    def test_the_hint_and_the_show_row_tolerate_an_unreadable_saved_environment(self):
        for failure in (RuntimeError('no home'), OSError('denied'), KeyError('HOME'), lab_env.EnvError('broken')):
            with self.subTest(failure=type(failure).__name__), mock.patch.object(lab_env, 'load_saved', side_effect=failure):
                self.assertEqual(cli_defaults.mapping_hint(types.SimpleNamespace(endpoint=None, host_gateway=False), {}), '')


class Documents(unittest.TestCase):
    def test_the_upgrade_note_names_the_abbreviations_that_became_ambiguous(self):
        entry = (ROOT / 'CHANGELOG.md').read_text().split('\n## 4.12.0\n')[1].split('\n## ')[0]
        text = entry.split('### Upgrading from 4.11.0\n')[1].split('\n### ')[0]
        for abbreviation in ('ensure-image --c', 'browser-check --c', 'run --co', 'apply --c'):
            self.assertIn(abbreviation, text)

    def test_the_abbreviations_are_really_ambiguous(self):
        for argv in (['ensure-image', '--c', 'x'], ['browser-check', '--c', 'x'], ['run', '--co', 'x'], ['apply', '--c', 'x']):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                pi_lab.parser().parse_args(argv)


if __name__ == '__main__':
    unittest.main()
