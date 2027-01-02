"""The image contract: the page names what the runner emits, the probe observes it, and the clauses are judged.

Docker is never started. The page is compared with the arguments that `docker_args` and the helpers that add to
them produce, and with the stages that the real command line lists in a dry run. Probe replies are fixtures or
come from the fake `docker` of tests/fake_docker.py."""
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / 'skill'
sys.path[:0] = [str(HERE), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import contract_fixture
import fake_docker
import image_contract
import pi_lab as lab
import release_contracts
import segments
import worker
from contract_fixture import observation, tool
from test_cli_defaults import Isolated

PAGE = (ROOT / 'references/IMAGE-CONTRACT.md').read_text()
IMAGE = 'sha256:' + 'c' * 64
WORKER = '/opt/pi-lab/worker.py'


def section(heading):
    """The text of a `###` section of the page, up to the next heading."""
    match = re.search(r'^### ' + re.escape(heading) + r'\n(.*?)(?=^#{1,3} )', PAGE, re.S | re.M)
    assert match, heading
    return match.group(1)


def first_column(text):
    """Every backticked name in the first cell of each table row."""
    names = set()
    for line in text.splitlines():
        if line.startswith('| `'):
            names |= set(re.findall(r'`([^`]+)`', line.split('|')[1]))
    return names


def emitted(argv, found):
    """Add the option names, variable names, mount targets and tmpfs targets of one `docker run` to `found`."""
    tokens = argv[2:argv.index(WORKER) - 1]
    for index, token in enumerate(tokens):
        if not token.startswith('--'):
            continue
        name, _, _ = token.partition('=')
        found['options'].add(name)
        value = tokens[index + 1] if '=' not in token and index + 1 < len(tokens) else ''
        if name == '--env':
            variable = value.split('=')[0]
            found['env'].add('PI_APP_*' if variable.startswith('PI_APP_') else variable)
        elif name == '--mount':
            found['mounts'].add(re.search(r'dst=([^,]+)', value).group(1))
        elif name == '--tmpfs':
            found['mounts'].add(value.split(':')[0])


class Relay:
    """The part of an endpoint-only session that rewrites stage arguments, with both of its options switched on."""
    network = 'pi-fixture-internal'
    mapped_host = 'host.docker.internal'
    dns_override = True
    relay_address = '10.9.0.2'

    def stage_options(self):
        return ['--add-host', f'{self.mapped_host}:{self.relay_address}', '--dns', self.relay_address]

    def stage_arguments(self, argv):
        import egress
        return egress.Session.stage_arguments(self, argv)


def parse(*extra):
    return lab.parser().parse_args(['run', '--platform', 'linux/arm64', '--cpus', '1', '--memory', '512m', *extra])


class PageNamesWhatTheRunnerEmits(unittest.TestCase):
    """AC1: every option, variable and mount of a container is on the page, and the page names nothing else."""

    def matrix(self):
        found = {'options': set(), 'env': set(), 'mounts': set()}
        variants = [[], ['--profile', 'browser', '--browser-sandbox-policy', 'chromium-userns'],
                    ['--profile', 'browser', '--allow-browser-no-sandbox'], ['--software-webgl'], ['--host-gateway'],
                    ['--pids-limit', '64']]
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            for extra, access, network, key, contained in itertools.product(
                    variants, ('rw', 'ro'), ('none', 'bridge', Relay.network), (False, True), (False, True)):
                args = parse(*extra)
                args.native_platform = 'linux/arm64'
                if contained:
                    args._egress = Relay()
                argv = lab.docker_args(args, IMAGE, top / 'w', top / 'c', top / 's', 'pi-lab-fixture', network,
                                       access=access, key=key)
                # What a stage adds after docker_args: a scorer, the run identity, and an agent's profile and credentials.
                argv[-2:-2] = lab.scorer_mount_arguments(top / 'scorer')
                argv[-2:-2] = lab.stage_identity_arguments('run', 'attempt')
                segments.agent_launch_arguments(argv, ['PI_APP_ALIAS_1'], top / 'profile', 'segment')
                emitted(lab.docker_launch_arguments(argv, top / 'logs'), found)
        return found

    def test_the_options_the_variables_and_the_mounts_are_exactly_the_ones_on_the_page(self):
        found = self.matrix()
        self.assertEqual(found['options'], first_column(section('Docker options')))
        self.assertEqual(found['env'], first_column(section('Environment variables')))
        self.assertEqual(found['mounts'], first_column(section('Mounts')) | {'/tmp'})
        self.assertIn('--tmpfs', found['options'])
        self.assertIn('/tmp', found['mounts'])

    def test_the_stages_of_a_real_dry_run_use_nothing_that_is_not_on_the_page(self):
        names = first_column(section('Docker options')), first_column(section('Environment variables'))
        plan = {'schema': 1, 'required_paths': ['SPEC.md'],
                'setup': [{'name': 'prepare', 'argv': ['true']}],
                'agents': [{'name': 'dev', 'prompt': 'Read it', 'require_tools': ['read']},
                           {'name': 'review', 'prompt': 'Review', 'access': 'ro', 'require_tools': ['read']}],
                'checks': [{'name': 'oracle', 'argv': ['true']}]}
        endpoint = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
                    'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
        kinds = set()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / 'home').mkdir()
            (root / 'project').mkdir()
            (root / 'project/SPEC.md').write_text('x')
            (root / 'secrets').mkdir(mode=0o700)
            (root / 'plan.json').write_text(json.dumps(plan))
            (root / 'endpoint.json').write_text(json.dumps(endpoint))
            _, state, environment = fake_docker.install(root)
            environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
            for extra in ([], ['--profile', 'browser'], ['--network', 'none'], ['--host-gateway'],
                          ['--profile', 'browser', '--software-webgl', '--allow-browser-no-sandbox']):
                done = fake_docker.run_command_line(
                    ['run', '--project', root / 'project', '--plan', root / 'plan.json', '--endpoint', root / 'endpoint.json',
                     '--results-dir', root / 'results', '--lock-file', root / 'lease', '--secrets-dir', root / 'secrets',
                     '--dry-run', '--format', 'json', *extra], home=root / 'home', environment=environment)
                self.assertEqual(done.returncode, 0, done.stderr)
                for stage in json.loads(done.stdout)['stages']:
                    found = {'options': set(), 'env': set(), 'mounts': set()}
                    emitted(stage['docker_arguments'], found)
                    kinds.add(stage['kind'])
                    with self.subTest(stage=stage['label'], extra=extra):
                        self.assertLessEqual(found['options'], names[0])
                        self.assertLessEqual(found['env'], names[1])
                        self.assertLessEqual(found['mounts'], first_column(section('Mounts')) | {'/tmp'})
        self.assertEqual(kinds, {'image-probe', 'boundary', 'preflight', 'browser', 'setup', 'agent', 'check'})

    def test_the_tmp_mount_on_the_page_is_the_one_that_the_runner_uses(self):
        import resources
        self.assertIn(resources.TMP_MOUNT.split(':', 1)[1], section('Docker options'))


class WorkerObservation(unittest.TestCase):
    """The probe reports the identity, the tools with path and mode, and what can be written."""

    def test_a_tool_is_reported_with_its_resolved_path_its_mode_and_its_owner(self):
        with tempfile.TemporaryDirectory() as td:
            real = Path(td) / 'real-tool'
            real.write_text('#!/bin/sh\n')
            real.chmod(0o750)
            (Path(td) / 'linked').symlink_to(real)
            with mock.patch.dict(os.environ, {'PATH': td}):
                seen = worker.observe_tool('linked', 'baseline')
                absent = worker.observe_tool('missing-tool', 'baseline')
            self.assertEqual((seen['path'], seen['resolved'], seen['mode'], seen['owner']),
                             (str(Path(td) / 'linked'), str(real.resolve()), '0750', os.getuid()))
            self.assertTrue(seen['usable'])
            self.assertEqual((absent['path'], absent['usable']), (None, False))

    def test_a_tool_that_this_uid_cannot_run_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as td:
            plain = Path(td) / 'plain'
            plain.write_text('data')
            plain.chmod(0o640)
            with mock.patch.dict(os.environ, {'PATH': td}):
                seen = worker.observe_tool('plain', 'baseline')
            self.assertEqual((seen['mode'], seen['usable']), ('0640', False))

    def test_a_write_is_reported_where_it_succeeds_and_where_it_fails_and_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as td:
            open_dir, locked, missing = Path(td) / 'open', Path(td) / 'locked', Path(td) / 'missing'
            open_dir.mkdir()
            locked.mkdir()
            locked.chmod(0o500)
            try:
                with mock.patch.object(worker, 'CONTRACT_WRITES', (str(open_dir), str(locked), str(missing))):
                    seen = worker.observe_writes()
            finally:
                locked.chmod(0o700)
            self.assertEqual(list(open_dir.iterdir()), [])
            self.assertTrue(seen[str(open_dir)]['written'])
            self.assertEqual(seen[str(missing)], {'written': False, 'error': 'ENOENT'})
            if os.geteuid():
                self.assertEqual(seen[str(locked)], {'written': False, 'error': 'EACCES'})

    def test_the_observation_names_the_identity_every_baseline_tool_and_the_project_tools(self):
        with tempfile.TemporaryDirectory() as td:
            contract = Path(td) / 'environment.json'
            contract.write_text(json.dumps({'schema': 1, 'required_commands': ['make'],
                                            'probes': [{'name': 'go', 'argv': ['go', 'version'], 'timeout_seconds': 5}]}))
            seen = worker.contract_observation('browser', str(contract))
        self.assertEqual(seen['identity']['uid'], os.getuid())
        self.assertIn('passwd_entry', seen['identity'])
        kinds = {(item['kind'], item['name']) for item in seen['tools']}
        self.assertLessEqual({('baseline', name) for name in worker.CONTRACT_TOOLS} | {('baseline', 'chromium')}, kinds)
        self.assertLessEqual({('required-command', 'make'), ('project-probe', 'go')}, kinds)
        self.assertEqual(set(seen['writes']), set(worker.CONTRACT_WRITES))

    def test_a_probe_that_only_observes_reports_the_observation_and_judges_no_tool(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            worker.probe('core', observe_only=True)
        reply = json.loads(out.getvalue())
        self.assertEqual(set(reply), {'uid', 'image_contract'})
        self.assertEqual(reply['uid'], os.getuid())


def probed(caller=None, **fields):
    """What probe_image returns for an image, with the observation of the caller's uid."""
    return {'id': IMAGE, 'reference': 'fixture', 'default_user': fields.pop('default_user', 'node'),
            'capabilities': {'pi': '1.5.2', 'uid': 1000, 'image_contract': caller or observation(), **fields}}


def other_reply(**changes):
    return {'uid': 65534, 'image_contract': observation(65534, **changes)}


class Clauses(unittest.TestCase):
    """AC3: a probe reply that breaks a clause fails it and names the path."""

    def failed(self, document):
        return {clause['id']: clause for clause in document['clauses'] if clause['status'] == 'failed'}

    def test_a_good_image_passes_every_clause_for_both_uids(self):
        document = image_contract.evaluate(probed(), other_reply())
        self.assertEqual(document['violations'], [])
        self.assertEqual(document['uids'], [1000, 65534])
        self.assertEqual({clause['status'] for clause in document['clauses']}, {'passed'})
        self.assertEqual([clause['id'] for clause in document['clauses']],
                         ['platform', 'no-volume', 'no-credential-variables', 'no-reserved-variables', 'python3',
                          'baseline-tools', 'tools-any-uid', 'read-only-root', 'writable-tmp'])
        self.assertTrue(all(clause['remedy'] for clause in document['clauses']))

    def test_a_tool_with_mode_0700_owned_by_root_fails_and_names_its_path_and_mode(self):
        tools = [tool('node', mode='0700', owner=0, path='/usr/local/bin/node') if item['name'] == 'node' else item
                 for item in observation()['tools']]
        document = image_contract.evaluate(probed(observation(tools=tools)))
        failed = self.failed(document)
        self.assertEqual(list(failed), ['tools-any-uid'])
        self.assertIn('/usr/local/bin/node', failed['tools-any-uid']['detail'])
        self.assertIn('0700', failed['tools-any-uid']['detail'])
        self.assertIn('chmod a+rx /usr/local/bin/node', failed['tools-any-uid']['remedy'])
        message = image_contract.violation_message(document)
        self.assertIn('/usr/local/bin/node', message)
        self.assertIn('tools-any-uid', message)

    def test_a_successful_write_to_usr_local_fails_and_names_the_path(self):
        document = image_contract.evaluate(probed(observation(writes={'/usr/local': {'written': True, 'error': None}})))
        failed = self.failed(document)
        self.assertEqual(list(failed), ['read-only-root'])
        self.assertIn('/usr/local', failed['read-only-root']['detail'])
        self.assertIn('/usr/local', image_contract.violation_message(document))

    def test_every_place_that_must_stay_read_only_is_judged_and_tmp_must_take_a_file(self):
        for place in image_contract.READ_ONLY_PLACES:
            with self.subTest(place=place):
                failed = self.failed(image_contract.evaluate(probed(observation(writes={place: {'written': True}}))))
                self.assertIn(place, failed['read-only-root']['detail'])
        failed = self.failed(image_contract.evaluate(probed(observation(writes={'/tmp': {'written': False, 'error': 'EROFS'}}))))
        self.assertEqual(list(failed), ['writable-tmp'])

    def test_a_tool_that_works_for_one_uid_and_not_for_the_other_names_its_path_and_mode(self):
        tools = [tool('git', mode='0750', usable=False) if item['name'] == 'git' else item for item in observation(65534)['tools']]
        failed = self.failed(image_contract.evaluate(probed(), other_reply(tools=tools)))
        self.assertIn('/usr/bin/git', failed['tools-any-uid']['detail'])
        self.assertIn('0750', failed['tools-any-uid']['detail'])
        self.assertIn('65534', failed['tools-any-uid']['detail'])

    def test_a_tool_that_the_other_uid_cannot_even_find_is_named_by_the_path_the_caller_found(self):
        tools = [{**item, 'path': None, 'resolved': None, 'mode': None, 'usable': False} if item['name'] == 'rg' else item
                 for item in observation(65534)['tools']]
        failed = self.failed(image_contract.evaluate(probed(), other_reply(tools=tools)))
        self.assertIn('/usr/bin/rg cannot be found by uid 65534', failed['tools-any-uid']['detail'])

    def test_a_missing_baseline_tool_and_a_missing_python_fail_their_own_clauses(self):
        tools = [item for item in observation()['tools'] if item['name'] not in ('python3', 'rg')]
        failed = self.failed(image_contract.evaluate(probed(observation(tools=tools))))
        self.assertEqual(set(failed), {'python3', 'baseline-tools'})
        self.assertIn('rg is not on PATH', failed['baseline-tools']['detail'])

    def test_a_project_tool_is_judged_like_a_baseline_tool(self):
        tools = observation()['tools'] + [tool('make', mode='0700', kind='required-command')]
        failed = self.failed(image_contract.evaluate(probed(observation(tools=tools))))
        self.assertIn('/usr/bin/make', failed['tools-any-uid']['detail'])

    def test_a_reply_without_the_observation_judges_nothing_as_passed(self):
        image = probed()
        del image['capabilities']['image_contract']
        document = image_contract.evaluate(image)
        self.assertTrue(document['unobserved'])
        self.assertEqual(len(document['violations']), 5)
        self.assertIn('no observation', image_contract.violation_message(document))

    def test_the_default_user_is_information_and_root_is_recognised(self):
        for value, root in (('', True), ('root', True), ('0', True), ('0:0', True), ('node', False), ('1000:1000', False)):
            with self.subTest(user=value):
                document = image_contract.evaluate(probed(default_user=value))
                self.assertEqual(document['default_user'], {'value': value, 'root': root})
                self.assertEqual(document['violations'], [])


class CommandLine(unittest.TestCase):
    """doctor and ensure-image on the real command line, with a fake docker whose probe answers a fixture."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name in ('home', 'secrets'):
            (self.root / name).mkdir(mode=0o700)
        (self.root / 'endpoint.json').write_text(json.dumps({
            'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}))

    def run_command(self, argv, **options):
        """The real command line with a fake docker of its own; returns the process and the fake's state directory."""
        folder = self.root / f'fake-{len(list(self.root.glob("fake-*")))}'
        folder.mkdir()
        _, state, environment = fake_docker.install(folder, **options)
        environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
        return fake_docker.run_command_line(argv, home=self.root / 'home', environment=environment), state

    def doctor(self, **options):
        done, state = self.run_command(['doctor', '--skip-network', '--probe-image', '--endpoint', self.root / 'endpoint.json',
                                        '--lock-file', self.root / 'lease', '--secrets-dir', self.root / 'secrets',
                                        '--format', 'json'], **options)
        return done, {row['check']: row for row in json.loads(done.stdout)['checks']}, state

    def ensure(self, *extra, **options):
        receipt = self.root / f'receipt-{len(list(self.root.glob("receipt-*")))}.json'
        done, state = self.run_command(['ensure-image', '--policy', 'reuse', '--image', 'fixture', '--platform', 'linux/arm64',
                                        '--uid', '1000', '--lock-file', self.root / 'lease', '--receipt', receipt, *extra],
                                       **options)
        return done, receipt, state

    def test_doctor_passes_the_contract_for_both_uids_and_probes_twice(self):
        done, rows, state = self.doctor()
        self.assertEqual(done.returncode, 0, done.stderr)
        row = rows['image-contract']
        self.assertEqual((row['status'], row['uids']), ('ok', [os.getuid(), 65534]))
        self.assertEqual(row['default_user'], {'value': 'node', 'root': False})
        self.assertEqual({clause['status'] for clause in row['clauses']}, {'passed'})
        launches = [item for item in fake_docker.read_lines(state / 'launches.jsonl') if item['operation'][:1] == ['probe']]
        self.assertEqual(['--observe-only' in item['operation'] for item in launches], [False, True])
        users = [item['argv'][item['argv'].index('--user') + 1] for item in launches]
        self.assertEqual(users, [f'{os.getuid()}:{os.getgid()}', '65534:65534'])

    def test_doctor_fails_the_check_for_a_tool_with_mode_0700_and_for_a_write_to_usr_local(self):
        cases = {'a tool of mode 0700': ({'tools': {'node': {'mode': '0700', 'path': '/usr/local/bin/node',
                                                              'resolved': '/usr/local/bin/node', 'usable': False}}}, '/usr/local/bin/node'),
                 'a write to /usr/local': ({'writes': {'/usr/local': True}}, '/usr/local')}
        for name, (change, path) in cases.items():
            with self.subTest(case=name):
                done, rows, _ = self.doctor(contract=json.dumps(change))
                self.assertEqual(done.returncode, 2)
                row = rows['image-contract']
                self.assertEqual((row['status'], row['reason']), ('fail', 'image-contract-violated'))
                self.assertIn(path, row['detail'])
                self.assertTrue(row['remedy'])

    def test_doctor_fails_a_tool_that_only_the_unrelated_uid_cannot_run(self):
        change = {'uid': 65534, 'tools': {'git': {'mode': '0750', 'usable': False}}}
        done, rows, _ = self.doctor(contract=json.dumps(change))
        self.assertEqual(done.returncode, 2)
        self.assertEqual(rows['image-contract']['reason'], 'image-contract-violated')
        self.assertIn('/usr/bin/git', rows['image-contract']['detail'])
        self.assertIn('0750', rows['image-contract']['detail'])

    def test_a_default_user_of_root_is_a_warning_and_never_a_blocker(self):
        done, rows, _ = self.doctor(user='')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(rows['image-contract']['status'], 'warn')
        self.assertEqual(rows['image-contract']['default_user'], {'value': '', 'root': True})
        self.assertEqual(rows['image-contract']['clauses'][-1]['status'], 'passed')

    def test_ensure_image_records_every_clause_in_the_receipt(self):
        done, receipt, _ = self.ensure()
        self.assertEqual(done.returncode, 0, done.stderr)
        recorded = json.loads(receipt.read_text())
        document = recorded['image_contract']
        self.assertEqual(document['violations'], [])
        self.assertEqual({clause['status'] for clause in document['clauses']}, {'passed'})
        self.assertEqual(len(document['clauses']), 9)
        self.assertEqual(recorded['default_user'], 'node')

    def test_ensure_image_refuses_an_image_that_violates_a_clause_and_writes_no_receipt(self):
        for change, path in (({'tools': {'node': {'mode': '0700', 'path': '/usr/local/bin/node', 'resolved': '/usr/local/bin/node'}}},
                              '/usr/local/bin/node'),
                             ({'writes': {'/usr/local': True}}, '/usr/local')):
            with self.subTest(change=change):
                done, receipt, _ = self.ensure(contract=json.dumps(change))
                self.assertEqual(done.returncode, 2)
                self.assertIn('BLOCKED [image-contract-violated]', done.stderr)
                self.assertIn(path, done.stderr)
                self.assertFalse(receipt.exists())


    def test_an_image_that_violates_a_clause_is_refused_under_every_policy_and_never_built_over(self):
        change = json.dumps({'tools': {'node': {'mode': '0700', 'path': '/usr/local/bin/node', 'resolved': '/usr/local/bin/node'}}})
        newest = release_contracts.RELEASES[-1]
        cases = {'no options': [], '--image mine': ['--image', 'mine'],
                 '--policy auto with a pin': ['--policy', 'auto', '--pi-version', newest],
                 '--policy auto with a pin and --image': ['--policy', 'auto', '--pi-version', newest, '--image', 'mine'],
                 '--policy reuse': ['--policy', 'reuse'],
                 '--reuse X --image Y': ['--reuse', 'other:tag', '--image', 'mine']}
        for name, extra in cases.items():
            with self.subTest(case=name):
                receipt = self.root / f'receipt-{len(list(self.root.glob("receipt-*")))}.json'
                done, state = self.run_command(['ensure-image', '--platform', 'linux/arm64', '--uid', '1000',
                                                '--lock-file', self.root / 'lease', '--receipt', receipt, *extra],
                                               contract=change, release=newest)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn('BLOCKED [image-contract-violated]', done.stderr)
                for text in ('tools-any-uid', '/usr/local/bin/node', '0700'):
                    self.assertIn(text, done.stderr)
                self.assertFalse(receipt.exists())
                other = [item['argv'][1:3] for item in fake_docker.read_lines(state / 'other.jsonl')]
                self.assertEqual([item for item in other if item[0] in ('build', 'buildx') or item == ['image', 'tag']], [], other)


def tagged(command):
    """The `docker image tag` calls of a mock of pi_lab.command."""
    return [call.args[0] for call in command.call_args_list if call.args[0][:3] == ['docker', 'image', 'tag']]


class EnsureImageUnits(Isolated):
    """ensure-image with a replaced probe: the build path, the reuse path and the name of a reused image."""

    def args(self, *argv):
        return self.parsed('ensure-image', '--uid', '1000', *argv)

    def test_a_built_image_that_violates_a_clause_is_refused_with_its_reason(self):
        args = self.args('--policy', 'build', '--pi-version', '1.5.2', '--platform', 'linux/arm64')
        bad = probed(observation(writes={'/opt': {'written': True}}), pi='1.5.2')
        with mock.patch.object(lab, 'require_host', return_value={}), mock.patch.object(lab, 'limited_build', return_value={'argv': []}), \
                mock.patch.object(lab, 'probe_image', return_value=bad), mock.patch.object(lab, 'admit_image', return_value={'release': '1.5.2'}):
            with self.assertRaises(lab.LabError) as caught:
                lab.ensure_image(args)
        self.assertEqual(caught.exception.reason, 'image-contract-violated')
        self.assertIn('/opt', str(caught.exception))

    def test_a_reuse_policy_names_the_violated_clause_not_a_missing_image(self):
        args = self.args('--policy', 'reuse', '--platform', 'linux/arm64')
        bad = probed(observation(writes={'/home': {'written': True}}), pi='1.5.2')
        with mock.patch.object(lab, 'require_host', return_value={}), mock.patch.object(lab, 'probe_image', return_value=bad), \
                mock.patch.object(lab, 'admit_image', return_value={'release': '1.5.2'}):
            with self.assertRaises(lab.LabError) as caught:
                lab.ensure_image(args)
        self.assertEqual(caught.exception.reason, 'image-contract-violated')

    def test_an_image_under_the_built_in_name_keeps_that_name_whatever_release_it_carries(self):
        args = self.args('--policy', 'reuse', '--platform', 'linux/arm64')
        self.assertEqual(args.image, lab.DEFAULT_IMAGE)
        older = probed(pi='0.87.1')
        with mock.patch.object(lab, 'require_host', return_value={}), mock.patch.object(lab, 'probe_image', return_value=older), \
                mock.patch.object(lab, 'command') as docker:
            receipt = lab.ensure_image(args)
        docker.assert_not_called()  # no tag is added: `run` takes the image under the built-in name
        self.assertEqual(receipt['alias'], lab.DEFAULT_IMAGE)
        self.assertEqual(receipt['release_contract']['release'], '0.87.1')

    def test_an_image_reused_from_another_name_is_named_after_the_release_it_carries(self):
        args = self.args('--policy', 'reuse', '--reuse', 'old:tag', '--platform', 'linux/arm64')
        older = probed(pi='0.87.1')
        with mock.patch.object(lab, 'require_host', return_value={}), \
                mock.patch.object(lab, 'probe_image', side_effect=[lab.LabError('missing'), older]), \
                mock.patch.object(lab, 'command') as docker:
            receipt = lab.ensure_image(args)
        self.assertEqual(tagged(docker), [['docker', 'image', 'tag', IMAGE, 'pi-agent-tests:core-0.87.1']])
        self.assertEqual(receipt['alias'], 'pi-agent-tests:core-0.87.1')


class Names(Isolated):
    def test_what_ensure_image_tags_for_each_way_of_naming_the_image(self):
        cases = (('an image reused from another name, with --image', ['--reuse', 'old:tag', '--image', 'mine'], '1.5.2', 'mine'),
                 ('an image reused from another name, with a pin', ['--reuse', 'old:tag', '--pi-version', '1.5.2'], '1.5.2',
                  'pi-agent-tests:core-1.5.2'),
                 ('an image reused from another name, with neither', ['--reuse', 'old:tag'], '0.87.1', 'pi-agent-tests:core-0.87.1'))
        for name, extra, release, wanted in cases:
            with self.subTest(case=name):
                args = self.parsed('ensure-image', '--policy', 'reuse', '--uid', '1000', '--platform', 'linux/arm64', *extra)
                with mock.patch.object(lab, 'require_host', return_value={}), \
                        mock.patch.object(lab, 'probe_image', side_effect=[lab.LabError('missing'), probed(pi=release)]), \
                        mock.patch.object(lab, 'command') as docker:
                    receipt = lab.ensure_image(args)
                self.assertEqual(tagged(docker), [['docker', 'image', 'tag', IMAGE, wanted]])
                self.assertEqual(receipt['alias'], wanted)

    def test_a_violating_candidate_ends_the_command_whichever_candidate_it_is(self):
        bad = probed(observation(writes={'/opt': {'written': True}}), pi='1.5.2')
        for name, answers in (('the image that was named', [bad, probed(pi='1.5.2')]),
                              ('the image that was reused', [lab.LabError('missing', 'image-missing'), bad])):
            with self.subTest(violating=name):
                args = self.parsed('ensure-image', '--policy', 'auto', '--pi-version', '1.5.2', '--uid', '1000',
                                   '--platform', 'linux/arm64', '--reuse', 'old:tag', '--image', 'mine')
                with mock.patch.object(lab, 'require_host', return_value={}), mock.patch.object(lab, 'limited_build') as build, \
                        mock.patch.object(lab, 'probe_image', side_effect=answers), mock.patch.object(lab, 'command') as docker:
                    with self.assertRaises(lab.LabError) as caught:
                        lab.ensure_image(args)
                self.assertEqual(caught.exception.reason, 'image-contract-violated')
                build.assert_not_called()
                docker.assert_not_called()


class ImageInfo(unittest.TestCase):
    def test_the_default_user_of_the_image_is_reported(self):
        for configured, expected in (({'User': 'node'}, 'node'), ({}, ''), ({'User': '1000:1000'}, '1000:1000')):
            inspected = [{'Id': IMAGE, 'Os': 'linux', 'Architecture': 'arm64', 'Config': {'Env': [], **configured}}]
            with mock.patch.object(lab, 'inspect_image', return_value=mock.Mock(stdout=json.dumps(inspected))):
                self.assertEqual(lab.image_info('fixture', 'linux/arm64')['default_user'], expected)


if __name__ == '__main__':
    unittest.main()
