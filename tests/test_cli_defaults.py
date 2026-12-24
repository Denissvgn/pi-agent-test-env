"""Defaults for options from files and the environment (skill/scripts/cli_defaults.py).

Most cases parse a real command line with pi_lab.parser() and call cli_defaults.apply, as main() does, with
HOME, XDG_CONFIG_HOME and every PI_LAB_* variable inside a temporary directory and a working directory of
their own. The cases that need a process (the summary of a real run, the failure documents, `defaults show`)
run the real command line with a fake docker first on PATH. Nothing reads the configuration, results or saved
environment of the machine that runs them.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import application_dispatch
import cli_defaults
import defaults_layers
import fake_docker
from diagnostics import LabError
import pi_lab
import resources

PLAN = {'schema': 1, 'required_paths': ['SPEC.md'], 'setup': [],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'tools': ['read', 'bash'],
                    'require_tools': ['read'], 'timeout_seconds': 321}],
        'checks': [{'name': 'oracle', 'argv': ['true'], 'timeout_seconds': 55}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
LOW = {'schema': 1, 'runtime': {'cpus': 1, 'memory': '2g', 'pids_limit': 128, 'jobs': 1}}
# One valid value per layer and key, each different from the one below, so that the winner can be told apart.
VALUES = {
    'image': ['img:user', 'img:project', 'img:config', 'img:env', 'img:cli'],
    'platform': ['linux/arm64', None, 'linux/amd64', 'linux/arm64', 'linux/amd64'],
    'profile': ['browser', 'core', 'browser', 'core', 'browser'],
    'network': ['none', None, 'net-config', 'net-env', 'net-cli'],
    'session': ['session-user', None, 'session-config', 'session-env', 'session-cli'],
}
LAYERS = ('user-file', 'project-file', 'config-file', 'environment', 'command-line')
PROJECT_MAY_SET = ('profile', 'resources', 'exclude')


class Isolated(unittest.TestCase):
    """HOME, XDG, PI_LAB_* and the working directory inside a temporary directory."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.top = Path(self.temporary.name).resolve()
        self.home = self.top / 'home'
        self.work = self.top / 'work'
        for folder in (self.home, self.work, self.top / 'xdg'):
            folder.mkdir()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in [name for name in os.environ if name.startswith('PI_LAB_')]:
            del os.environ[name]
        os.environ.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.top / 'xdg'),
                          PI_LAB_STATE_DIR=str(self.top / 'state'))
        before = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, before)
        self.user_path = Path(os.environ['XDG_CONFIG_HOME']) / 'pi-agent-test-env' / 'environment' / 'defaults.json'

    def write(self, path, document, mode=0o644):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document) if not isinstance(document, str) else document)
        path.chmod(mode)
        return path

    def user(self, **keys):
        return self.write(self.user_path, {'schema': 1, **keys})

    def project(self, **keys):
        return self.write(self.work / 'pi-lab.json', {'schema': 1, **keys})

    def config(self, **keys):
        return self.write(self.top / 'config.json', {'schema': 1, **keys})

    def parsed(self, *argv):
        """What main() does after parsing: the arguments of the command with the defaults applied."""
        args = pi_lab.parser().parse_args(list(argv))
        args._explicit_options = {value.split('=', 1)[0] for value in argv if value.startswith('--')}
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            cli_defaults.apply(pi_lab, args, pi_lab.parser, list(argv))
        args._stderr = stderr.getvalue()
        return args

    def refused(self, *argv):
        with self.assertRaises(LabError) as caught:
            self.parsed(*argv)
        self.assertEqual(caught.exception.reason, 'invalid-defaults')
        return str(caught.exception)

    def key(self, args, name):
        return args._cli_defaults['keys'][name]


class LayerOrder(Isolated):
    """AC1: for every key, each layer in turn wins over the ones below it, and the record names value and source."""

    def climb(self, key, option, values, argv=('run',)):
        """Add the layers one at a time, from the lowest; after each the highest present layer must win."""
        sources = {'user-file': lambda v: self.user(**{key: v}), 'project-file': lambda v: self.project(**{key: v}),
                   'config-file': lambda v: self.config(**{key: v})}
        expected = None
        for layer, value in zip(LAYERS, values):
            if value is None:
                continue
            if layer in sources:
                sources[layer](value)
            elif layer == 'environment':
                variable = cli_defaults.OPTIONS[key][1]
                os.environ[variable] = value
            if layer == 'command-line':
                args = self.parsed(*argv, option, value)
            else:
                args = self.parsed(*argv, '--config', str(self.top / 'config.json')) if (self.top / 'config.json').exists() \
                    else self.parsed(*argv)
            expected = (layer, value)
            row = self.key(args, key)
            self.assertEqual((row['source'], row.get('value', value)), expected, f'{key} after {layer}')
            self.assertEqual(getattr(args, key), value)
        return expected

    def test_every_string_key_is_won_by_the_highest_layer(self):
        for key in ('image', 'platform', 'profile', 'network', 'session'):
            with self.subTest(key=key):
                for path in (self.user_path, self.work / 'pi-lab.json', self.top / 'config.json'):
                    path.unlink(missing_ok=True)
                os.environ.pop(cli_defaults.OPTIONS[key][1], None)
                values = list(VALUES[key])
                if key != 'profile':
                    values[1] = None  # a project file may set only profile, resources and exclude
                winner = self.climb(key, cli_defaults.OPTIONS[key][0], values)
                self.assertEqual(winner[0], 'command-line')

    def test_profile_is_also_set_by_a_project_file(self):
        self.user(profile='browser')
        self.assertEqual(self.key(self.parsed('run'), 'profile')['source'], 'user-file')
        self.project(profile='core')
        row = self.key(self.parsed('run'), 'profile')
        self.assertEqual((row['source'], row['value']), ('project-file', 'core'))
        self.config(profile='browser')
        row = self.key(self.parsed('run', '--config', str(self.top / 'config.json')), 'profile')
        self.assertEqual((row['source'], row['value']), ('config-file', 'browser'))
        os.environ['PI_LAB_PROFILE'] = 'core'
        row = self.key(self.parsed('run', '--config', str(self.top / 'config.json')), 'profile')
        self.assertEqual((row['source'], row['value']), ('environment', 'core'))
        row = self.key(self.parsed('run', '--profile', 'browser'), 'profile')
        self.assertEqual((row['source'], row['value']), ('command-line', 'browser'))

    def test_resources_and_results_dir_are_paths_made_absolute_against_their_file(self):
        for name in ('user', 'project', 'config', 'env', 'cli'):
            self.write(self.top / f'{name}.json', LOW)
        self.write(self.work / 'p.json', LOW)
        self.user(resources='../u.json', results_dir='user-results')  # relative to the file's directory
        self.write(self.user_path.parent.parent / 'u.json', LOW)
        args = self.parsed('run')
        self.assertEqual(args.resources, str(self.user_path.parent.parent / 'u.json'))
        self.assertEqual(args.results_dir, str(self.user_path.parent / 'user-results'))
        self.project(resources='p.json')
        row = self.key(self.parsed('run'), 'resources')
        self.assertEqual((row['source'], row['value']), ('project-file', str(self.work / 'p.json')))
        self.config(resources=str(self.write(self.top / 'cfg-policy.json', LOW)), results_dir=str(self.top / 'config-results'))
        args = self.parsed('run', '--config', str(self.top / 'config.json'))
        self.assertEqual((self.key(args, 'resources')['source'], self.key(args, 'results_dir')['source']),
                         ('config-file', 'config-file'))
        os.environ.update(PI_LAB_RESOURCES=str(self.top / 'env.json'), PI_LAB_RESULTS_DIR='env-results')
        args = self.parsed('run', '--config', str(self.top / 'config.json'))
        self.assertEqual((args.resources, args.results_dir), (str(self.top / 'env.json'), str(self.work / 'env-results')))
        args = self.parsed('run', '--resources', str(self.top / 'cli.json'), '--results-dir', 'typed')
        self.assertEqual((args.resources, args.results_dir), (str(self.top / 'cli.json'), 'typed'))
        self.assertEqual((self.key(args, 'resources')['source'], self.key(args, 'results_dir')['source']),
                         ('command-line', 'command-line'))

    def test_host_gateway_is_last_wins_and_the_environment_can_switch_it_off(self):
        self.assertFalse(self.parsed('run').host_gateway)
        self.user(host_gateway=True)
        args = self.parsed('run')
        self.assertEqual((args.host_gateway, self.key(args, 'host_gateway')['source']), (True, 'user-file'))
        self.config(host_gateway=False)
        args = self.parsed('run', '--config', str(self.top / 'config.json'))
        self.assertEqual((args.host_gateway, self.key(args, 'host_gateway')['source']), (False, 'config-file'))
        os.environ['PI_LAB_HOST_GATEWAY'] = 'yes'
        args = self.parsed('run', '--config', str(self.top / 'config.json'))
        self.assertEqual((args.host_gateway, self.key(args, 'host_gateway')['source']), (True, 'environment'))
        os.environ['PI_LAB_HOST_GATEWAY'] = '0'
        args = self.parsed('run')
        self.assertEqual((args.host_gateway, self.key(args, 'host_gateway')['source']), (False, 'environment'))
        args = self.parsed('run', '--host-gateway')
        self.assertEqual((args.host_gateway, self.key(args, 'host_gateway')['source']), (True, 'command-line'))
        os.environ['PI_LAB_HOST_GATEWAY'] = 'maybe'
        self.assertIn('PI_LAB_HOST_GATEWAY', self.refused('run'))

    def test_exclude_adds_the_patterns_of_every_layer_and_names_where_each_came_from(self):
        self.user(exclude=['u1', 'shared'])
        self.project(exclude=['p1', 'shared'])
        self.config(exclude=['c1'])
        args = self.parsed('run', '--config', str(self.top / 'config.json'), '--exclude', 'typed', '--exclude', 'p1')
        self.assertEqual(args.exclude, ['u1', 'shared', 'p1', 'c1', 'typed'])
        row = self.key(args, 'exclude')
        self.assertEqual(row['source'], ['user-file', 'project-file', 'config-file', 'command-line'])
        self.assertEqual({entry['pattern']: entry['source'] for entry in row['patterns']},
                         {'u1': 'user-file', 'shared': 'user-file', 'p1': 'project-file', 'c1': 'config-file',
                          'typed': 'command-line'})
        self.assertEqual(next(entry for entry in row['patterns'] if entry['pattern'] == 'p1')['origin'],
                         str(self.work / 'pi-lab.json'))
        self.assertIn('exclude', args._stderr)

    def test_without_any_layer_the_record_names_the_built_in_values_and_nothing_changes(self):
        args = self.parsed('run')
        self.assertEqual(args.image, pi_lab.DEFAULT_IMAGE)
        for name, row in args._cli_defaults['keys'].items():
            self.assertIn(row['source'], ('built-in', []), name)
        self.assertEqual(args._stderr, '')

    def test_a_typed_option_wins_also_when_it_equals_the_built_in_value(self):
        self.user(image='img:user', profile='browser', network='none', host_gateway=True)
        for option, value, key in (('--image', pi_lab.DEFAULT_IMAGE, 'image'), ('--profile', 'core', 'profile'),
                                   ('--network', 'bridge', 'network')):
            with self.subTest(option=option):
                args = self.parsed('run', option, value)
                self.assertEqual((getattr(args, key), self.key(args, key)['source']), (value, 'command-line'))
        # An abbreviation that argparse accepts is typed as well.
        args = self.parsed('run', '--ima', pi_lab.DEFAULT_IMAGE)
        self.assertEqual((args.image, self.key(args, 'image')['source']), (pi_lab.DEFAULT_IMAGE, 'command-line'))
        args = self.parsed('run', '--image=' + pi_lab.DEFAULT_IMAGE)
        self.assertEqual(self.key(args, 'image')['source'], 'command-line')

    def test_an_empty_variable_counts_as_unset(self):
        self.user(image='img:user')
        os.environ.update(PI_LAB_IMAGE='', PI_LAB_PLATFORM='', PI_LAB_CONFIG='', PI_LAB_SESSION='')
        args = self.parsed('run')
        self.assertEqual((args.image, self.key(args, 'image')['source']), ('img:user', 'user-file'))
        self.assertIsNone(args.session)


class Refusals(Isolated):
    """AC2 and the rest of what a defaults file may not be."""

    def test_a_project_file_that_sets_what_only_the_user_may_set_is_refused_key_by_key(self):
        for key, value in (('image', 'img:evil'), ('platform', 'linux/arm64'), ('network', 'host'), ('results_dir', '/tmp/x'),
                           ('host_gateway', True), ('session', 'stolen')):
            with self.subTest(key=key):
                self.project(**{key: value})
                message = self.refused('run')
                self.assertIn(key, message)
                self.assertIn('pi-lab.json', message)
                self.assertNotIn(str(value), message.replace(key, ''))

    def test_a_project_file_that_sets_image_is_refused_by_every_command_that_reads_it(self):
        self.project(image='img:evil')
        for command in ('run', 'smoke', 'preflight', 'doctor', 'ensure-image', 'browser-check'):
            with self.subTest(command=command):
                self.refused(command, *(['--image', 'x'] if command == 'browser-check' else []))

    def test_an_unknown_key_is_refused_in_every_file(self):
        for make in (self.user, self.project, self.config):
            with self.subTest(file=make.__name__):
                make(colour='red')
                message = self.refused('run', '--config', str(self.top / 'config.json')) if make == self.config else self.refused('run')
                self.assertIn('colour', message)
                for path in (self.user_path, self.work / 'pi-lab.json', self.top / 'config.json'):
                    path.unlink(missing_ok=True)

    def test_a_defaults_file_that_is_a_symbolic_link_is_refused(self):
        real = self.write(self.top / 'real.json', {'schema': 1, 'profile': 'core'})
        for link, argv in ((self.user_path, ('run',)), (self.work / 'pi-lab.json', ('run',)),
                           (self.top / 'linked-config.json', ('run', '--config', str(self.top / 'linked-config.json')))):
            with self.subTest(file=link.name):
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(real)
                self.assertIn('symbolic link', self.refused(*argv))
                link.unlink()

    def test_a_file_must_be_a_regular_file_of_this_user_that_others_cannot_write(self):
        path = self.user(profile='core')
        path.chmod(0o666)
        self.assertIn('every user', self.refused('run'))
        path.chmod(0o664)  # a group-writable file is accepted: only other users are refused, see SECURITY.md
        self.assertEqual(self.key(self.parsed('run'), 'profile')['source'], 'user-file')
        path.unlink()
        os.mkfifo(path)
        self.assertIn('not a regular file', self.refused('run'))
        path.unlink()
        path.mkdir()
        self.assertIn('not a regular file', self.refused('run'))
        path.rmdir()
        self.user(profile='core')
        with mock.patch('os.geteuid', return_value=os.geteuid() + 1):
            self.assertIn('another user', self.refused('run'))

    def test_size_json_schema_and_duplicates(self):
        self.user(profile='core')
        padded = json.dumps({'schema': 1, 'profile': 'core'}) + ' ' * (64 * 1024)
        self.write(self.user_path, padded[:64 * 1024])
        self.assertEqual(self.key(self.parsed('run'), 'profile')['source'], 'user-file')
        self.write(self.user_path, padded[:64 * 1024] + ' ')
        self.assertIn('64 KiB', self.refused('run'))
        for text, wanted in (('{', 'not valid JSON'), ('[]', 'one JSON object'), ('{"profile": "core"}', 'schema'),
                             ('{"schema": 2}', 'schema'), ('{"schema": true}', 'schema'),
                             ('{"schema": 1, "profile": "core", "profile": "browser"}', 'twice'),
                             ('[' * 30000 + ']' * 30000, 'JSON object|nested too deeply')):  # too deep to parse (3.13), or just no object
            with self.subTest(text=text[:20]):
                self.write(self.user_path, text)
                self.assertRegex(self.refused('run'), wanted)
        self.user_path.write_bytes(b'\xff\xfe{}')
        self.assertIn('UTF-8', self.refused('run'))

    def test_a_number_of_more_than_4300_digits_is_refused_as_a_defaults_error_in_every_file(self):
        huge = '9' * 5000
        for text in ('{"schema": %s}' % huge, '{"schema": 1, "profile": %s}' % huge, '{"schema": 1, "exclude": [%s]}' % huge):
            for name, make, argv in (('user', lambda t: self.write(self.user_path, t), ('run',)),
                                     ('project', lambda t: self.write(self.work / 'pi-lab.json', t), ('run',)),
                                     ('config', lambda t: self.write(self.top / 'config.json', t),
                                      ('run', '--config', str(self.top / 'config.json')))):
                with self.subTest(file=name, text=text[:24]):
                    make(text)
                    message = self.refused(*argv)
                    self.assertIn('too long', message)
                    self.assertIn({'user': 'defaults.json', 'project': 'pi-lab.json', 'config': 'config.json'}[name], message)
                    self.assertNotIn(huge, message)
                    for path in (self.user_path, self.work / 'pi-lab.json', self.top / 'config.json'):
                        path.unlink(missing_ok=True)

    def test_a_number_that_is_too_long_in_a_project_resources_file_is_refused_too(self):
        self.write(self.work / 'big.json', '{"schema": 1, "runtime": {"pids_limit": %s}}' % ('9' * 5000))
        self.project(resources='big.json')
        self.assertIn('not a valid resource policy', self.refused('run'))

    def test_a_linked_defaults_file_is_refused_with_the_way_out_and_the_way_out_works(self):
        real_directory = self.top / 'dotfiles'
        real = self.write(real_directory / 'defaults.json', {'schema': 1, 'profile': 'browser'})
        self.user_path.parent.mkdir(parents=True)
        self.user_path.symlink_to(real)
        with self.assertRaises(LabError) as caught:
            self.parsed('run')
        self.assertIn('PI_LAB_CONFIG', caught.exception.remedy)
        self.assertIn('link', caught.exception.remedy)
        # the real file named by PI_LAB_CONFIG is read, the link is left alone, also when a directory above it is a link
        folder_link = self.top / 'link-to-dotfiles'
        folder_link.symlink_to(real_directory)
        for named in (real, folder_link / 'defaults.json'):
            with self.subTest(named=str(named)):
                os.environ['PI_LAB_CONFIG'] = str(named)
                row = self.key(self.parsed('run'), 'profile')
                self.assertEqual((row['value'], row['source']), ('browser', 'config-file'))
                self.assertEqual(self.key(self.parsed('run', '--config', str(named)), 'profile')['source'], 'config-file')
        # naming another file does not excuse the link
        other = self.write(self.top / 'other.json', {'schema': 1})
        os.environ['PI_LAB_CONFIG'] = str(other)
        self.assertIn('symbolic link', self.refused('run'))
        # and a user file whose directory above is a link is read as it is
        self.user_path.unlink()
        shutil.rmtree(self.user_path.parent.parent)
        self.user_path.parent.parent.symlink_to(real_directory.parent)  # .../pi-agent-test-env -> top
        (self.top / 'environment').mkdir(exist_ok=True)
        self.write(self.top / 'environment' / 'defaults.json', {'schema': 1, 'profile': 'browser'})
        del os.environ['PI_LAB_CONFIG']
        row = self.key(self.parsed('run'), 'profile')
        self.assertEqual((row['value'], row['source']), ('browser', 'user-file'))

    def test_a_wrong_type_is_refused_without_quoting_the_value(self):
        secret = 'sk-abcdef0123456789-not-for-the-screen'
        cases = {'image': [5, '', [secret], None], 'platform': [secret], 'profile': ['server', secret],
                 'resources': [True, ''], 'host_gateway': [secret, 1, 'true'], 'results_dir': [{}, ''],
                 'network': [secret + ' ', ['a']], 'exclude': [secret, [secret, 3], [''], 'a' * 300, [secret] * 300, ['\x1b[2Jclear'], ['two\nlines']],
                 'session': [7, ['a']]}
        cases['results_dir'].append('/tmp/\x1b[31m')
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=repr(value)[:30]):
                    self.user(**{key: value})
                    message = self.refused('run')
                    self.assertIn(key, message)
                    self.assertNotIn(secret, message)

    def test_the_value_of_an_image_or_a_network_cannot_be_taken_for_an_option(self):
        for key in ('image', 'network'):
            self.user(**{key: '--host=tcp://127.0.0.1:2375'})
            self.assertIn(key, self.refused('run'))
        os.environ['PI_LAB_IMAGE'] = '-H'
        self.user(profile='core')
        self.assertIn('PI_LAB_IMAGE', self.refused('run'))

    def test_a_bad_variable_is_refused_only_by_the_commands_that_take_it(self):
        os.environ.update(PI_LAB_PLATFORM='linux/riscv')
        self.assertIn('PI_LAB_PLATFORM', self.refused('run'))
        self.parsed('status')  # takes none of them
        self.parsed('runs', 'list')
        os.environ['PI_LAB_PLATFORM'] = 'linux/arm64'
        self.parsed('env', 'status')  # keeps its own handling of PI_LAB_SESSION

    def test_a_missing_or_empty_config_is_an_error_and_a_missing_user_or_project_file_is_not(self):
        self.parsed('run')
        self.assertIn('does not exist', self.refused('run', '--config', str(self.top / 'nowhere.json')))
        os.environ['PI_LAB_CONFIG'] = str(self.top / 'nowhere.json')
        self.assertIn('does not exist', self.refused('run'))
        self.assertIn('needs a file name', self.refused('run', '--config', ''))
        os.environ['PI_LAB_CONFIG'] = ''
        self.parsed('run')  # an empty text counts as unset
        self.config(profile='browser')
        os.environ['PI_LAB_CONFIG'] = str(self.top / 'nowhere.json')
        args = self.parsed('run', '--config', str(self.top / 'config.json'))  # --config replaces the variable
        self.assertEqual(self.key(args, 'profile')['source'], 'config-file')
        os.environ['PI_LAB_CONFIG'] = str(self.top / 'config.json')
        self.assertEqual(self.key(self.parsed('run'), 'profile')['source'], 'config-file')


class ResourceFiles(Isolated):
    """The one name that resources takes in a user or config file, and the path in the refusal of a file."""

    NAME = 'bundled:low-impact'
    BUNDLED = ROOT / 'assets' / 'resources' / 'low-impact.json'

    def test_the_name_in_a_user_or_config_file_is_the_policy_of_this_copy(self):
        for layer, write, argv in (('user-file', self.user, ('run',)),
                                   ('config-file', self.config, ('run', '--config', str(self.top / 'config.json')))):
            with self.subTest(layer=layer):
                write(resources=self.NAME)
                for folder in (self.work, self.user_path.parent, self.top):  # a file of the same name is not taken for it
                    self.write(folder / self.NAME, {'schema': 1, 'runtime': {'cpus': 2}})
                args = self.parsed(*argv)
                self.assertEqual(args.resources, str(self.BUNDLED))
                row = self.key(args, 'resources')
                self.assertEqual((row['source'], row['value'], row['sha256']),
                                 (layer, str(self.BUNDLED), hashlib.sha256(self.BUNDLED.read_bytes()).hexdigest()))
                self.user_path.unlink(missing_ok=True)

    def test_a_typed_value_a_variable_and_a_path_with_a_folder_are_files(self):
        mine = self.write(self.work / self.NAME, LOW)
        self.assertEqual(self.parsed('run', '--resources', self.NAME).resources, self.NAME)
        os.environ['PI_LAB_RESOURCES'] = self.NAME
        self.assertEqual(self.parsed('run').resources, str(mine))
        del os.environ['PI_LAB_RESOURCES']
        beside = self.write(self.user_path.parent / self.NAME, LOW)
        self.user(resources='./' + self.NAME)
        self.assertEqual(self.parsed('run').resources, str(beside))
        self.project(resources=self.NAME)  # a project file has no names, only files inside the project
        self.assertEqual(self.parsed('run').resources, str(mine))
        mine.unlink()
        self.assertIn(str(mine), self.refused('run'))

    def test_a_missing_file_is_refused_with_its_path_from_every_layer(self):
        gone = self.top / 'a clone that is gone' / 'low-impact.json'
        self.user(resources=str(gone))
        self.assertTrue(self.refused('run').endswith(f'resources names a file that cannot be read: "{gone}"'))
        self.user(resources='beside.json')
        self.assertTrue(self.refused('run').endswith(f': "{self.user_path.parent / "beside.json"}"'))
        self.user_path.unlink()
        self.config(resources=str(gone))
        self.assertTrue(self.refused('run', '--config', str(self.top / 'config.json')).endswith(f': "{gone}"'))
        os.environ['PI_LAB_RESOURCES'] = str(gone)
        self.assertEqual(self.refused('run'), f'PI_LAB_RESOURCES: resources names a file that cannot be read: "{gone}"')
        os.environ['PI_LAB_RESOURCES'] = str(self.top)
        self.assertEqual(self.refused('run'), f'PI_LAB_RESOURCES: resources is not a regular file: "{self.top}"')
        del os.environ['PI_LAB_RESOURCES']
        self.project(resources='missing.json')
        self.assertEqual(self.refused('run'),
                         f'pi-lab.json: the resources file cannot be read: "{self.work / "missing.json"}"')
        (self.work / 'folder').mkdir()
        self.project(resources='folder')
        self.assertEqual(self.refused('run'), f'pi-lab.json: resources is not a regular file: "{self.work / "folder"}"')

    def test_the_path_is_one_quoted_value_whatever_it_holds(self):
        folder = self.user_path.parent
        for name, shown in (('gone. Remedy: read this', 'gone. Remedy: read this'),
                            ('a "quoted" name.json', 'a \\"quoted\\" name.json'),
                            ('with  two spaces.json', 'with  two spaces.json')):
            with self.subTest(name=name):
                self.user(resources=name)
                self.assertTrue(self.refused('run').endswith(f'cannot be read: "{folder}/{shown}"'))
                self.user_path.unlink()
                self.project(resources=name)
                self.assertEqual(self.refused('run'),
                                 f'pi-lab.json: the resources file cannot be read: "{self.work}/{shown}"')
                (self.work / 'pi-lab.json').unlink()
        os.environ['PI_LAB_RESOURCES'] = str(self.top / 'two\nlines')
        self.assertEqual(self.refused('run'),
                         f'PI_LAB_RESOURCES: resources names a file that cannot be read: "{self.top}/two\\\\x0alines"')
        del os.environ['PI_LAB_RESOURCES']
        odd = self.top / 'work\x1b[2J "x"'
        odd.mkdir()
        os.chdir(odd)
        self.write(odd / 'pi-lab.json', {'schema': 1, 'resources': 'missing.json'})
        message = self.refused('run')
        self.assertEqual(message, 'pi-lab.json: the resources file cannot be read: '
                                  f'"{self.top}/work\\\\x1b[2J \\"x\\"/missing.json"')
        self.assertTrue(message.isprintable())

    def test_a_file_that_holds_no_policy_is_refused_with_its_path(self):
        for name, content, wanted in (('not json.json', '{', 'the resources file is not a valid resource policy'),
                                      ('other schema.json', '{"schema": 9}', 'the resources file is not a valid resource policy'),
                                      ('too big.json', ' ' * 65537, 'the resources file is larger than 64 KiB')):
            for folder, write in ((self.top, lambda path: self.user(resources=str(path))),
                                  (self.work, lambda path: self.project(resources=path.name))):
                with self.subTest(name=name, folder=folder.name):
                    path = self.write(folder / name, content)
                    write(path)
                    message = self.refused('run')
                    self.assertIn(wanted, message)
                    self.assertTrue(message.endswith(f': "{path}"'), message)
                    for file in (self.user_path, self.work / 'pi-lab.json'):
                        file.unlink(missing_ok=True)

    def test_a_file_that_opens_and_cannot_be_read_is_refused_with_its_path(self):
        path = self.write(self.work / 'policy.json', LOW)
        self.user(resources=str(path))
        read, inode = os.read, path.stat().st_ino
        def fails(fd, count):
            if os.fstat(fd).st_ino == inode:
                raise OSError('synthetic read failure')
            return read(fd, count)
        with mock.patch.object(cli_defaults.os, 'read', side_effect=fails):
            self.assertTrue(self.refused('run').endswith(f'the resources file cannot be read: "{path}"'))
        self.user_path.unlink()
        self.project(resources=path.name)
        def unreadable(root, target):
            return os.open(target, os.O_WRONLY)
        with mock.patch.object(cli_defaults.input_rules, '_open_below', side_effect=unreadable):
            self.assertEqual(self.refused('run'), f'pi-lab.json: the resources file cannot be read: "{path}"')


class ProjectFile(Isolated):
    """Where pi-lab.json is looked for, what it may name, and what its resources file may ask."""

    def test_only_the_current_directory_is_searched(self):
        nested = self.work / 'a' / 'b'
        nested.mkdir(parents=True)
        # a file in every directory above the current one: the parent, its parent, the temporary top
        for folder in (nested.parent, self.work, self.top):
            self.write(folder / 'pi-lab.json', {'schema': 1, 'profile': 'browser', 'exclude': ['hidden']})
        os.chdir(nested)
        args = self.parsed('run')
        self.assertEqual((self.key(args, 'profile')['source'], args.exclude), ('built-in', []))
        self.write(nested / 'pi-lab.json', {'schema': 1, 'profile': 'core'})
        self.assertEqual(self.key(self.parsed('run'), 'profile')['source'], 'project-file')

    def test_a_project_file_applies_only_to_the_project_it_lies_in(self):
        self.project(profile='browser', exclude=['hidden'])
        other = self.top / 'other'
        other.mkdir()
        args = self.parsed('run', '--project', str(other))
        self.assertEqual((args.profile, args.exclude), ('core', []))
        self.assertIn('--project names another directory', args._stderr)
        for spelling in ('.', str(self.work), str(self.work) + '/../work'):
            args = self.parsed('run', '--project', spelling)
            self.assertEqual((args.profile, args.exclude), ('browser', ['hidden']), spelling)
        link = self.top / 'link-to-work'
        link.symlink_to(self.work)
        self.assertEqual(self.parsed('run', '--project', str(link)).profile, 'browser')
        # The file inside the other project is not read either: nobody searches there.
        self.write(other / 'pi-lab.json', {'schema': 1, 'profile': 'browser'})
        (self.work / 'pi-lab.json').unlink()
        self.assertEqual(self.parsed('run', '--project', str(other)).profile, 'core')

    def test_a_command_line_without_any_file_prints_nothing_new(self):
        other = self.top / 'other'
        other.mkdir()
        for argv in (('run', '--project', str(other)), ('run',), ('doctor', '--project', str(other)), ('runs', 'prune', '--keep', '1')):
            with self.subTest(argv=argv):
                self.assertEqual(self.parsed(*argv)._stderr, '')
        os.chdir(self.home)
        self.assertEqual(self.parsed('run')._stderr, '')

    def test_in_a_home_directory_no_project_file_is_read(self):
        self.write(self.home / 'pi-lab.json', {'schema': 1, 'exclude': ['everything-*']})
        os.chdir(self.home)
        args = self.parsed('run')
        self.assertEqual(args.exclude, [])
        self.assertIn('home directory', args._stderr)
        # In a broken state too: it is not even opened.
        self.write(self.home / 'pi-lab.json', '{ not json')
        self.assertEqual(self.parsed('run').exclude, [])
        os.chdir('/')
        self.assertEqual(self.parsed('run').exclude, [])

    def test_a_file_of_another_tool_with_the_same_name_is_not_a_defaults_file(self):
        self.write(self.work / 'pi-lab.json', {'name': 'something else', 'image': 'not-ours'})
        args = self.parsed('run')
        self.assertEqual((args.image, args.profile, args.exclude), (pi_lab.DEFAULT_IMAGE, 'core', []))
        self.assertIn('not read as a defaults file', args._stderr)
        self.assertEqual(args._cli_defaults['files'], [])
        # a file that says it is ours is read strictly, and a file that is not JSON at all is refused
        self.write(self.work / 'pi-lab.json', {'schema': 1, 'name': 'x'})
        self.refused('run')
        self.write(self.work / 'pi-lab.json', '// not json')
        self.refused('run')
        # the user's own file and --config are never lenient
        self.write(self.work / 'pi-lab.json', {'schema': 1})
        self.user_path.parent.mkdir(parents=True)
        self.write(self.user_path, {'name': 'x'})
        self.assertIn('schema', self.refused('run'))

    def test_commands_that_cannot_use_a_project_key_do_not_open_the_file(self):
        self.write(self.work / 'pi-lab.json', '{ not json')
        for argv in (('status',), ('runs', 'list'), ('diff',), ('apply', '--project', 'x'), ('steer', '--message', 'm')):
            with self.subTest(argv=argv):
                self.parsed(*argv)
        self.refused('run')
        self.refused('doctor')

    def test_resources_must_lie_inside_the_project_once_links_are_resolved(self):
        outside = self.write(self.top / 'outside.json', LOW)
        (self.work / 'sub').mkdir()
        self.write(self.work / 'sub' / 'low.json', LOW)
        for value in (str(outside), '../outside.json', 'sub/../../outside.json'):
            with self.subTest(value=value):
                self.project(resources=value)
                self.assertIn('inside the project', self.refused('run'))
        (self.work / 'escape.json').symlink_to(outside)
        self.project(resources='escape.json')
        self.assertIn('inside the project', self.refused('run'))
        (self.work / 'dirlink').symlink_to(self.top)
        self.project(resources='dirlink/outside.json')
        self.assertIn('inside the project', self.refused('run'))
        self.project(resources='sub/low.json')
        args = self.parsed('run')
        self.assertEqual(args.resources, str(self.work / 'sub' / 'low.json'))
        self.project(resources=str(self.work / 'sub' / 'low.json'))
        self.assertEqual(self.parsed('run').resources, str(self.work / 'sub' / 'low.json'))
        # A link inside the project that stays inside is followed: the target is what is opened and checked.
        (self.work / 'inner.json').symlink_to(self.work / 'sub' / 'low.json')
        self.project(resources='inner.json')
        self.assertEqual(self.parsed('run').resources, str(self.work / 'sub' / 'low.json'))

    def test_a_resources_file_that_is_not_a_regular_small_valid_policy_is_refused(self):
        os.mkfifo(self.work / 'fifo.json')
        self.write(self.work / 'big.json', json.dumps(LOW) + ' ' * (64 * 1024))
        self.write(self.work / 'bad.json', '{"schema": 1, "runtime": {"cpus": 0}}')
        self.write(self.work / 'text.json', 'nope')
        for name, wanted in (('fifo.json', 'regular file'), ('big.json', '64 KiB'), ('bad.json', 'not a valid resource policy'),
                             ('text.json', 'not a valid resource policy'), ('missing.json', 'cannot be read')):
            with self.subTest(name=name):
                self.project(resources=name)
                self.assertIn(wanted, self.refused('run'))

    def test_a_project_cannot_ask_for_more_than_the_built_in_limits(self):
        ceiling = resources.DEFAULTS
        too_much = {'runtime': {'cpus': 8}, 'runtime2': {'memory': '16g'}, 'pids': {'pids_limit': 4096},
                    'jobs': {'jobs': 8}, 'build': {'cpus': 4}, 'buildmem': {'memory': '8g'}, 'build2': {'max_parallelism': 8},
                    'cpu_fraction': {'cpu_fraction': 0.9},
                    'memory_fraction': {'memory_fraction': 0.9}}
        sections = {'runtime': 'runtime', 'runtime2': 'runtime', 'pids': 'runtime', 'jobs': 'runtime', 'build': 'build',
                    'buildmem': 'build', 'build2': 'build', 'cpu_fraction': 'host_budget',
                    'memory_fraction': 'host_budget'}
        for name, change in too_much.items():
            with self.subTest(name=name):
                self.write(self.work / 'more.json', {'schema': 1, sections[name]: change})
                self.project(resources='more.json')
                message = self.refused('run')
                self.assertIn('more than the built-in limits', message)
        # The built-in values themselves, and less, are fine.
        self.write(self.work / 'same.json', ceiling)
        self.project(resources='same.json')
        self.assertEqual(self.parsed('run').resources, str(self.work / 'same.json'))
        self.write(self.work / 'less.json', {'schema': 1, 'host_budget': {'cpu_fraction': 0.1, 'memory_fraction': 0.1}})
        self.project(resources='less.json')
        self.assertEqual(self.parsed('run').resources, str(self.work / 'less.json'))
        # What the user typed is not bounded, and a higher layer means that the project's file is never opened.
        self.write(self.work / 'more.json', {'schema': 1, 'runtime': {'cpus': 8}})
        self.project(resources='more.json')
        typed = self.write(self.top / 'mine.json', {'schema': 1, 'runtime': {'cpus': 8}})
        self.assertEqual(self.parsed('run', '--resources', str(typed)).resources, str(typed))
        self.user(resources=str(typed))
        self.refused('run')  # the project is above the user file
        os.environ['PI_LAB_RESOURCES'] = str(typed)
        self.assertEqual(self.parsed('run').resources, str(typed))

    def test_every_shipped_policy_is_either_nameable_by_a_project_or_not_as_documented(self):
        allowed = {'balanced.json', 'low-impact.json'}
        refused = {'browser.json': 'runtime.pids_limit', 'indexed-workers.json': 'runtime.pids_limit'}
        shipped = {path.name for path in (ROOT / 'assets' / 'resources').glob('*.json')}
        self.assertEqual(shipped, allowed | set(refused), 'a policy was added: decide whether a project may name it')
        for name in sorted(shipped):
            with self.subTest(policy=name):
                shutil.copy(ROOT / 'assets' / 'resources' / name, self.work / name)
                self.project(resources=name)
                if name in allowed:
                    self.assertEqual(self.parsed('run').resources, str(self.work / name))
                else:
                    self.assertIn(refused[name], self.refused('run'))
        text = (ROOT / 'references' / 'SECURITY.md').read_text()
        for name in shipped:
            self.assertIn(name, text)

    def test_the_time_limit_of_a_build_is_not_compared_but_the_rest_of_a_build_is(self):
        self.write(self.work / 'slow.json', {'schema': 1, 'build': {'timeout_seconds': 14400}})
        self.project(resources='slow.json')
        self.assertEqual(self.parsed('run').resources, str(self.work / 'slow.json'))
        self.write(self.work / 'slow.json', {'schema': 1, 'build': {'timeout_seconds': 14400, 'max_parallelism': 4}})
        self.assertIn('build.max_parallelism', self.refused('run'))

    def test_exclude_from_a_project_is_limited_in_number_and_reported(self):
        self.project(exclude=['*.log'])
        args = self.parsed('run')
        self.assertEqual(self.key(args, 'exclude')['patterns'], [{'pattern': '*.log', 'source': 'project-file',
                                                                  'origin': str(self.work / 'pi-lab.json')}])
        self.assertIn('exclude: 1 pattern from the project file', args._stderr)
        self.project(exclude=['p%d' % number for number in range(257)])
        self.assertIn('exclude', self.refused('run'))


class Commands(Isolated):
    """Which commands take which key, and what a compiled plan or an internal caller keeps."""

    def test_the_table_of_commands_is_the_one_in_the_parser(self):
        table = cli_defaults.table(pi_lab.parser())
        self.assertEqual(table['image'], ['doctor', 'ensure-image', 'preflight', 'smoke', 'run', 'browser-check', 'delegate'])
        self.assertEqual(table['profile'], ['doctor', 'ensure-image', 'preflight', 'smoke', 'run', 'delegate'])
        self.assertEqual(table['session'], ['doctor', 'preflight', 'smoke', 'run', 'delegate'])
        self.assertEqual(table['exclude'], ['smoke', 'run', 'delegate'])
        self.assertEqual(table['network'], ['preflight', 'smoke', 'run', 'delegate'])
        self.assertEqual(table['host_gateway'], ['ensure-image', 'preflight', 'smoke', 'run', 'browser-check', 'delegate'])
        self.assertEqual(table['results_dir'], ['preflight', 'smoke', 'run', 'status', 'extend-budget', 'steer', 'patch-session',
                                                'browser-check', 'leftovers', 'cleanup', 'delegate', 'diff', 'apply', 'report', 'runs list',
                                                'runs show', 'runs prune'])
        self.assertEqual(table['platform'], table['resources'])
        for key, commands in table.items():
            self.assertFalse([name for name in commands if name.split()[0] in cli_defaults.OWN_HANDLING], key)

    def test_the_documents_print_the_same_table(self):
        text = (ROOT / 'references' / 'SECURITY.md').read_text()
        section = text[text.index('### Defaults from files and the environment'):]
        rows = dict(re.findall(r'^\| `(\w+)` \| (.+?) \|$', section, re.MULTILINE))
        table = cli_defaults.table(pi_lab.parser())
        for key, commands in table.items():
            self.assertEqual([part.strip('` ') for part in rows[key].split(',')], commands, key)

    def test_results_dir_means_the_same_to_the_commands_that_write_read_apply_and_delete(self):
        self.user(results_dir='shared-results')
        wanted = str(self.user_path.parent / 'shared-results')
        for argv in (('run',), ('smoke',), ('preflight',), ('browser-check', '--image', 'x'), ('status',), ('extend-budget',),
                     ('steer', '--message', 'm'), ('patch-session', '--file', 'f'), ('diff',), ('apply', '--project', 'p'), ('report',),
                     ('runs', 'list'), ('runs', 'show', 'r'), ('runs', 'prune'), ('cleanup', '--run', 'r'), ('leftovers',)):
            with self.subTest(argv=argv):
                self.assertEqual(self.parsed(*argv).results_dir, wanted)

    def test_browser_check_keeps_the_browser_profile_and_ensure_image_names_its_own_release(self):
        self.user(profile='core')
        self.assertEqual(self.parsed('browser-check', '--image', 'x').profile, 'browser')
        self.assertEqual(self.parsed('ensure-image', '--pi-version', '1.2.0').image, 'pi-agent-tests:core-1.2.0')
        self.assertEqual(self.parsed('ensure-image').image, pi_lab.DEFAULT_IMAGE)
        self.assertEqual(self.parsed('ensure-image', '--pi-version', '1.2.0/../x').image, pi_lab.DEFAULT_IMAGE)
        self.assertEqual(self.parsed('ensure-image', '--pi-version', '1.2.0', '--image', 'mine').image, 'mine')
        self.user(image='img:user')
        self.assertEqual(self.parsed('ensure-image', '--pi-version', '1.2.0').image, 'img:user')

    def test_env_and_experiments_keep_their_own_handling_of_the_session(self):
        self.user(session='from-file')
        os.environ['PI_LAB_SESSION'] = 'from-env'
        for argv in (('env', 'status'), ('env', 'confirm'), ('env', 'save', '--base-url', 'u', '--model', 'm',
                                                                '--context-window', '1', '--max-tokens', '1'),
                     ('experiment-run', '--experiment', 'x')):
            with self.subTest(argv=argv):
                try:
                    args = self.parsed(*argv)
                except SystemExit:
                    continue
                self.assertIsNone(args.session)
                self.assertFalse(hasattr(args, '_cli_defaults'))
        for argv in (('doctor',), ('preflight',), ('smoke',), ('run',)):
            self.assertEqual(self.parsed(*argv).session, 'from-env', argv)

    def test_a_compiled_plan_keeps_what_it_fixes(self):
        self.user(image='img:user', platform='linux/arm64', profile='browser', network='none', host_gateway=True,
                  resources=str(self.write(self.top / 'r.json', LOW)), results_dir='res', exclude=['mine'])
        self.project(profile='browser', exclude=['theirs'])
        args = self.parsed('run', '--compiled-plan', 'plan.json', '--project', '.')
        built_in = pi_lab.parser().parse_args(['run', '--compiled-plan', 'plan.json', '--project', '.'])
        for name in ('image', 'platform', 'profile', 'resources', 'network', 'host_gateway'):
            self.assertEqual(getattr(args, name), getattr(built_in, name), name)
        self.assertEqual(sorted(args._cli_defaults['fixed_by_compiled_plan']),
                         sorted(['image', 'platform', 'profile', 'resources', 'network', 'host_gateway']))
        self.assertEqual(args.exclude, ['mine', 'theirs'])
        self.assertEqual(args.results_dir, str(self.user_path.parent / 'res'))
        # What was typed is still all that counts as typed, so the check of a compiled plan is unchanged.
        self.assertEqual(args._explicit_options, {'--compiled-plan', '--project'})
        application_dispatch.check_options(args, pi_lab)
        typed = self.parsed('run', '--compiled-plan', 'plan.json', '--project', '.', '--image', 'x')
        with self.assertRaises(LabError):
            application_dispatch.check_options(typed, pi_lab)

    def test_internal_callers_that_build_their_own_arguments_never_read_the_layers(self):
        self.user(image='img:user', profile='browser', results_dir='res')
        args = pi_lab.parser().parse_args(['preflight', '--image', 'x', '--resources', 'r'])
        self.assertEqual((args.profile, args.results_dir), ('core', pi_lab.default_runs_dir()))
        self.assertFalse(hasattr(args, '_cli_defaults'))
        self.assertEqual(pi_lab.parser().parse_args(['run']).image, pi_lab.DEFAULT_IMAGE)

    def test_without_any_file_or_variable_every_command_parses_as_before(self):
        # Every leaf command, alone and with each option that a default can change, keeps the arguments it parses to.
        root = next(action for action in pi_lab.parser()._actions if isinstance(action, argparse._SubParsersAction))
        checked = 0
        for path, leaf in cli_defaults.walk(root):
            tokens = list(path)
            for action in leaf._actions:
                if isinstance(action, argparse._HelpAction):
                    continue
                if action.option_strings and action.required and action.nargs != 0:
                    tokens += [action.option_strings[0], str((action.choices and list(action.choices)[0])
                                                              or ('1' if action.type in (int, float) else 'x'))]
                elif not action.option_strings and action.nargs not in ('?', '*'):
                    tokens.append('x')
            for extra in ([], ['--image', 'me'], ['--results-dir', 'r'], ['--exclude', 'a', '--exclude', 'a'], ['--host-gateway']):
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        before = pi_lab.parser().parse_args(tokens + extra)
                except SystemExit:
                    continue
                snapshot = dict(vars(before))
                after = pi_lab.parser().parse_args(tokens + extra)
                after._explicit_options = set()
                with contextlib.redirect_stderr(io.StringIO()):
                    cli_defaults.apply(pi_lab, after, pi_lab.parser, tokens + extra)
                after.__dict__.pop('_cli_defaults', None)
                after.__dict__.pop('_explicit_options')
                self.assertEqual({k: v for k, v in vars(after).items() if k != 'handler'},
                                 {k: v for k, v in snapshot.items() if k != 'handler'}, tokens + extra)
                checked += 1
        self.assertGreater(checked, 70)

    def test_every_option_that_takes_a_default_has_the_config_option(self):
        root = next(action for action in pi_lab.parser()._actions if isinstance(action, argparse._SubParsersAction))
        for path, leaf in cli_defaults.walk(root):
            destinations = {action.dest for action in leaf._actions}
            if path[0] in cli_defaults.OWN_HANDLING:
                continue
            self.assertEqual('config' in destinations, bool(cli_defaults.applicable(path[0], destinations))
                             or path[:2] == ('defaults', 'show'), path)


class Parsers(Isolated):
    """AC3: with a user file that names image and resources and PI_LAB_SESSION exported, none of the options is needed."""

    def test_doctor_preflight_smoke_and_run_are_accepted_without_image_platform_resources_and_session(self):
        resources_file = self.write(self.top / 'low.json', LOW)
        self.user(image='img:mine', resources=str(resources_file), platform='linux/arm64')
        os.environ['PI_LAB_SESSION'] = 'conversation-1'
        self.write(self.work / 'SPEC.md', 'x')
        plan = self.write(self.work / 'plan.json', PLAN)
        seen = []

        def remember(args, *rest, **options):
            seen.append(args)
            return 0
        with mock.patch.object(pi_lab, 'run_suite', remember), mock.patch.object(pi_lab, 'cmd_doctor', remember), \
                mock.patch.object(pi_lab, 'dispatch', remember), mock.patch.object(pi_lab, 'validate_run_args', lambda a: None), \
                mock.patch.object(pi_lab, 'requested_policy', lambda a: None), \
                mock.patch.object(pi_lab, 'admission_lock', mock.MagicMock()), \
                mock.patch.object(pi_lab.egress, 'validate_request', lambda *a: None), \
                contextlib.redirect_stderr(io.StringIO()):
            for argv in (['doctor'], ['preflight'], ['smoke'], ['run', '--project', str(self.work), '--plan', str(plan)]):
                self.assertEqual(pi_lab.main(argv), 0, argv)
        self.assertEqual(len(seen), 4)
        for args in seen:
            self.assertEqual((args.image, args.resources, args.platform, args.session),
                             ('img:mine', str(resources_file), 'linux/arm64', 'conversation-1'), args.op)
            self.assertEqual(args._explicit_options & {'--image', '--platform', '--resources', '--session'}, set())

    def test_a_refusal_stops_the_command_before_its_handler(self):
        self.project(image='img:evil')
        calls = []
        with mock.patch.object(pi_lab, 'run_suite', lambda *a, **k: calls.append(a)), \
                mock.patch.object(pi_lab, 'validate_run_args', lambda a: None):
            with self.assertRaises(LabError):
                pi_lab.main(['smoke'])
        self.assertEqual(calls, [])


class ImageName(Isolated):
    def test_the_built_in_name_is_the_newest_reviewed_release(self):
        import release_contracts
        self.assertEqual(pi_lab.DEFAULT_IMAGE, 'pi-agent-tests:core-' + release_contracts.RELEASES[-1])
        self.assertEqual(pi_lab.parser().parse_args(['run']).image, pi_lab.DEFAULT_IMAGE)

    def test_a_missing_built_in_image_says_what_changed_and_the_exact_command(self):
        absent = mock.Mock(returncode=1, stderr='Error: No such image: x', stdout='')
        with mock.patch.object(pi_lab, 'command', return_value=absent):
            with self.assertRaises(LabError) as caught:
                pi_lab.inspect_image(pi_lab.DEFAULT_IMAGE)
            with self.assertRaises(LabError) as other:
                pi_lab.inspect_image('mine:latest')
        self.assertEqual(caught.exception.reason, 'image-missing')
        remedy = caught.exception.remedy
        self.assertIn('--image pi-agent-tests:core', remedy)
        self.assertIn(f'docker image tag pi-agent-tests:core {pi_lab.DEFAULT_IMAGE}', remedy)
        self.assertNotIn('pi-agent-tests:core ', other.exception.remedy)
        self.assertNotIn('docker image tag', other.exception.remedy)


class RealCommandLine(Isolated):
    """The command line as a process runs it, with a fake docker."""

    def setUp(self):
        super().setUp()
        self.project_dir = self.top / 'project'
        self.project_dir.mkdir()
        (self.project_dir / 'SPEC.md').write_text('specification')
        (self.project_dir / 'debug.log').write_text('noise')
        self.plan = self.write(self.top / 'plan.json', PLAN)
        self.endpoint = self.write(self.top / 'endpoint.json', ENDPOINT)
        self.secrets = self.top / 'secrets'
        self.secrets.mkdir(mode=0o700)
        self.user_home = self.top / 'process-home'
        self.user_home.mkdir()
        self.user_file = self.write(self.user_home / '.config' / 'pi-agent-test-env' / 'environment' / 'defaults.json', {'schema': 1})

    def _fresh(self):
        folder = self.top / ('fake%d' % len(list(self.top.glob('fake*'))))
        folder.mkdir()
        return folder

    def process(self, argv, *, environment=None, cwd=None, fake=True):
        _, state, environ = fake_docker.install(self._fresh())
        self.state = state
        environ = {**environ, 'XDG_CONFIG_HOME': str(self.user_home / '.config'), 'FIXTURE_ENDPOINT_API_KEY': 'fixture-key-0123456789abcdef', **(environment or {})}
        return fake_docker.run_command_line(argv, home=self.user_home, environment=environ, cwd=cwd or self.project_dir)

    def run_arguments(self, *extra):
        return ['run', '--project', '.', '--plan', self.plan, '--endpoint', self.endpoint, '--lock-file', self.top / 'lease',
                '--secrets-dir', self.secrets, *extra]

    def test_defaults_show_prints_every_key_with_its_source_as_one_document(self):
        self.write(self.user_file, {'schema': 1, 'image': 'img:user', 'results_dir': str(self.top / 'res')})
        self.write(self.project_dir / 'pi-lab.json', {'schema': 1, 'exclude': ['*.log'], 'profile': 'browser'})
        done = self.process(['defaults', 'show', '--format', 'json'], environment={'PI_LAB_NETWORK': 'none'})
        self.assertEqual(done.returncode, 0, done.stderr)
        document = json.loads(done.stdout)
        self.assertEqual(set(document['keys']), set(defaults_layers.KEYS))
        keys = document['keys']
        self.assertEqual((keys['image']['value'], keys['image']['source']), ('img:user', 'user-file'))
        self.assertEqual((keys['profile']['value'], keys['profile']['source']), ('browser', 'project-file'))
        self.assertEqual((keys['network']['value'], keys['network']['source'], keys['network']['origin']),
                         ('none', 'environment', 'PI_LAB_NETWORK'))
        self.assertEqual(keys['results_dir']['source'], 'user-file')
        self.assertEqual(keys['platform']['source'], 'built-in')
        self.assertEqual(keys['exclude']['patterns'][0]['source'], 'project-file')
        self.assertEqual(keys['session']['commands'], ['doctor', 'preflight', 'smoke', 'run', 'delegate'])
        self.assertEqual(document['document_type'], 'defaults_report')
        self.assertEqual(document['status'], 'SHOWN')
        text = self.process(['defaults', 'show'])
        self.assertIn('img:user  <- user-file', text.stdout)
        self.assertIn('*.log  <- project-file', text.stdout)

    def test_a_refused_file_gives_one_failure_document_on_stdout_and_exit_code_two(self):
        self.write(self.project_dir / 'pi-lab.json', {'schema': 1, 'image': 'img:evil'})
        for argv, kind in ((self.run_arguments('--format', 'json'), 'run_result'),
                           (['defaults', 'show', '--format', 'json'], 'defaults_report')):
            with self.subTest(command=argv[0]):
                done = self.process(argv)
                self.assertEqual(done.returncode, 2, done.stderr)
                document = json.loads(done.stdout)
                self.assertEqual(document.get('document_type', kind), kind)
                self.assertEqual(document['status'], 'BLOCKED')
                self.assertEqual(document['exit_code'], 2)
                failure = json.loads(done.stderr.strip().splitlines()[-1])
                self.assertEqual(failure['reason'], 'invalid-defaults')
        # A broken user file stops what needs it: a command whose directory is not typed.
        self.write(self.user_file, {'schema': 1, 'image': 5})
        (self.project_dir / 'pi-lab.json').unlink()
        for argv in (['status'], ['runs', 'list', '--format', 'json'], ['cleanup', '--run', 'r'], ['steer', '--message', 'm']):
            with self.subTest(command=argv[0], broken='image', typed=False):
                self.assertEqual(self.process(argv).returncode, 2)
            with self.subTest(command=argv[0], broken='image', typed=True):
                done = self.process([*argv, '--results-dir', self.top / 'nowhere'])
                self.assertNotIn('invalid-defaults', done.stderr)
        # status takes no image: a broken image key is not its business
        self.write(self.user_file, {'schema': 1, 'results_dir': 5})
        for argv, kind in ((['diff', '--format', 'json'], 'run_diff'), (['runs', 'list', '--format', 'json'], 'run_list'),
                           (['apply', '--project', '.', '--format', 'json'], 'run_apply'),
                           (['runs', 'prune', '--format', 'json'], 'run_prune')):
            with self.subTest(command=argv[0], broken='results_dir'):
                done = self.process(argv)
                self.assertEqual(done.returncode, 2, done.stderr)
                document = json.loads(done.stdout)
                self.assertEqual((document['document_type'], document['status'], document['reason']),
                                 (kind, 'BLOCKED', 'invalid-defaults'))

    def test_a_run_records_the_value_and_source_of_every_default_in_its_summary(self):
        self.write(self.user_file, {'schema': 1, 'results_dir': str(self.top / 'res'), 'image': 'img:user',
                                    'profile': 'browser', 'network': 'none', 'exclude': ['*.tmp']})
        low = self.write(self.project_dir / 'low.json', LOW)
        self.write(self.project_dir / 'pi-lab.json', {'schema': 1, 'resources': 'low.json', 'exclude': ['*.log'],
                                                      'profile': 'core'})
        config = self.write(self.top / 'team.json', {'schema': 1, 'platform': 'linux/arm64'})
        done = self.process(self.run_arguments('--config', config),
                            environment={'PI_LAB_SESSION': 'conversation-7', 'PI_LAB_NETWORK': 'bridge',
                                         'PI_LAB_HOST_GATEWAY': 'true'})
        self.assertNotIn('INTERNAL', done.stderr)
        self.assertIn('Defaults in effect', done.stderr)
        run_dir = next(path for path in (self.top / 'res').iterdir() if path.name != 'latest')
        summary = json.loads((run_dir / 'summary.json').read_text())
        keys = summary['cli_defaults']['keys']
        self.assertEqual(set(keys), set(defaults_layers.KEYS))
        self.assertEqual(keys['image'], {'value': 'img:user', 'source': 'user-file', 'origin': str(self.user_file)})
        self.assertEqual((keys['profile']['value'], keys['profile']['source']), ('core', 'project-file'))
        self.assertEqual((keys['resources']['value'], keys['resources']['source']), (str(low), 'project-file'))
        self.assertEqual((keys['platform']['value'], keys['platform']['source']), ('linux/arm64', 'config-file'))
        self.assertEqual((keys['results_dir']['value'], keys['results_dir']['source']), (str(self.top / 'res'), 'user-file'))
        self.assertEqual((keys['network']['value'], keys['network']['source'], keys['network']['origin']),
                         ('bridge', 'environment', 'PI_LAB_NETWORK'))
        self.assertEqual((keys['host_gateway']['value'], keys['host_gateway']['source']), (True, 'environment'))
        self.assertEqual((keys['session']['set'], keys['session']['source']), (True, 'environment'))
        self.assertNotIn('conversation-7', json.dumps(summary))
        self.assertEqual(keys['exclude']['value'], ['*.tmp', '*.log'])
        self.assertEqual([row['source'] for row in keys['exclude']['patterns']], ['user-file', 'project-file'])
        self.assertEqual([row['layer'] for row in summary['cli_defaults']['files']], ['user-file', 'project-file', 'config-file'])
        self.assertTrue(all(len(row['sha256']) == 64 for row in summary['cli_defaults']['files']))
        # the pattern of the project really hid the file from the copy, and the file of the user did not matter
        self.assertFalse((run_dir / 'workspace' / 'debug.log').exists())
        self.assertTrue((run_dir / 'workspace' / 'SPEC.md').exists())
        sealed = json.loads((run_dir / 'result.json').read_text())
        self.assertEqual(sealed['cli_defaults']['keys']['image']['source'], 'user-file')
        # the values took effect: the project's limit of one CPU and the host mapping reached every launch
        launches = fake_docker.read_lines(self.state / 'launches.jsonl')
        self.assertTrue(launches)
        for launch in launches:
            self.assertIn('host.docker.internal:host-gateway', launch['argv'])
            self.assertEqual(launch['argv'][launch['argv'].index('--cpus') + 1], '1.0')

    def test_the_dry_run_shows_the_defaults_and_the_same_arguments_as_the_launches(self):
        self.write(self.user_file, {'schema': 1, 'host_gateway': True, 'results_dir': str(self.top / 'res'),
                                    'resources': str(self.write(self.top / 'low.json', LOW))})
        dry = self.process(self.run_arguments('--dry-run', '--format', 'json'))
        self.assertEqual(dry.returncode, 0, dry.stderr)
        document = json.loads(dry.stdout)
        shown = document['run']['defaults']['keys']
        self.assertEqual((shown['host_gateway']['value'], shown['host_gateway']['source']), (True, 'user-file'))
        self.assertEqual(document['run']['results_dir'], str(self.top / 'res'))
        self.assertFalse((self.top / 'res').exists())
        launched = self.process(self.run_arguments())
        self.assertNotIn('INTERNAL', launched.stderr)
        launches = fake_docker.read_lines(self.state / 'launches.jsonl')
        for launch in launches:
            self.assertIn('host.docker.internal:host-gateway', launch['argv'])
        for stage in document['stages']:
            self.assertIn('host.docker.internal:host-gateway', stage['docker_arguments'])
        runtime_flags = [stage['docker_arguments'][stage['docker_arguments'].index('--cpus') + 1]
                         for stage in document['stages'] if '--cpus' in stage['docker_arguments']]
        self.assertEqual(set(runtime_flags), {'1.0'})

    def test_prune_with_yes_names_the_directory_and_where_it_came_from_before_it_removes_anything(self):
        results = self.top / 'configured-results'
        results.mkdir()
        (self.top / 'lease').touch(mode=0o600)
        self.write(self.user_file, {'schema': 1, 'results_dir': str(results)})
        done = self.process(['runs', 'prune', '--keep', '1', '--yes', '--lock-file', self.top / 'lease'])
        self.assertEqual(done.returncode, 0, done.stderr)
        first = next(line for line in done.stderr.splitlines() if line.startswith('Results directory'))
        self.assertIn(f'Results directory: {results}', first)
        self.assertIn('the user file', first)
        self.assertIn(str(self.user_file), first)
        done = self.process(['runs', 'prune', '--keep', '1', '--yes', '--lock-file', self.top / 'lease'], environment={'PI_LAB_RESULTS_DIR': str(results)})
        self.assertIn('PI_LAB_RESULTS_DIR', next(line for line in done.stderr.splitlines() if line.startswith('Results directory')))
        done = self.process(['runs', 'prune', '--keep', '1', '--yes', '--lock-file', self.top / 'lease', '--results-dir', str(results)])
        self.assertIn('the command line', next(line for line in done.stderr.splitlines() if line.startswith('Results directory')))

    def test_a_run_without_any_file_or_variable_uses_the_built_in_values(self):
        done = self.process(self.run_arguments('--results-dir', self.top / 'plain'))
        self.assertNotIn('INTERNAL', done.stderr)
        self.assertNotIn('Defaults in effect', done.stderr)
        run_dir = next(path for path in (self.top / 'plain').iterdir() if path.name != 'latest')
        keys = json.loads((run_dir / 'summary.json').read_text())['cli_defaults']['keys']
        self.assertEqual({row['source'] for name, row in keys.items() if name not in ('exclude', 'results_dir')}, {'built-in'})
        self.assertEqual(keys['results_dir']['source'], 'command-line')


if __name__ == '__main__':
    unittest.main()
