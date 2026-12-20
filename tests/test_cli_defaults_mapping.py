"""The host mapping that `env save --host-gateway` stores, and the defaults of host_gateway.

The saved mapping is a source of its own: above the built-in value and below the user file. The record, the line on the
terminal, the dry run, `defaults show` and every launch must agree, and an explicit false in a file or in
PI_LAB_HOST_GATEWAY switches the saved mapping off. Same harness as tests/test_endpoint_setup.py: the real command line,
a fake `docker` and a stub model server.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_endpoint_setup import CommandLine, mapped  # puts skill/scripts on the path
import cli_defaults
import lab_env
import pi_lab

COMMANDS = ('run', 'preflight', 'smoke')


class SavedMapping(CommandLine):
    def setUp(self):
        super().setUp()
        self.url = f'http://host.docker.internal:{self.server().port}/v1'
        self.assertSaved(self.save('--base-url', self.url, '--host-gateway'))
        self.user_file = self.config / 'defaults.json'

    def runtime(self, command, *extra, **environment):
        inputs = ('--project', self.project, '--plan', self.root / 'plan.json') if command == 'run' else ()
        return self.command(command, *inputs, '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease', *extra,
                            **environment)

    def defaults(self, **keys):
        self.user_file.write_text(json.dumps({'schema': 1, **keys}))

    def summary(self):
        runs = [path for path in (self.root / 'results').iterdir() if path.name != 'latest']
        path = max(runs, key=lambda item: item.stat().st_mtime) / 'summary.json'
        return json.loads(path.read_text())

    def check(self, command, wanted, source, line, *, extra=(), environment=None):
        """One real command: every launch, the record and the terminal agree on `wanted` and name `source`."""
        done = self.runtime(command, '--session', 's1', *extra, **(environment or {}))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        launches = self.launches()
        self.assertTrue(launches)
        self.assertEqual({mapped(argv) for _, argv in launches}, {wanted}, command)
        record = json.loads(done.stdout)['cli_defaults'] if command == 'preflight' else self.summary()['cli_defaults']
        row = record['keys']['host_gateway']
        self.assertEqual((row['value'], row['source']), (wanted, source), command)
        if line:
            self.assertIn(f'host_gateway ({line}', done.stderr)
        else:
            self.assertNotIn('host_gateway (', done.stderr)
        return row

    def test_the_saved_mapping_is_recorded_and_launched_the_same_for_run_smoke_and_preflight(self):
        for command in COMMANDS:
            with self.subTest(command=command):
                row = self.check(command, True, 'saved-environment', 'the saved environment')
                self.assertEqual(row['origin'], str(self.config / 'endpoint.json'))

    def test_an_explicit_false_switches_the_saved_mapping_off_and_the_record_says_where_it_came_from(self):
        for command in COMMANDS:
            with self.subTest(command=command, layer='environment'):
                self.check(command, False, 'environment', 'the environment', environment={'PI_LAB_HOST_GATEWAY': '0'})
            with self.subTest(command=command, layer='user file'):
                self.defaults(host_gateway=False)
                self.check(command, False, 'user-file', 'the user file')
                self.user_file.unlink()
            with self.subTest(command=command, layer='config file'):
                other = self.root / 'team.json'
                other.write_text(json.dumps({'schema': 1, 'host_gateway': False}))
                self.check(command, False, 'config-file', 'the config file', extra=('--config', other))

    def test_the_order_is_saved_then_user_file_then_config_file_then_variable_then_typed(self):
        self.defaults(host_gateway=False)
        other = self.root / 'team.json'
        other.write_text(json.dumps({'schema': 1, 'host_gateway': True}))
        self.check('run', True, 'config-file', 'the config file', extra=('--config', other))
        self.check('run', False, 'environment', 'the environment', extra=('--config', other), environment={'PI_LAB_HOST_GATEWAY': 'no'})
        self.check('run', True, 'environment', 'the environment', environment={'PI_LAB_HOST_GATEWAY': '1'})
        self.check('run', True, 'command-line', None, extra=('--host-gateway',))
        # true in the user file is a layer and not the saved mapping
        self.defaults(host_gateway=True)
        self.check('run', True, 'user-file', 'the user file')

    def test_the_saved_mapping_counts_only_where_it_counts_without_defaults(self):
        (self.root / 'endpoint.json').write_text(json.dumps(self.stored()))
        for command in ('run', 'preflight'):
            with self.subTest(command=command):
                done = self.runtime(command, '--endpoint', self.root / 'endpoint.json', '--lock-file', self.root / 'lease2')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual({mapped(argv) for _, argv in self.launches()}, {False})
                record = json.loads(done.stdout)['cli_defaults'] if command == 'preflight' else self.summary()['cli_defaults']
                self.assertEqual((record['keys']['host_gateway']['value'], record['keys']['host_gateway']['source']), (False, 'built-in'))
        done = self.runtime('run', '--session', 's1', '--network', 'container:model', '--allow-host-network')
        self.assertEqual({mapped(argv) for _, argv in self.launches()}, {False})
        self.assertEqual(self.summary()['cli_defaults']['keys']['host_gateway']['source'], 'built-in')
        # browser-check takes no endpoint: the saved environment is not its business
        done = self.command('browser-check', '--image', 'pi-agent-tests:core', '--results-dir', self.root / 'bc', '--lock-file',
                            self.root / 'lease3', '--platform', 'linux/arm64')
        self.assertEqual({mapped(argv) for _, argv in self.launches()}, {False} if self.launches() else {False})

    def test_the_dry_run_the_record_and_the_launches_agree(self):
        for extra, environment, wanted, source in (((), {}, True, 'saved-environment'),
                                                   ((), {'PI_LAB_HOST_GATEWAY': '0'}, False, 'environment')):
            with self.subTest(source=source):
                dry = self.runtime('run', '--session', 's1', '--dry-run', '--format', 'json', *extra, **environment)
                self.assertEqual(dry.returncode, 0, dry.stderr)
                document = json.loads(dry.stdout)
                row = document['run']['defaults']['keys']['host_gateway']
                self.assertEqual((row['value'], row['source']), (wanted, source))
                self.assertIs(document['endpoint']['host_gateway'], wanted)
                self.assertEqual({'host.docker.internal:host-gateway' in stage['docker_arguments'] for stage in document['stages']}, {wanted})
                self.assertEqual(self.launches(), [])
                self.check('run', wanted, source, None if False else ('the saved environment' if wanted else 'the environment'),
                           environment=environment)

    def test_defaults_show_names_the_saved_mapping_and_what_switches_it_off(self):
        show = lambda **environment: json.loads(self.command('defaults', 'show', '--format', 'json', **environment).stdout)['keys']['host_gateway']
        row = show()
        self.assertEqual((row['value'], row['source'], row['origin']), (True, 'saved-environment', str(self.config / 'endpoint.json')))
        self.assertIn('env save --host-gateway', row['note'])
        self.assertIn('A `false` in a file', row['note'])
        self.assertNotIn('A value in a file', row['note'])
        row = show(PI_LAB_HOST_GATEWAY='0')
        self.assertEqual((row['value'], row['source']), (False, 'environment'))
        self.defaults(host_gateway=False)
        self.assertEqual(show()['source'], 'user-file')

    def test_the_switch_that_turns_the_layers_off_leaves_the_saved_mapping_alone_and_names_it(self):
        self.defaults(host_gateway=False)
        row = self.check('run', True, 'saved-environment', 'the saved environment', environment={'PI_LAB_NO_DEFAULTS': '1'})
        self.assertEqual(row['origin'], str(self.config / 'endpoint.json'))
        shown = json.loads(self.command('defaults', 'show', '--format', 'json', PI_LAB_NO_DEFAULTS='1').stdout)['keys']['host_gateway']
        self.assertEqual((shown['value'], shown['source']), (True, 'saved-environment'))


class OnePlace(unittest.TestCase):
    """What the three call sites of use_saved_host_gateway share."""

    def namespace(self, **options):
        args = argparse.Namespace(network='bridge', host_gateway=False, **options)
        args._cli_defaults = {'keys': {'host_gateway': {'value': False, 'source': 'built-in', 'origin': None}}}
        return args

    def apply_with(self, args, saved, mapped_value):
        with mock.patch.object(lab_env, 'load_saved', return_value=({'base_url': 'http://host.docker.internal:1/v1'}, saved)), \
                mock.patch.object(lab_env, 'endpoint_path', return_value=Path('/saved/endpoint.json')), \
                mock.patch.object(pi_lab, 'note') as note:
            lab_env.use_saved_host_gateway(args)
        return note

    def test_every_site_decides_the_same_and_updates_the_record(self):
        args = self.namespace()
        note = self.apply_with(args, {'host_gateway': True}, True)
        self.assertTrue(args.host_gateway)
        self.assertEqual(args._cli_defaults['keys']['host_gateway'], {'value': True, 'source': 'saved-environment', 'origin': '/saved/endpoint.json'})
        self.assertIn('the saved environment', note.call_args[0][0])
        # a second call (the dry run calls it again after the gate) changes nothing and says nothing more
        again = self.apply_with(args, {'host_gateway': True}, True)
        again.assert_not_called()

    def test_a_decision_of_a_layer_stands_and_a_namespace_without_a_record_still_works(self):
        args = self.namespace()
        args._host_gateway_decided = True
        self.apply_with(args, {'host_gateway': True}, False)
        self.assertFalse(args.host_gateway)
        self.assertEqual(args._cli_defaults['keys']['host_gateway']['source'], 'built-in')
        bare = argparse.Namespace(network='bridge')  # as the campaign tools and experiments build theirs
        self.apply_with(bare, {'host_gateway': True}, True)
        self.assertTrue(bare.host_gateway)

    def test_a_compiled_plan_fixes_what_layers_say_but_takes_the_saved_mapping_as_it_did(self):
        args = argparse.Namespace(network='bridge', host_gateway=False, op='run', compiled_plan='plan.json')
        keys = cli_defaults.applicable('run', {'host_gateway'})
        self.assertEqual(keys, ['host_gateway'])
        outcome = cli_defaults.Outcome()
        outcome.sources['host_gateway'] = cli_defaults.BUILT_IN  # the layers are ignored for a compiled plan
        self.assertNotIn('_host_gateway_decided', vars(args))
        self.apply_with(args, {'host_gateway': True}, True)
        self.assertTrue(args.host_gateway)

    def test_the_hint_names_the_default_that_made_the_saved_endpoint_unreachable(self):
        args = self.namespace()
        args._host_gateway_decided = True
        args._cli_defaults['keys']['host_gateway'].update(source='user-file')
        saved = ({'base_url': 'http://host.docker.internal:8000/v1'}, {'host_gateway': True})
        endpoint = {'base_url': 'http://host.docker.internal:8000/v1'}
        with mock.patch.object(lab_env, 'load_saved', return_value=saved):
            hint = cli_defaults.mapping_hint(args, endpoint)
            self.assertIn('host.docker.internal', hint)
            self.assertIn('user-file', hint)
            self.assertIn('PI_LAB_HOST_GATEWAY=1', hint)
            self.assertEqual(cli_defaults.mapping_hint(args, {'base_url': 'http://model.example/v1'}), '')
            args.host_gateway = True
            self.assertEqual(cli_defaults.mapping_hint(args, endpoint), '')
            args.host_gateway, args._host_gateway_decided = False, False
            self.assertEqual(cli_defaults.mapping_hint(args, endpoint), '')
            # an endpoint file was named: the saved environment is not in use and the hint does not speak of it
            args._host_gateway_decided, args.endpoint = True, '/some/endpoint.json'
            self.assertEqual(cli_defaults.mapping_hint(args, endpoint), '')
            args.endpoint = None
            self.assertIn('saved environment', cli_defaults.mapping_hint(args, endpoint))
        with mock.patch.object(lab_env, 'load_saved', return_value=(saved[0], {})):
            args._host_gateway_decided = True
            self.assertEqual(cli_defaults.mapping_hint(args, endpoint), '')


if __name__ == '__main__':
    unittest.main()
