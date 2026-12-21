"""Every container that runs a child process gets the same small, non-executable /tmp.

Docker is mocked: each test captures the arguments the runner would pass to `docker run`."""
import ast
import contextlib
import itertools
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import egress
import inference_broker
import pi_lab as lab
import resources
import stage_control as controls
from parallel_allocator import Allocator
from test_results import fixture, mocked_suite

IMAGE = 'sha256:' + 'c' * 64
EXPECTED = '/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777'


def has_one_small_tmp(case, argv, label=''):
    """The /tmp mount of the brief: one tmpfs, 256 MiB, no programs, devices or set-uid files."""
    case.assertEqual(argv.count('--tmpfs'), 1, label)
    mount = argv[argv.index('--tmpfs') + 1]
    case.assertEqual(mount, EXPECTED, label)
    target, options = mount.split(':', 1)
    options = dict(item.partition('=')[::2] for item in options.split(','))
    case.assertEqual(target, '/tmp')
    for flag in ('rw', 'nosuid', 'nodev', 'noexec'):
        case.assertIn(flag, options, label)
    case.assertNotIn('exec', options, label)
    case.assertEqual(resources.memory_bytes(options['size']), 256 * 1024 ** 2, label)
    case.assertIn('--read-only', argv, label)
    case.assertLess(argv.index('--tmpfs'), argv.index('/opt/pi-lab/worker.py'), label)
    # The tmpfs is charged to the container's memory, and swap may not stretch that limit.
    case.assertEqual(argv[argv.index('--memory') + 1], argv[argv.index('--memory-swap') + 1], label)


def parse(*extra):
    return lab.parser().parse_args(['run', '--platform', 'linux/arm64', '--cpus', '1', '--memory', '512m', *extra])


class FakeSession:
    """The part of an endpoint-only session that rewrites stage arguments."""
    network = 'pi-fixture-internal'
    mapped_host = None
    dns_override = None
    relay_address = '10.9.0.2'

    def stage_options(self):
        return ['--dns', self.relay_address]

    def stage_arguments(self, argv):
        return egress.Session.stage_arguments(self, argv)


class EveryArgumentShape(unittest.TestCase):
    def test_docker_args_keeps_one_tmp_for_every_option_that_changes_the_launch(self):
        options = [[], ['--profile', 'browser', '--browser-sandbox-policy', 'chromium-userns'],
                   ['--profile', 'browser', '--allow-browser-no-sandbox'],
                   ['--software-webgl'], ['--host-gateway'], ['--pids-limit', '64']]
        count = 0
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            for extra, access, network, key, contained in itertools.product(
                    options, ('rw', 'ro'), ('none', 'bridge', FakeSession.network), (False, True), (False, True)):
                args = parse(*extra)
                args.native_platform = 'linux/arm64'
                if contained:
                    args._egress = FakeSession()
                argv = lab.docker_args(args, IMAGE, top / 'w', top / 'c', top / 's', 'pi-lab-fixture', network,
                                       access=access, key=key)
                has_one_small_tmp(self, argv, str((extra, access, network, key, contained)))
                self.assertEqual('--security-opt' in argv, 'chromium-userns' in extra)
                count += 1
        self.assertEqual(count, 6 * 2 * 3 * 2 * 2)

    def test_the_contained_network_rewrite_leaves_the_mount_alone(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            args = parse(); args._egress = FakeSession()
            argv = lab.docker_args(args, IMAGE, top / 'w', top / 'c', top / 's', 'pi-lab-fixture', FakeSession.network)
            self.assertIn('--dns', argv)  # The rewrite ran.
            has_one_small_tmp(self, argv)


class EveryLaunchPath(unittest.TestCase):
    def test_every_stage_of_a_run_is_started_with_the_tmp_mount(self):
        launched = {}

        def stream(argv, logdir, timeout, name, secret='', stage=None, **kw):
            launched.setdefault(argv[argv.index('/opt/pi-lab/worker.py') + 1], []).append(list(argv))
            logdir.mkdir(parents=True, exist_ok=True)
            (logdir / 'stdout.jsonl').write_text(''); (logdir / 'stderr.log').write_text('')
            return {'exit_code': 0, 'cleanup_confirmed': True}
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            args = fixture(top)
            plan = json.loads(Path(args.plan).read_text())
            plan['setup'] = [{'name': 'prepare', 'argv': ['true']}]
            plan['checks'] = [{'name': 'oracle', 'argv': ['true']}, {'name': 'second', 'argv': ['true']}]
            lab.save(Path(args.plan), plan)
            mocked_suite(stack, stage=stream)
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            self.assertEqual(lab.run_suite(args), 0)
        self.assertTrue({'boundary', 'preflight', 'agent', 'check'} <= set(launched), sorted(launched))
        self.assertGreaterEqual(len(launched['check']), 3)  # Setup and both checks run the same worker operation.
        for operation, argvs in launched.items():
            for argv in argvs:
                with self.subTest(operation=operation):
                    has_one_small_tmp(self, argv, operation)

    def test_the_image_probe_and_the_doctor_check_use_the_mount(self):
        seen = []

        def stream(argv, logdir, timeout, name, *a, **k):
            seen.append(list(argv)); logdir.mkdir(parents=True, exist_ok=True)
            (logdir / 'stdout.jsonl').write_text('{}\n'); (logdir / 'stderr.log').write_text('')
            return {'exit_code': 0, 'cleanup_confirmed': True}
        with tempfile.TemporaryDirectory() as td:
            args = parse(); args.profile = 'core'
            with mock.patch.object(lab, 'stream_run', side_effect=stream), \
                 mock.patch.object(lab, 'image_info', return_value={'id': IMAGE}), \
                 mock.patch.object(lab.Path, 'home', return_value=Path(td)):
                with self.assertRaises(lab.LabError):  # The empty probe report is refused after the launch.
                    lab.probe_image(args, 'fixture')
                lab._tmp_check(args, {'id': IMAGE, 'capabilities': {}})
        self.assertEqual([argv[argv.index('/opt/pi-lab/worker.py') + 1] for argv in seen], ['probe', 'boundary'])
        for argv in seen:
            has_one_small_tmp(self, argv)

    def test_the_shared_inference_gateway_uses_the_mount(self):
        launched = []
        class Registry:
            generation = str(uuid.uuid4())

            def intent(self, argv, name, runroot=None):
                record = {'launch_id': str(uuid.uuid4()), 'container': name, 'status': 'intent'}
                self.records.append(record)
                return record, argv

            def write(self, record):
                pass

            def confirm_absent(self, record):
                return True

            def release(self, record, clean):
                record['status'] = 'released'

            def load(self):
                return self.records

            records = []

        class Lab:
            """The real argument builder, with Docker itself replaced."""
            RUNTIME = lab.RUNTIME
            control_channels = staticmethod(lab.control_channels)
            state_dir = staticmethod(lab.state_dir)
            docker_args = staticmethod(lab.docker_args)

            @staticmethod
            def image_info(image, platform):
                return {'id': image}

            @staticmethod
            def command(argv, **kw):
                if argv[:2] == ['docker', 'run']:
                    launched.append(argv)
                    mount = next(m for m in argv if m.startswith('type=bind,') and ',dst=/opt/pi-control,' in m)
                    control = Path(mount.split('src=')[1].split(',')[0])
                    config = json.loads((control / 'inference.json').read_text())
                    controls.atomic(control / 'outbox/gateway-state.json',
                                    {'launch_id': config['launch_id'], 'inflight': 0, 'pending': 0, 'uncertain': False})
                    return types.SimpleNamespace(stdout='', stderr='', returncode=0)
                data = {'HostConfig': {'NanoCpus': 250000000, 'Memory': 128 * 1024 ** 2, 'MemorySwap': 128 * 1024 ** 2, 'PidsLimit': 64},
                        'NetworkSettings': {'Ports': {'8080/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '12345'}]}}}
                return types.SimpleNamespace(stdout=json.dumps([data]), returncode=0, stderr='')

        limits = {'resources': {'cpu_millis': 250, 'memory_mib': 128, 'pids_limit': 64}, 'max_inflight': 1, 'max_pending': 4,
                  'queue_wait_seconds': 180, 'request_timeout_seconds': 180}
        payload = {'endpoint': {'base_url': 'http://synthetic.invalid/v1', 'model': 'fixture'}, 'upstream_key': 'synthetic-key',
                   'tokens': {'synthetic-surrogate': 'fixture-trial'}}
        pool = Allocator({'cpu_millis': 2500, 'memory_mib': 3328, 'pids_limit': 1152})
        args = parse(); args.uid = 1; args.gid = 1

        @contextlib.contextmanager
        def health(*a, **k):
            yield io.BytesIO(b'{"status":"ready"}')
        with tempfile.TemporaryDirectory() as td, mock.patch.object(inference_broker, 'urlopen', health), \
                mock.patch.dict(os.environ, {'PI_LAB_STATE_DIR': str(Path(td) / 'state')}):
            with inference_broker.owner(Lab, args, Path(td), Registry(), pool,
                                        {'cpu_millis': 1000, 'memory_mib': 1536, 'pids_limit': 512}, payload, IMAGE, limits):
                pass
        self.assertEqual(len(launched), 1)
        has_one_small_tmp(self, launched[0])
        self.assertEqual(launched[0][launched[0].index('--memory') + 1], '128m')


def _launch_sites():
    """Where the runner builds the arguments of `docker run` or `docker create`: (file, function)."""
    sites = set()
    for path in sorted((ROOT / 'scripts').glob('*.py')):
        tree = ast.parse(path.read_text())
        for function in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            compared = {id(c) for n in ast.walk(function) if isinstance(n, ast.Compare) for c in [n.left, *n.comparators]}
            for node in ast.walk(function):
                if not isinstance(node, ast.List) or id(node) in compared or len(node.elts) < 2:
                    continue
                first, second = node.elts[0], node.elts[1]
                if (isinstance(first, ast.Constant) and first.value == 'docker' and isinstance(second, ast.Constant)
                        and second.value in ('run', 'create')) or (
                        isinstance(first, ast.Constant) and first.value == 'docker' and isinstance(second, ast.Starred)):
                    sites.add((path.name, function.name))
    return sites


class LaunchSiteInventory(unittest.TestCase):
    # Everything that runs a model, a tool, a check, a scorer or a browser is built by docker_args.
    # The others start the runner's own first-party helper programs and run no child process of a run.
    CHILD = {('pi_lab.py', 'docker_args')}
    OWN_HELPERS = {('egress.py', '_container'), ('application_client.py', 'start'),
                   ('application_owner_legacy_launchers.py', '_direct_command'),
                   ('application_owner_legacy_launchers.py', '_artifact_command')}

    # Runs `docker` with arguments it is given (inspect, rm, ps); it never builds a launch.
    NOT_A_LAUNCH = {('run_cleanup.py', '_docker')}

    def test_no_new_place_builds_a_container_launch_unclassified(self):
        sites = _launch_sites()
        self.assertTrue(self.CHILD <= sites, sites)
        unknown = sites - self.CHILD - self.OWN_HELPERS - self.NOT_A_LAUNCH
        self.assertEqual(unknown, set(), 'A new launch site: build it with docker_args, or classify it here after review')

    def test_every_caller_of_the_child_builder_is_covered_above(self):
        callers = set()
        for path in sorted((ROOT / 'scripts').glob('*.py')):
            tree = ast.parse(path.read_text())
            for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
                if any(isinstance(n, ast.Call) and getattr(n.func, 'attr', getattr(n.func, 'id', None)) == 'docker_args'
                       for n in ast.walk(function)):
                    callers.add((path.name, function.name))
        # run_preview builds the same arguments for `run --dry-run` and starts no container.
        self.assertEqual(callers - {('pi_lab.py', 'docker_args')}, {
            ('pi_lab.py', 'probe_image'), ('pi_lab.py', 'run_stage'), ('pi_lab.py', '_tmp_check'),
            ('segments.py', 'execute'), ('inference_broker.py', 'owner'),
            ('run_preview.py', 'build'), ('run_preview.py', 'stage_arguments')})


if __name__ == '__main__':
    unittest.main()
