"""Keys are read only from a store of the user alone, and the gateway keeps its private state out of the temporary directory.

tests/fixtures/secret-store-4.11.0.json was written by running `secrets set` of the tag v4.11.0 in a temporary home
(umask 0022): for each case it holds the command and the tree it left, with kinds, modes and contents.
tests/fixtures/gateway-record-4.10.0.json and gateway-record-4.11.0.json were written by running the gateway owner of
those tags with a real launch registry and Docker replaced, up to a ready gateway, and ending the process there: the
registry record and the tree of the private directory, with the paths of that run replaced by {placeholders}.
Every value here is invented, and every test has its own home, state and temporary directory.
"""
import contextlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock
import uuid

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import application_credentials  # noqa: E402
import fake_docker  # noqa: E402
import inference_broker  # noqa: E402
from inference_catalog import Catalog  # noqa: E402
from indexed_contract import IndexedError  # noqa: E402
import outcomes  # noqa: E402
import ownership_registry  # noqa: E402
from parallel_allocator import Allocator  # noqa: E402
import pi_lab as lab  # noqa: E402
import registry_diagnostics  # noqa: E402
import secret_store  # noqa: E402
import stage_control as controls  # noqa: E402
from numeric_server import NumericHTTPServer

FIXTURES = TESTS / 'fixtures'
KEY = 'invented-store-key-0123456789abcdef'
NAME = 'FIXTURE_STORE_API_KEY'
IMAGE = 'sha256:' + 'c' * 64
LIMITS = {'resources': {'cpu_millis': 250, 'memory_mib': 128, 'pids_limit': 64}, 'max_inflight': 1, 'max_pending': 4,
          'queue_wait_seconds': 180, 'request_timeout_seconds': 180}
UPSTREAM = 'invented-upstream-key-0123456789abcdef'


def materialize(root, rows, replace=lambda text: text):
    """Recreate a recorded tree: directories first, then files, then the recorded modes from the leaves up."""
    for row in rows:
        path = root / row['path']
        if row['kind'] == 'directory':
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(replace(row['text']))
    for row in sorted(rows, key=lambda row: -row['path'].count('/')):
        os.chmod(root / row['path'], int(row['mode'], 8))


class Isolated(unittest.TestCase):
    """A home, a state directory and a temporary directory of the test's own; the caller's XDG_* and PI_LAB_* are dropped."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pi-private-state-')
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.home, self.tmp, self.state = self.top / 'home', self.top / 'tmp', self.top / 'state'
        for path in (self.home, self.tmp):
            path.mkdir()
        environment = {k: v for k, v in os.environ.items() if not k.startswith(('XDG_', 'PI_LAB_', 'PI_APP_'))}
        environment.update(HOME=str(self.home), TMPDIR=str(self.tmp), PI_LAB_STATE_DIR=str(self.state))
        environment.pop(NAME, None)
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.use_tmp(self.tmp)

    def use_tmp(self, path):
        """What a process started with TMPDIR=path sees as its temporary directory."""
        os.environ['TMPDIR'] = str(path)
        patcher = mock.patch.object(tempfile, 'tempdir', None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(Path(tempfile.gettempdir()).resolve(), Path(path).resolve())

    def command(self, *argv, stdin=None):
        return fake_docker.run_command_line(list(argv), home=self.home, environment={'TMPDIR': str(self.tmp)}, input=stdin, timeout=60)

    def refused(self, store, name=NAME, *fragments):
        with self.assertRaises(secret_store.SecretError) as caught:
            secret_store.read_value(name, store)
        self.assertEqual(caught.exception.reason, 'secret-store-insecure')
        for fragment in fragments:
            self.assertIn(fragment, str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))
        return str(caught.exception)


class StoreReadTests(Isolated):
    """Criterion 1: a store open to group or others, and a key file swapped for a link, are refused; one the tool made reads."""

    def test_stores_written_by_the_earlier_release_read_normally(self):
        recorded = json.loads((FIXTURES / 'secret-store-4.11.0.json').read_text())
        self.assertEqual(set(recorded['cases']), {'current-name', 'earlier-name', 'secrets-dir'})
        for case, value in recorded['cases'].items():
            with self.subTest(case=case):
                home = self.top / ('home-' + case)
                home.mkdir()
                materialize(home, value['tree'])
                self.home = home
                options = [a.replace('~', str(home)) for a in value['command'][value['command'].index('--stdin') + 1:]]
                done = self.command('secrets', 'status', recorded['name'], *options)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                [status] = json.loads(done.stdout)
                store = [row['path'] for row in value['tree'] if row['kind'] == 'file'][0]
                self.assertEqual(status['store_path'], str(home / store))
                self.assertEqual((status['store_ok'], status['active_source']), (True, 'store'))
                text = [row['text'] for row in value['tree'] if row['kind'] == 'file'][0]
                self.assertEqual(status['fingerprint'], secret_store.fingerprint(text.strip()))
                self.assertEqual(secret_store.read_value(recorded['name'], (home / store).parent), text.strip())

    def test_a_store_written_now_is_owner_only_and_reads(self):
        done = self.command('secrets', 'set', NAME, '--stdin', stdin=KEY + '\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        store = self.home / '.config/pi-agent-test-env/secrets'
        self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((store / NAME).stat().st_mode), 0o600)
        done = self.command('secrets', 'status', NAME)
        self.assertEqual((done.returncode, json.loads(done.stdout)[0]['fingerprint']), (0, secret_store.fingerprint(KEY)))
        self.assertEqual(secret_store.read_value(NAME, store), KEY)

    def test_a_store_open_to_group_or_others_is_refused_with_the_command_that_fixes_it(self):
        store = self.top / 'my keys'
        secret_store.write_secret(NAME, KEY, store)
        for mode in (0o750, 0o705, 0o770, 0o755, 0o701, 0o710):
            with self.subTest(mode=oct(mode)):
                store.chmod(mode)
                self.refused(store, NAME, str(store), f'mode {mode:04o}', f"chmod 700 '{store}'")
                done = self.command('secrets', 'status', NAME, '--secrets-dir', store)
                [status] = json.loads(done.stdout)
                self.assertEqual((done.returncode, status['store_ok'], status['fingerprint']), (3, False, None))
                self.assertIn(f"chmod 700 '{store}'", status['store_error'])
                self.assertEqual(stat.S_IMODE(store.stat().st_mode), mode)  # a read changes nothing
        store.chmod(0o700)
        (store / NAME).chmod(0o640)
        self.refused(store, NAME, 'mode 0640', f"chmod 600 '{store / NAME}'")

    def test_a_key_file_swapped_for_a_symbolic_link_is_refused_by_every_reader(self):
        store = self.top / 'store'
        secret_store.write_secret(NAME, KEY, store)
        elsewhere = self.top / 'elsewhere'
        secret_store.write_secret(NAME, KEY, elsewhere)
        (store / NAME).unlink()
        (store / NAME).symlink_to(elsewhere / NAME)
        self.refused(store, NAME, 'symbolic link', f'secrets set {NAME}')
        with self.assertRaises(secret_store.SecretError):
            secret_store.resolve_secret(NAME, store)
        with self.assertRaises(application_credentials.CredentialError):
            application_credentials.read(NAME, store)
        catalog = Catalog(lambda value: value, self.top / 'catalog', store)
        with self.assertRaises(IndexedError) as caught:
            catalog._secret({'credential': {'source': 'store', 'name': NAME}})
        self.assertEqual(caught.exception.reason, 'credential-unavailable')

    def test_a_linked_store_a_hard_linked_key_and_a_key_of_another_kind_are_refused(self):
        real = self.top / 'real'
        secret_store.write_secret(NAME, KEY, real)
        linked = self.top / 'linked'
        linked.symlink_to(real)
        self.refused(linked, NAME, 'symbolic link', str(linked))
        os.link(real / NAME, self.top / 'second-name')
        self.refused(real, NAME, '2 names')
        (self.top / 'second-name').unlink()
        (real / NAME).unlink()
        os.mkfifo(real / NAME, 0o600)
        self.refused(real, NAME, 'not a regular file')

    def test_a_missing_store_or_key_is_no_key_and_an_unreadable_store_is_not(self):
        self.assertEqual(secret_store.read_value(NAME, self.top / 'absent'), '')
        store = self.top / 'store'
        secret_store.write_secret('OTHER_KEY', KEY, store)
        self.assertEqual(secret_store.read_value(NAME, store), '')
        store.chmod(0o755)  # nothing is read from a store without the key: it stays "no key" (exit 3), as before
        self.assertEqual(secret_store.read_value(NAME, store), '')
        self.refused(store, 'OTHER_KEY', 'mode 0755')
        store.chmod(0o700)
        if os.geteuid() != 0:
            store.chmod(0o000)
            self.addCleanup(store.chmod, 0o700)
            self.refused(store, NAME, 'cannot be read')

    def test_every_secret_read_goes_through_the_one_reader(self):
        store = self.top / 'store'
        secret_store.write_secret(NAME, KEY, store)
        catalog = Catalog(lambda value: value, self.top / 'catalog', store)
        reads = []
        original = secret_store.read_value
        def reader(name, directory=None, **options):
            reads.append(name)
            return original(name, directory, **options)
        with mock.patch.object(secret_store, 'read_value', reader):
            for call in (lambda: secret_store.resolve_secret(NAME, store), lambda: secret_store.read_secret(NAME, store),
                         lambda: application_credentials.read(NAME, store),
                         lambda: catalog._secret({'credential': {'source': 'store', 'name': NAME}})):
                reads.clear()
                value = call()
                self.assertEqual(value[0] if isinstance(value, tuple) else value, KEY)
                self.assertEqual(reads, [NAME])


class StoreWriteTests(Isolated):
    """Criterion 2: an existing directory keeps its mode; a write syncs the file and its directory."""

    def test_secrets_dir_on_an_existing_0755_directory_is_refused_and_keeps_its_mode(self):
        store = self.top / 'shared keys'
        store.mkdir()
        store.chmod(0o755)
        done = self.command('secrets', 'set', NAME, '--stdin', '--secrets-dir', store, stdin=KEY + '\n')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('[secret-store-insecure]', done.stderr)
        self.assertIn(f"mode 0755); run: chmod 700 '{store}'", done.stderr)
        self.assertNotIn(KEY, done.stdout + done.stderr)
        self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o755)
        self.assertEqual(os.listdir(store), [])
        store.chmod(0o700)  # the remedy of the message
        done = self.command('secrets', 'set', NAME, '--stdin', '--secrets-dir', store, stdin=KEY + '\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(secret_store.read_value(NAME, store), KEY)

    def test_a_directory_the_store_creates_is_owner_only_whatever_the_umask(self):
        (self.top / 'new').mkdir()
        previous = os.umask(0o277)
        try:
            path = secret_store.write_secret(NAME, KEY, self.top / 'new' / 'store')
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(secret_store.read_value(NAME, path.parent), KEY)

    def test_a_write_syncs_the_file_and_then_its_directory(self):
        synced = []
        original = os.fsync
        def fsync(fd):
            info = os.fstat(fd)
            synced.append('directory' if stat.S_ISDIR(info.st_mode) else 'file')
            return original(fd)
        with mock.patch.object(os, 'fsync', fsync):
            secret_store.write_secret(NAME, KEY, self.top / 'store')
        self.assertEqual(synced, ['file', 'directory'])
        self.assertEqual(sorted(os.listdir(self.top / 'store')), [NAME])


class Docker:
    """Docker replaced: the gateway starts, answers ready and reports nothing in flight; afterwards it is gone."""

    def __init__(self, at_launch=lambda control: None):
        self.at_launch, self.calls, self.running = at_launch, [], True

    def command(self, argv, **unused):
        self.calls.append(argv)
        if argv[:2] == ['docker', 'run']:
            mount = next(m for m in argv if m.startswith('type=bind,') and ',dst=/opt/pi-control,' in m)
            control = Path(mount.split('src=')[1].split(',')[0])
            config = json.loads((control / 'inference.json').read_text())
            self.at_launch(control)
            controls.atomic(control / 'outbox/gateway-state.json',
                            {'launch_id': config['launch_id'], 'inflight': 0, 'pending': 0, 'uncertain': False})
            return types.SimpleNamespace(stdout='', stderr='', returncode=0)
        if argv[:3] == ['docker', 'container', 'inspect'] and self.running:
            data = {'HostConfig': {'NanoCpus': 250000000, 'Memory': 128 * 1024 ** 2, 'MemorySwap': 128 * 1024 ** 2, 'PidsLimit': 64},
                    'NetworkSettings': {'Ports': {'8080/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '12345'}]}}}
            return types.SimpleNamespace(stdout=json.dumps([data]), returncode=0, stderr='')
        if argv[:3] == ['docker', 'container', 'inspect']:
            return types.SimpleNamespace(stdout='[]', stderr='Error: No such container', returncode=1)
        return types.SimpleNamespace(stdout='', stderr='', returncode=0)


def gateway_owner(registry, docker, runroot):
    """The real gateway owner with the real argument builder and directories; only Docker is replaced."""
    class Lab:
        RUNTIME = lab.RUNTIME
        control_channels = staticmethod(lab.control_channels)
        state_dir = staticmethod(lab.state_dir)
        docker_args = staticmethod(lab.docker_args)
        note_short_key = staticmethod(lambda: None)
        command = staticmethod(docker.command)

        @staticmethod
        def image_info(image, platform):
            return {'id': image}
    args = lab.parser().parse_args(['run', '--platform', 'linux/arm64', '--cpus', '1', '--memory', '512m'])
    args.uid, args.gid = os.getuid(), os.getgid()
    pool = Allocator({'cpu_millis': 2500, 'memory_mib': 3328, 'pids_limit': 1152})
    payload = {'endpoint': {'base_url': 'http://synthetic.invalid/v1', 'model': 'fixture'}, 'upstream_key': UPSTREAM,
               'tokens': {'invented-surrogate-token': 'fixture-trial'}}
    return pool, inference_broker.owner(Lab, args, runroot, registry, pool,
                                        {'cpu_millis': 1000, 'memory_mib': 1536, 'pids_limit': 512}, payload, IMAGE, LIMITS)


@contextlib.contextmanager
def ready():
    @contextlib.contextmanager
    def health(*unused, **ignored):
        yield io.BytesIO(b'{"status":"ready"}')
    with mock.patch.object(inference_broker, 'urlopen', health):
        yield


def start_and_die(registry_root, runroot):
    """In a child process: start a gateway until it is ready, then end the process without any cleanup."""
    docker = Docker()
    registry = ownership_registry.Registry(Path(registry_root), command=docker.command)
    with ready():
        gateway_owner(registry, docker, Path(runroot))[1].__enter__()
    os._exit(0)


class GatewayCase(Isolated):
    def setUp(self):
        super().setUp()
        self.docker = Docker(self.at_launch)
        self.registry_root = self.home / '.local/state/pi-agent-test-env/operation.lock.registry'
        self.runroot = self.top / 'run'
        self.runroot.mkdir()

    def at_launch(self, control):
        pass

    def registry(self):
        return ownership_registry.Registry(self.registry_root, command=self.docker.command)

    def owner(self, registry):
        self.pool, owner = gateway_owner(registry, self.docker, self.runroot)
        return owner

    def crash(self):
        """A process with this test's TMPDIR starts a gateway and dies when it is ready: record and private directory stay."""
        self.registry()  # the owner-only registry directory, as the lease creates it
        script = ('import sys; sys.path.insert(0, sys.argv[1]); import test_private_state as t; '
                  't.start_and_die(sys.argv[2], sys.argv[3])')
        environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
        done = subprocess.run([sys.executable, '-c', script, str(TESTS), str(self.registry_root), str(self.runroot)],
                              env=environment, cwd=self.top, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.docker.running = False
        [record] = self.registry().load()
        return record

    def inference_files(self, root):
        return [path for path in Path(root).rglob('inference.json')]


class GatewayRecoveryTests(GatewayCase):
    """Criterion 3: a record made under one TMPDIR is recovered under another; records of earlier versions still are."""

    def test_a_record_made_under_one_temporary_directory_is_recovered_by_a_process_with_another(self):
        record = self.crash()
        private = Path(record['private_store'])
        gateway = (self.state / 'gateway').resolve()
        self.assertEqual((private.parent, record['private_parent']), (gateway, str(gateway)))
        self.assertTrue((private / 'control/inference.json').is_file())
        other = self.top / 'other-tmp'
        other.mkdir()
        self.use_tmp(other)
        recovered = self.registry().reconcile()
        self.assertEqual([r['launch_id'] for r in recovered], [record['launch_id']])
        self.assertFalse(private.exists())
        self.assertEqual(os.listdir(gateway), [])
        self.assertEqual([r['status'] for r in self.registry().load()], ['released'])

    def legacy(self, release, tmp):
        """The record and private directory that a gateway owner of `release` left in `tmp` when it died."""
        recorded = json.loads((FIXTURES / f'gateway-record-{release}.json').read_text())
        registry = self.registry()
        self.docker.running = False  # the gateway container of that run is gone
        values = {'{tmp}': str(Path(tmp).resolve()), '{private}': 'pi-parallel-gateway-' + release.replace('.', '_') + 'xx',
                  '{launch}': str(uuid.uuid4()), '{registry}': registry.registry_id, '{runroot}': str(self.runroot),
                  '{runtime}': str(lab.RUNTIME)}
        def replace(text):
            for name, value in values.items():
                text = text.replace(name, value)
            return text
        record = json.loads(replace(json.dumps(recorded['record'])))
        self.assertNotIn('private_parent', record)
        private = Path(record['private_store'])
        private.mkdir()
        materialize(private, recorded['private_store'], replace)
        private.chmod(0o700)  # what mkdtemp gave it
        registry.write(record)
        return record, private

    def test_records_of_v4_10_0_and_v4_11_0_in_the_temporary_directory_are_still_recovered(self):
        for release in ('4.10.0', '4.11.0'):
            with self.subTest(release=release):
                record, private = self.legacy(release, self.tmp)
                self.assertTrue((private / 'control/outbox/gateway-state.json').is_file())
                recovered = self.registry().reconcile()
                self.assertEqual([r['launch_id'] for r in recovered], [record['launch_id']])
                self.assertFalse(private.exists())
                self.assertTrue(all(r['status'] == 'released' for r in self.registry().load()))

    def test_a_record_of_an_earlier_version_outside_this_temporary_directory_is_not_deleted(self):
        record, private = self.legacy('4.11.0', self.tmp)
        other = self.top / 'other-tmp'
        other.mkdir()
        self.use_tmp(other)
        with self.assertRaises(ownership_registry.RegistryError) as caught:
            self.registry().reconcile()
        self.assertEqual(registry_diagnostics.snapshot_of(caught.exception).condition, 'unsafe_path')
        self.assertTrue(private.is_dir())

    def test_deletion_is_refused_outside_the_two_places_and_for_a_directory_not_made_by_the_gateway(self):
        record = self.crash()
        private = Path(record['private_store'])
        elsewhere = self.top / 'elsewhere'
        (elsewhere / 'gateway').mkdir(parents=True, mode=0o700)
        linked = self.top / 'linked-state'
        linked.symlink_to(self.state)
        victim = elsewhere / 'gateway' / private.name
        victim.mkdir(mode=0o700)
        cases = {
            'recorded parent elsewhere': {'private_parent': str(elsewhere / 'gateway'), 'private_store': str(victim)},
            'directory outside its recorded parent': {'private_store': str(victim)},
            'link in a component': {'private_store': str(linked / 'gateway' / private.name)},
            'another name': {'private_store': str(private.parent / 'not-a-gateway')},
            'parent of the temporary directory, no recorded parent': {'private_parent': None, 'private_store': str(self.tmp)},
        }
        registry = self.registry()
        for label, change in cases.items():
            with self.subTest(case=label):
                changed = {**record, **change}
                if changed.get('private_parent') is None:
                    changed.pop('private_parent')
                with self.assertRaises(ownership_registry.RegistryError) as caught:
                    ownership_registry.gateway_private_store(changed)
                self.assertEqual(registry_diagnostics.snapshot_of(caught.exception).condition, 'unsafe_path')
        private.chmod(0o750)
        with self.assertRaises(ownership_registry.RegistryError):
            registry.reconcile()
        self.assertTrue(private.is_dir() and victim.is_dir() and self.tmp.is_dir())
        private.chmod(0o700)
        self.assertEqual(len(registry.reconcile()), 1)
        self.assertFalse(private.exists())
        self.assertTrue(victim.is_dir())


class GatewayStateTests(GatewayCase):
    """Criterion 4 and the gateway directory: no key under the temporary directory, and a blocked run writes none."""

    def at_launch(self, control):
        self.seen_at_launch = (self.inference_files(self.tmp), self.inference_files(self.state))

    def test_during_a_parallel_fixture_run_no_inference_json_exists_under_the_temporary_directory(self):
        registry = self.registry()
        with ready(), self.owner(registry) as (inference, factory, cleanup):
            self.assertEqual(self.inference_files(self.tmp), [])
            [inside] = self.inference_files(self.state)
            self.assertEqual(inside.parent.parent.parent, (self.state / 'gateway').resolve())
            self.assertIn(UPSTREAM, inside.read_text())
            self.docker.running = False
        self.assertEqual(self.seen_at_launch[0], [])
        self.assertEqual(len(self.seen_at_launch[1]), 1)
        self.assertEqual(self.inference_files(self.tmp), [])
        self.assertEqual(os.listdir(self.state / 'gateway'), [])
        self.assertEqual([r['status'] for r in registry.load()], ['released'])

    def blocked(self):
        with self.assertRaises(inference_broker.GatewayStateError) as caught, ready():
            with self.owner(self.registry()):
                self.fail('the gateway started')
        self.assertEqual(outcomes.reason_of(caught.exception), 'gateway-state-unusable')
        self.assertIn('no key was written', str(caught.exception))
        self.assertEqual(self.docker.calls, [])
        self.assertEqual(self.inference_files(self.top), [])
        self.assertEqual(self.registry().load(), [])
        self.assertNotIn('gateway', self.pool.records)
        return str(caught.exception)

    def test_a_gateway_directory_open_to_others_blocks_the_run_and_keeps_its_mode(self):
        (self.state / 'gateway').mkdir(parents=True)
        (self.state / 'gateway').chmod(0o755)
        self.assertIn('mode 0755', self.blocked())
        self.assertEqual(stat.S_IMODE((self.state / 'gateway').stat().st_mode), 0o755)

    def test_a_gateway_directory_that_cannot_be_created_blocks_the_run(self):
        self.state.write_text('not a directory')
        self.assertIn('cannot be created', self.blocked())

    def test_a_state_directory_too_long_for_the_paths_below_it_blocks_the_run(self):
        # The private directory itself would still fit below PATH_MAX (1024 on macOS); what goes below it would not.
        length = 950 - len('/gateway') - len(str(self.top))
        parts = ['d' * 200] * (length // 201) + ['e' * (length % 201 - 1)]
        self.state = self.top.joinpath(*parts)
        os.environ['PI_LAB_STATE_DIR'] = str(self.state)
        self.assertEqual(len(str(self.state / 'gateway')), 950)
        self.assertIn('too long', self.blocked())


class ReadinessProbeTests(unittest.TestCase):
    def test_the_readiness_probe_goes_to_the_gateway_and_not_through_a_proxy(self):
        heard = {'gateway': 0, 'proxy': 0}

        def server(role):
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *unused):
                    pass

                def do_GET(self):
                    heard[role] += 1
                    body = b'{"status":"ready"}'
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
            running = NumericHTTPServer(('127.0.0.1', 0), Handler)
            threading.Thread(target=running.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
            self.addCleanup(running.server_close)
            self.addCleanup(running.shutdown)
            return running
        gateway, proxy = server('gateway'), server('proxy')
        address = f'http://127.0.0.1:{proxy.server_port}'
        variables = {k: v for k, v in os.environ.items() if k.lower() not in ('no_proxy', 'http_proxy', 'all_proxy')}
        with mock.patch.dict(os.environ, {**variables, 'http_proxy': address, 'HTTP_PROXY': address}, clear=True):
            with inference_broker.urlopen(f'http://127.0.0.1:{gateway.server_port}/health', timeout=5) as reply:
                self.assertEqual(json.load(reply), {'status': 'ready'})
        self.assertEqual(heard, {'gateway': 1, 'proxy': 0})


if __name__ == '__main__':
    unittest.main()
