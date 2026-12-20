"""When a container of this runner counts as absent: every answer of Docker, for every caller that asks.

Absent needs two facts: the inspect of the recorded name or id did not succeed, and the query for the launch
label succeeded and listed nothing. A live container called absent is leaked; an absent one called live blocks
every later run. The engine here is synthetic: it holds containers with names, labels and ids, and each kind of
answer can be replaced by an error or a timeout. No Docker is called.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import egress  # noqa: E402
import ownership_registry as registry  # noqa: E402
import parallel_dispatch  # noqa: E402
import parallel_native_budget  # noqa: E402
import pi_lab as lab  # noqa: E402

IMAGE = 'sha256:' + 'a' * 64
NAME = 'pi-lab-fixture'
KNOWN = 'Error response from daemon: No such container: '
OTHER = 'Le conteneur est introuvable : '  # no word of the English text is left


def reply(code=0, stdout='', stderr=''):
    return argparse.Namespace(returncode=code, stdout=stdout, stderr=stderr)


class Engine:
    """`docker container inspect`, `ps`, `rm`, `info` over containers that have a name, labels and an id."""

    def __init__(self, missing=KNOWN, query='answer', inspect='answer'):
        self.containers = {}
        self.missing, self.query, self.inspect = missing, query, inspect
        self.calls = []

    def add(self, name, labels, record=None):
        self.containers[name] = {'id': uuid.uuid4().hex * 2, 'labels': labels, 'record': record}
        return self.containers[name]['id']

    def find(self, target):
        return next((name for name, row in self.containers.items() if target in (name, row['id'])), None)

    def __call__(self, argv, timeout=15, required=False):
        self.calls.append(list(argv))
        if argv[1] == 'info':
            return reply(stdout='fixture-daemon\n')
        if argv[1:3] == ['container', 'inspect']:
            if self.inspect == 'timeout':
                raise subprocess.TimeoutExpired(argv, timeout)
            name = self.find(argv[3])
            if name is None:
                return reply(1, '[]\n', self.missing + argv[3] + '\n')
            row = self.containers[name]
            mounts = [{'Source': m['source'], 'Destination': m['target'], 'RW': m['rw']} for m in (row['record'] or {}).get('mounts', [])]
            return reply(stdout=json.dumps([{'Id': row['id'], 'Image': IMAGE, 'Config': {'Labels': row['labels']}, 'Mounts': mounts}]))
        if argv[1] == 'ps':
            # Ask for all states, without a truncated or formatted listing.
            assert argv[:5] == ['docker', 'ps', '--all', '--quiet', '--no-trunc'], argv
            if self.query == 'timeout':
                raise subprocess.TimeoutExpired(argv, timeout)
            if self.query == 'error':
                return reply(1, '', 'Cannot connect to the Docker daemon\n')
            wanted = [value[len('label='):].split('=', 1) for flag, value in zip(argv, argv[1:]) if flag == '--filter']
            ids = [row['id'] + '\n' for row in self.containers.values() if all(row['labels'].get(k) == v for k, v in wanted)]
            return reply(stdout=''.join(ids), stderr='WARNING: the configuration file cannot be read\n' if self.query == 'warning' else '')
        if argv[1] == 'rm':
            name = self.find(argv[-1])
            if name is None:
                return reply(1, '', self.missing + argv[-1] + '\n')
            del self.containers[name]
            return reply(stdout=argv[-1] + '\n')
        raise AssertionError('Unexpected Docker call: ' + ' '.join(argv))


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.serial = 0

    def owner(self, engine, **fields):
        """A registry over `engine` with one launch record."""
        self.serial += 1
        owner = registry.Registry(self.root / f'registry-{self.serial}', engine, mock.Mock())
        owner.bind_daemon('fixture-daemon')
        argv = ['docker', 'run', '--name', NAME, '--mount', f'type=bind,src={self.root}/control,dst=/opt/pi-control,readonly',
                IMAGE, '/opt/pi-lab/worker.py', 'check']
        record, labelled = owner.intent(argv, NAME)
        record.update(fields, status='running')
        owner.write(record)
        self.labels = dict(value.split('=', 1) for flag, value in zip(labelled, labelled[1:]) if flag == '--label')
        return owner, record

    def place(self, engine, record, name=NAME):
        """Start the recorded container; a helper record is bound to its id."""
        identifier = engine.add(name, dict(self.labels), record)
        if record.get('application_helper'):
            record['container_id'] = identifier
        return identifier


# What the inspect says, what the label query says, and whether that proves absence. None: an exception, which
# leaves the record as it was. A container that the inspect finds exists, whatever the query says.
ONE = 'one id'
TABLE = [
    (inspect, query, {'found': False, 'timeout': None}.get(inspect, query in ('empty', 'warning')))
    for inspect in ('found', KNOWN, OTHER, 'Cannot connect to the Docker daemon: ', '', 'timeout')
    for query in ('empty', ONE, 'error', 'timeout', 'warning')]


class TableTests(Fixture):
    def situation(self, inspect, query, **fields):
        """The engine that gives these two answers, with the registry and the record of the launch."""
        engine = Engine(missing=KNOWN if inspect in ('found', 'timeout') else inspect,
                        query='answer' if query in ('empty', ONE) else query, inspect='timeout' if inspect == 'timeout' else 'answer')
        owner, record = self.owner(engine, **fields)
        if inspect == 'found':
            self.place(engine, record)
            if query != ONE:  # a container that lost its label is found by its name
                engine.containers[NAME]['labels'] = {}
        elif query == ONE:
            engine.add('renamed', dict(self.labels), record)
        return engine, owner, record

    def test_the_table_has_every_pair_and_one_proof(self):
        self.assertEqual(len(TABLE), 30)
        self.assertEqual({(i, q) for i, q, proof in TABLE if proof},
                         {(i, q) for i in (KNOWN, OTHER, 'Cannot connect to the Docker daemon: ', '') for q in ('empty', 'warning')})

    def test_a_launch_is_confirmed_absent_only_by_both_facts(self):
        for helper in (False, True):
            for inspect, query, proof in TABLE:
                with self.subTest(helper=helper, inspect=inspect, query=query):
                    fields = {'application_helper': True, 'container_id': 'b' * 64} if helper else {}
                    engine, owner, record = self.situation(inspect, query, **fields)
                    if proof is None:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            owner.confirm_absent(record)
                        self.assertEqual(owner.load()[0]['status'], 'running')
                        continue
                    self.assertIs(owner.confirm_absent(record), proof)
                    self.assertEqual(owner.load()[0]['status'], 'absent' if proof else 'quarantined')
                    self.assertEqual(engine.calls[0][:3], ['docker', 'container', 'inspect'])
                    self.assertEqual(engine.calls[0][3], record['container_id'] if helper else NAME)
                    if inspect == 'found':
                        self.assertEqual(len(engine.calls), 1)
                    else:
                        self.assertEqual(engine.calls[1][5:], ['--filter', f'label={registry.LABEL}={record["launch_id"]}'])

    def test_reconciliation_releases_only_on_both_facts(self):
        for inspect, query, proof in TABLE:
            if inspect == 'found':
                continue  # removal of a found container is tested below
            with self.subTest(inspect=inspect, query=query):
                engine, owner, record = self.situation(inspect, query)
                if proof:
                    owner.reconcile()
                    self.assertEqual(owner.load()[0]['status'], 'released')
                    continue
                with self.assertRaises(registry.RegistryError) as caught:
                    owner.reconcile()
                timed_out = 'timeout' in (inspect, query)
                self.assertEqual(registry.diagnostics.diagnostic(caught.exception)['condition'],
                                 'command_timeout' if timed_out else 'writer_observation_failed')
                self.assertEqual(owner.load()[0]['status'], 'running')
                self.assertFalse([call for call in engine.calls if call[1] == 'rm'])

    def test_a_removed_writer_is_released_only_on_both_facts(self):
        for missing in (KNOWN, OTHER):
            for query, released in (('answer', True), ('error', False), ('timeout', False)):
                with self.subTest(missing=missing, query=query):
                    engine = Engine(missing=missing, query=query)
                    owner, record = self.owner(engine)
                    self.place(engine, record)
                    if released:
                        owner.reconcile()
                    else:
                        with self.assertRaises(registry.RegistryError):
                            owner.reconcile()
                    self.assertEqual(engine.containers, {})
                    self.assertEqual(owner.load()[0]['status'], 'released' if released else 'running')

    def test_a_parallel_worker_that_lost_its_owner_uses_the_same_proof(self):
        for inspect, query, proof in TABLE:
            with self.subTest(inspect=inspect, query=query):
                engine, owner, record = self.situation(inspect, query)
                remote = parallel_dispatch.RemoteAdmission(None, {}, engine)
                with mock.patch.object(remote, 'call', side_effect=parallel_dispatch.ParallelError('owner lost')):
                    if proof is None or (inspect != 'found' and query == 'timeout'):
                        with self.assertRaises(subprocess.TimeoutExpired):
                            remote.confirm_absent(record)
                    else:
                        self.assertIs(remote.confirm_absent(record), proof)

    def test_the_controller_of_a_stopped_worker_uses_the_same_proof(self):
        for inspect, query, proof in TABLE:
            if inspect == 'found':
                continue
            with self.subTest(inspect=inspect, query=query):
                engine, owner, record = self.situation(inspect, query)
                peer = argparse.Namespace(active=record, registry=owner, allocator=argparse.Namespace(), native_budget=None)
                if proof:
                    self.assertTrue(parallel_native_budget.stop_owned_worker(peer))
                    self.assertIsNone(peer.active)
                    continue
                # A query that times out is already an unconfirmed launch; only a silent inspect raises.
                with self.assertRaises(subprocess.TimeoutExpired if inspect == 'timeout' else parallel_dispatch.ParallelError):
                    parallel_native_budget.stop_owned_worker(peer)
                self.assertIs(peer.active, record)
                self.assertFalse([call for call in engine.calls if call[1] == 'rm'])

    def test_an_egress_container_without_a_registry_is_asked_for_by_its_own_labels(self):
        for inspect, query, proof in TABLE:
            with self.subTest(inspect=inspect, query=query):
                engine = Engine(missing=KNOWN if inspect in ('found', 'timeout') else inspect,
                                query='answer' if query in ('empty', ONE) else query, inspect='timeout' if inspect == 'timeout' else 'answer')

                def command(argv, timeout=15, required=False, engine=engine):
                    if argv[1] == 'rm':
                        return reply(1, '', 'removal refused')
                    try:
                        return engine(argv, timeout)
                    except subprocess.TimeoutExpired as exc:
                        raise lab.LabError(str(exc), 'command-failed') from exc
                session = egress.Session(argparse.Namespace(command=command, LabError=lab.LabError), argparse.Namespace(), IMAGE, self.root)
                self.assertIsNone(session.registry)
                name = session.network + '-relay'
                labels = {egress.SESSION_LABEL: session.id, egress.ROLE_LABEL: 'relay'}
                # Another container of the same session must not stand in for this one.
                engine.add(session.network + '-canary', {**labels, egress.ROLE_LABEL: 'canary'})
                if inspect == 'found':
                    # Found by its name alone: without its labels only the inspect says that it is still there.
                    engine.add(name, labels if query == ONE else {})
                elif query == ONE:
                    engine.add('renamed', labels)
                session.containers[name] = None
                self.assertIs(session._remove(name), proof is True)
                self.assertIs(name in session.containers, proof is not True)


class ContainerTests(Fixture):
    def test_a_renamed_container_is_never_absent_and_never_removed_by_guess(self):
        for missing in (KNOWN, OTHER):
            with self.subTest(missing=missing):
                engine = Engine(missing=missing)
                owner, record = self.owner(engine)
                self.place(engine, record)
                engine.containers['somebody-renamed-it'] = engine.containers.pop(NAME)
                self.assertFalse(owner.confirm_absent(record))
                with self.assertRaises(registry.RegistryError):
                    owner.reconcile()
                self.assertEqual(list(engine.containers), ['somebody-renamed-it'])
                self.assertEqual(owner.load()[0]['status'], 'quarantined')
                engine.containers.clear()  # a person removed it
                owner.reconcile()
                self.assertEqual(owner.load()[0]['status'], 'released')

    def test_the_label_of_another_launch_proves_nothing_here(self):
        engine = Engine(missing=OTHER)
        owner, record = self.owner(engine)
        engine.add('other', {registry.LABEL: str(uuid.uuid4())})
        self.assertTrue(owner.confirm_absent(record))

    def test_a_record_without_a_usable_launch_id_stays_unknown(self):
        engine = Engine()
        for value in (None, '', 'not-a-uuid', 7, ['x']):
            with self.subTest(launch_id=value):
                self.assertFalse(registry.launch_absent(engine, {'launch_id': value}, reply(1, '', KNOWN + NAME)))
        self.assertFalse(registry.launch_absent(engine, {}, reply(1, '', KNOWN + NAME)))
        self.assertEqual(engine.calls, [])

    def test_output_that_is_not_text_stays_unknown(self):
        record = {'launch_id': str(uuid.uuid4())}
        self.assertFalse(registry.launch_absent(lambda argv: reply(0, None), record, reply(1, '', KNOWN + NAME)))

    def test_the_builder_carries_no_launch_label_so_its_text_stays_the_proof(self):
        # An empty label query is the rule for a builder, alive or not: it must never count.
        for missing, proof in ((KNOWN, True), (OTHER, False)):
            with self.subTest(missing=missing):
                engine = Engine(missing=missing)
                owner, _ = self.owner(engine)
                record = owner.builder_intent('fixture', IMAGE)
                self.assertIs(owner.confirm_absent(record), proof)
                self.assertEqual([call[1] for call in engine.calls], ['container'])

    def test_a_changed_daemon_is_refused_before_any_container_is_asked_for(self):
        engine = Engine()
        owner, record = self.owner(engine, daemon='another-daemon')
        with self.assertRaises(registry.RegistryError) as caught:
            owner.reconcile()
        self.assertEqual(registry.diagnostics.diagnostic(caught.exception)['condition'], 'daemon_changed')
        self.assertEqual([call[1] for call in engine.calls], ['info'])


FAKE_LAUNCHER = '''#!{python}
import json, os, sys, time
state = {state!r}
argv = sys.argv[1:]
with open(state + '.calls', 'a') as log: log.write(json.dumps(argv) + '\\n')
if argv[0] == 'run':
    time.sleep({delay})
    open(state + '.container', 'w').write(next(v for v in argv if v.startswith('org.pi-agent-test-env.launch=')))
    while os.path.exists(state + '.container'): time.sleep(.02)
    sys.exit(137)
alive = os.path.exists(state + '.container')
if argv[0] == 'ps':
    print('c' * 64 if alive else '', end='')
elif argv[0] == 'rm' and alive:
    os.unlink(state + '.container')
elif not alive:
    sys.stderr.write({missing!r} + argv[-1]); sys.exit(1)
else: print('[]')
'''


class LauncherTests(Fixture):
    """stream_run with a real `docker` command on PATH that creates its container late."""

    def interrupted(self, delay, window):
        state = str(self.root / f'state-{delay}')
        binary = self.root / f'bin-{delay}' / 'docker'
        binary.parent.mkdir()
        binary.write_text(FAKE_LAUNCHER.format(python=sys.executable, state=state, delay=delay, missing=OTHER))
        binary.chmod(0o755)
        owner = registry.Registry(self.root / f'registry-{delay}', lambda argv: lab.command(argv, timeout=15, required=False), mock.Mock())
        argv = ['docker', 'run', '--name', NAME, IMAGE, '/opt/pi-lab/worker.py', 'check']
        token = registry.CURRENT.set(owner)
        self.addCleanup(Path(state + '.container').unlink, missing_ok=True)
        try:
            # The run stops at once, while `docker run` has not created the container yet.
            with mock.patch.dict('os.environ', {'PATH': str(binary.parent) + ':/usr/bin:/bin'}), \
                    mock.patch.object(owner, 'check_cancel', side_effect=KeyboardInterrupt), \
                    mock.patch.object(lab, 'DOCKER_CLEANUP_WINDOW_SECONDS', window):
                with self.assertRaises(KeyboardInterrupt):
                    lab.stream_run(argv, self.root / f'logs-{delay}', 30, NAME)
        finally:
            registry.CURRENT.reset(token)
        calls = [json.loads(line) for line in Path(state + '.calls').read_text().splitlines()]
        return owner.load()[0], json.loads((self.root / f'logs-{delay}/process.json').read_text()), calls, Path(state + '.container')

    def test_a_container_that_appears_during_the_cleanup_is_removed_and_then_absent(self):
        record, process, calls, container = self.interrupted(1.5, 30)
        self.assertFalse(container.exists())
        self.assertEqual((record['status'], process['cleanup_confirmed']), ('absent', True))
        self.assertGreater(len([call for call in calls if call[0] == 'rm']), 1)

    def test_a_launcher_that_is_still_creating_is_never_called_absent(self):
        record, process, calls, container = self.interrupted(60, 2)
        self.assertEqual((record['status'], process['cleanup_confirmed']), ('intent', False))
        self.assertEqual(process['termination_reason'], 'cleanup_error')
        self.assertFalse([call for call in calls if call[0] == 'ps'])


if __name__ == '__main__':
    unittest.main()
