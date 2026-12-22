"""The campaign lanes that run registry-inspect, registry-recover and registry-compact.

Planning, the oracles over synthetic records, and the lanes and the later cleanup check over a real
temporary lease and the real command line with a fake docker first on PATH. No Docker, model or
operator state is used.
"""
import contextlib
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools/qualification'), str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime'), str(ROOT / 'tests')]
import experiments
import fake_docker
import indexed
import ownership_registry
import registry_lanes as lanes
import release_contracts
import resources
import test_indexed_qualification as campaign

IMAGE = 'sha256:' + 'a' * 64
NEWEST = release_contracts.RELEASES[-1]
THREE = ['registry-inspect', 'registry-recover', 'registry-compact']


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.fixture = campaign.IntentTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root

    def freeze(self, lease, releases):
        self.fixture.write('images.json', {kind + '-' + release: {'id': IMAGE, 'platform': 'linux/arm64'}
                                           for release in releases for kind in ('core', 'browser')})
        with patch.object(indexed.secret_store, 'default_store', return_value=self.fixture.store), \
                patch.object(indexed.lab, 'command', side_effect=AssertionError('No Docker permitted')), \
                patch.object(indexed.pi_release, 'native', side_effect=AssertionError('No native execution permitted')):
            result = indexed.freeze(self.root / 'intent', self.root / 'profiles.json', self.root / 'images.json', 'fixture', lease, releases)
        manifest = experiments.read_json(self.root / 'intent/manifest.json')
        self.addCleanup(indexed.shutil.rmtree, manifest['private_root'], ignore_errors=True)
        return result, manifest

    def test_the_manifest_for_one_release_plans_the_three_lanes_under_every_ceiling(self):
        result, manifest = self.freeze(str(self.root / 'lease/operation.lock'), [NEWEST])
        self.assertEqual((manifest['registry_lanes'], result['registry_lanes']), (THREE, THREE))
        derived = manifest['launch_derivation']
        self.assertEqual(derived['infrastructure_paths']['registry_lane_workers'], 2)
        self.assertEqual((derived['infrastructure']['containers'], derived['whole']['containers'], derived['whole']['networks']), (15, 747, 98))
        self.assertEqual(manifest['registry_capacity']['new_records_ceiling'], 747 + 98)
        with patch.dict(os.environ):
            indexed.verify(self.root / 'intent')

    def test_the_counts_for_one_and_two_releases_stay_under_the_ceilings(self):
        for count, containers in ((1, 747), (2, 1480)):
            with self.subTest(releases=count):
                whole = indexed.launch_derivation(indexed.matrix(release_contracts.RELEASES[-count:]))['whole']
                self.assertEqual(whole['containers'], containers)
                self.assertLessEqual(whole['containers'], 1600)
                self.assertLessEqual(whole['networks'], 256)
                self.assertLessEqual(whole['containers'] + whole['networks'], ownership_registry.MAX_RECORDS)

    def test_the_shared_lease_plans_no_lane(self):
        result, manifest = self.freeze(None, [NEWEST])
        self.assertEqual((manifest['registry_lanes'], result['registry_lanes']), ([], []))

    def test_a_manifest_that_drops_a_lane_is_refused(self):
        unused, manifest = self.freeze(str(self.root / 'lease/operation.lock'), [NEWEST])
        root = self.root / 'intent'
        manifest['registry_lanes'].pop()
        path = root / 'manifest.json'
        path.chmod(0o600)
        path.write_text(json.dumps(manifest))
        integrity = experiments.read_json(root / 'integrity.json')
        integrity['manifest_sha256'] = indexed.hashlib.sha256(path.read_bytes()).hexdigest()
        indexed.controls.atomic(root / 'integrity.json', integrity)
        with patch.dict(os.environ), self.assertRaisesRegex(ValueError, 'registry lanes changed'):
            indexed.verify(root)

    def test_infrastructure_runs_the_lanes_after_the_owner_loss_lane_and_records_the_archive_in_the_baseline(self):
        import lab_env
        import parallel_contract
        lease = self.root / 'lease/operation.lock'
        unused, manifest = self.freeze(str(lease), [NEWEST])
        order = []

        def step(name):
            return lambda *args, **kwargs: order.append(name)
        patches = [patch.dict(os.environ), patch.object(indexed.shutil, 'which', return_value='/synthetic/docker'),
                   patch.object(lab_env, 'save_environment'), patch.object(lab_env, 'confirm_session'),
                   patch.object(indexed.pi_release, 'native'), patch.object(parallel_contract, 'admit_capacity'),
                   patch.object(indexed.lab, 'admit_image'), patch.object(indexed, 'live_health'),
                   patch.object(indexed, 'infrastructure_routes'), patch.object(indexed, 'infrastructure_old_client'),
                   patch.object(indexed.predecessor, 'infrastructure_overlap'), patch.object(indexed.predecessor, 'infrastructure_cancel'),
                   patch.object(indexed.predecessor, 'infrastructure_owner_loss', side_effect=step('owner-loss')),
                   patch.object(indexed.registry_lanes, 'run', side_effect=lambda lane, *rest: order.append(lane)),
                   patch.object(indexed.predecessor, 'invoke', side_effect=lambda root, label, *rest: order.append(label) or {'exit_code': 0}),
                   patch.object(indexed.registry_lanes, 'archived_records', return_value=[{'launch_id': 'archived-before'}])]
        for name in manifest['images']:
            indexed.controls.atomic(self.root / 'intent' / (name + '.json'), {})
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            indexed.infrastructure(self.root / 'intent')
        self.assertEqual(order[-5:], ['owner-loss', *THREE, 'dom-' + NEWEST])
        self.assertEqual(experiments.read_json(self.root / 'intent/registry-baseline.json')['launch_ids'], ['archived-before'])


def row(number, status='released'):
    return {'schema': 1, 'launch_id': f'00000000-0000-4000-8000-{number:012d}', 'status': status, 'container': f'pi-lab-{number}'}


def synthetic(rows, archive=()):
    """A registry observation, written out by hand rather than with the code of the lanes."""
    files = {'.': {'mode': '0o40700', 'inode': 1, 'size': 64, 'mtime_ns': len(rows), 'sha256': None}}
    for number, item in enumerate(rows, 2):
        files[item['launch_id'] + '.json'] = {'mode': '0o100600', 'inode': number, 'size': 10, 'mtime_ns': 1, 'sha256': item['status']}
    if archive:
        files['released-archive.jsonl'] = {'mode': '0o100600', 'inode': 99, 'size': 10, 'mtime_ns': 2, 'sha256': 'archive'}
    return {'files': files, 'records': {item['launch_id']: item for item in rows}, 'archive': list(archive)}


ADMITTED = {'admitted': True, 'reason': None, 'unreleased': []}


def inspected():
    report = {'document_type': 'registry_inspection', 'status': 'OBSERVED', 'exit_code': 0, 'before': {'total': 2}, 'pending_launch_ids': []}
    return {'before': synthetic([row(1), row(2)]), 'command': {'exit_code': 0, 'report': report}, 'after': synthetic([row(1), row(2)])}


def recovered():
    lost = row(3, 'intent')
    receipt = {'document_type': 'registry_recovery', 'status': 'RECONCILED', 'exit_code': 0, 'invocation_id': 'one', 'reconciliation': 'completed',
               'transitions': [[lost['launch_id'], 'intent', 'released']]}
    return {'retained': [lost['launch_id']], 'before': synthetic([row(1), row(2), lost]), 'receipt': receipt,
            'command': {'exit_code': 0, 'report': {**receipt, 'receipt_persistence': 'confirmed'}},
            'after': synthetic([row(1), row(2), row(3)]), 'containers_absent': True, 'admission': dict(ADMITTED)}


def compacted():
    lost = row(3, 'intent')
    before = synthetic([row(1), row(2), lost])
    after = synthetic([lost], [{**row(number), 'archived_at': '2026-01-01T00:00:00+00:00'} for number in (1, 2)])
    after['files'][lost['launch_id'] + '.json'] = dict(before['files'][lost['launch_id'] + '.json'])

    def report(status, archived, left):
        return {'exit_code': 0, 'report': {'document_type': 'registry_compaction', 'status': status, 'exit_code': 0, 'selected': 2, 'archived': archived,
                                           'already_archived': 0, 'before': {'records': 3}, 'after': {'records': left}}}
    return {'retained': [lost['launch_id']], 'before': before, 'dry_run': report('DRY_RUN', 0, 3), 'after_dry_run': copy.deepcopy(before),
            'command': report('COMPACTED', 2, 1), 'after': after, 'admission': dict(ADMITTED), 'containers_absent': True}


FIRST, SECOND, LOST = (row(number)['launch_id'] for number in (1, 2, 3))


class OracleTests(unittest.TestCase):
    def rejects(self, oracle, expected, cases):
        oracle(expected())
        for name, (change, message) in cases.items():
            with self.subTest(case=name):
                record = expected()
                change(record)
                self.assertNotEqual(record, expected(), 'the case changes nothing')
                with self.assertRaisesRegex(RuntimeError, message):
                    oracle(record)

    def test_inspection(self):
        changed = 'inspection changed the registry'
        self.rejects(lanes.inspect_oracle, inspected, {
            'content': (lambda r: r['after']['files'][FIRST + '.json'].update(sha256='other'), changed),
            'record': (lambda r: r['after']['records'][FIRST].update(container='other'), changed),
            'new file': (lambda r: r['after']['files'].update({'new.json': {}}), changed),
            'removed file': (lambda r: r['after']['files'].pop(FIRST + '.json'), changed),
            'file mode': (lambda r: r['after']['files'][FIRST + '.json'].update(mode='0o100644'), changed),
            'directory mode': (lambda r: r['after']['files']['.'].update(mode='0o40755'), changed),
            'rewritten with the same bytes': (lambda r: r['after']['files'][FIRST + '.json'].update(inode=77), changed),
            'exit code': (lambda r: r['command'].update(exit_code=2), 'did not end as OBSERVED'),
            'blocked': (lambda r: r['command']['report'].update(status='BLOCKED'), 'did not end as OBSERVED'),
            'another registry': (lambda r: r['command']['report']['before'].update(total=1), 'another registry'),
            'empty registry': (lambda r: r.update(before=synthetic([]), after=synthetic([])), 'empty or not healthy'),
            'unhealthy registry': (lambda r: r.update(before=synthetic([row(1, 'quarantined')])), 'empty or not healthy'),
        })

    def test_recovery(self):
        self.rejects(lanes.recover_oracle, recovered, {
            'missing receipt': (lambda r: r.update(receipt=None), 'receipt is missing'),
            'unconfirmed receipt': (lambda r: r['command']['report'].update(receipt_persistence='unconfirmed'), 'receipt is missing'),
            'receipt of another call': (lambda r: r['receipt'].update(invocation_id='two'), 'does not record this recovery'),
            'initial receipt only': (lambda r: r['receipt'].update(status='RUNNING'), 'does not record this recovery'),
            'no transition': (lambda r: r['receipt'].update(transitions=[]), 'other transitions'),
            'nothing retained': (lambda r: r.update(retained=[]), 'No ownership was retained'),
            'already released': (lambda r: r['before']['records'].update({LOST: row(3)}), 'No ownership was retained'),
            'still pending': (lambda r: r['after']['records'].update({LOST: row(3, 'absent')}), 'exactly the recovered records'),
            'another record touched': (lambda r: r['after']['records'][FIRST].update(status='absent'), 'exactly the recovered records'),
            'blocked': (lambda r: r['command'].update(exit_code=2), 'did not end as RECONCILED'),
            'next admission refused': (lambda r: r['admission'].update(admitted=False, reason='host-registry-unsafe'), 'next admission'),
            'container left': (lambda r: r.update(containers_absent=False), 'still there'),
        })

    def test_compaction(self):
        touched = 'touched an unreleased record'
        self.rejects(lanes.compact_oracle, compacted, {
            'archive lacks a released record': (lambda r: r['after']['archive'].pop(0), 'archive lacks a released record'),
            'archived record differs': (lambda r: r['after']['archive'][0].update(container='other'), 'differs from the released record'),
            'no archive time': (lambda r: r['after']['archive'][0].pop('archived_at'), 'differs from the released record'),
            'archived twice': (lambda r: r['after']['archive'].append(r['after']['archive'][0]), 'not one released record'),
            'pending record archived': (lambda r: r['after']['archive'].append({**row(3, 'intent'), 'archived_at': 'now'}), 'not one released record'),
            'pending record changed': (lambda r: r['after']['records'].update({LOST: row(3, 'absent')}), touched),
            'pending file rewritten': (lambda r: r['after']['files'][LOST + '.json'].update(inode=77), touched),
            'pending file mode': (lambda r: r['after']['files'][LOST + '.json'].update(mode='0o100644'), touched),
            'pending record removed': (lambda r: r['after']['records'].pop(LOST), touched),
            'released file left': (lambda r: r['after']['files'].update({FIRST + '.json': {}}), 'left or added another entry'),
            'archive mode': (lambda r: r['after']['files']['released-archive.jsonl'].update(mode='0o100644'), 'not owner-only'),
            'dry run changed a record': (lambda r: r['after_dry_run']['records'][FIRST].update(container='other'), 'dry run changed the registry'),
            'dry run created the archive': (lambda r: r['after_dry_run']['files'].update({'released-archive.jsonl': {}}), 'dry run changed the registry'),
            'dry run changed a mode': (lambda r: r['after_dry_run']['files']['.'].update(mode='0o40755'), 'dry run changed the registry'),
            'dry run count': (lambda r: r['dry_run']['report'].update(selected=1), 'dry run counts'),
            'compaction count': (lambda r: r['command']['report'].update(archived=1), 'compaction counts'),
            'dry run instead of a compaction': (lambda r: r['command']['report'].update(status='DRY_RUN'), 'did not end as COMPACTED'),
            'nothing released': (lambda r: r.update(before=synthetic([row(3, 'intent')])), 'did not hold released records'),
            'nothing retained': (lambda r: r.update(retained=[]), 'did not hold released records'),
            'next admission refused': (lambda r: r['admission'].update(admitted=False), 'next admission'),
            'container left': (lambda r: r.update(containers_absent=False), 'still there'),
        })


# Remembers the containers it runs, so that a lost owner's writer is found, removed and then absent.
DOCKER = '''#!{python} -S
import json, os, runpy, sys
from pathlib import Path
state = Path(os.environ['FAKE_DOCKER_STATE']); args = sys.argv[1:]
held = lambda name: state / ('container-' + name)
if args[:1] == ['run']:
    name = args[args.index('--name') + 1]
    mounts = [dict(part.split('=', 1) for part in args[i + 1].split(',') if '=' in part) | {{'ro': 'readonly' in args[i + 1].split(',')}}
              for i, value in enumerate(args) if value == '--mount']
    labels = dict(args[i + 1].split('=', 1) for i, value in enumerate(args) if value == '--label')
    held(name).write_text(json.dumps([{{'Image': args[args.index('/opt/pi-lab/worker.py') - 1], 'Config': {{'Labels': labels}},
        'Mounts': [{{'Source': os.path.realpath(m['src']), 'Destination': m['dst'], 'RW': not m['ro']}} for m in mounts]}}]))
elif args[:2] == ['container', 'inspect'] and held(args[-1]).exists():
    print(held(args[-1]).read_text())
elif args[:2] == ['network', 'inspect']:
    sys.exit('network ' + args[-1] + ' not found')
elif args[:1] == ['rm']:
    held(args[-1]).unlink(missing_ok=True)
elif args[:1] == ['ps']:
    label = args[-1].split('=', 1)[1].split('=', 1)
    for path in state.glob('container-*'):
        if json.loads(path.read_text())[0]['Config']['Labels'].get(label[0]) == label[1]: print(path.name)
else:
    runpy.run_path({plain!r})
'''


class LaneTests(unittest.TestCase):
    """The lanes over a real lease, the real command line and the real registry code."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='registry-lanes-')
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        bin_dir, self.docker, environment = fake_docker.install(base)
        plain = bin_dir / 'plain'
        (bin_dir / 'docker').rename(plain)
        (bin_dir / 'docker').write_text(DOCKER.format(python=sys.executable, plain=str(plain)))
        (bin_dir / 'docker').chmod(0o755)
        self.root = base / 'campaign'
        self.root.mkdir()
        (base / 'home').mkdir()
        self.lease = base / 'lease/operation.lock'
        self.registry = Path(str(self.lease) + '.registry')
        kept = {key: value for key, value in os.environ.items() if not key.startswith(('PI_', 'XDG_', 'DOCKER_'))}
        changed = patch.dict(os.environ, {**kept, **environment, 'HOME': str(base / 'home'), 'PI_LAB_LOCK_FILE': str(self.lease),
                                          'PYTHONDONTWRITEBYTECODE': '1'}, clear=True)
        changed.start()
        self.addCleanup(changed.stop)
        self.manifest = {'images': {'core-' + NEWEST: {'id': IMAGE}}, 'releases': [NEWEST], 'cleanup_seconds_ceiling': 240}
        indexed.controls.atomic(self.root / 'worker.json', indexed.WORKER)
        indexed.controls.atomic(self.root / 'budget.json', {'phase_deadline': time.monotonic() + 600})
        indexed.controls.atomic(self.root / 'registry-baseline.json', {'launch_ids': []})
        self.private = base / 'private-store'
        with resources.admission_lock(self.lease) as registry:
            for number in range(3):
                record = registry.network_intent(f'pi-lab-network-{number}')
                record['status'] = 'absent'
                registry.write(record)
            registry.write({**record, 'launch_id': str(uuid.uuid4()), 'kind': 'container', 'container': 'pi-lab-gateway', 'image': IMAGE,
                            'private_store': str(self.private)})
        self.seeded = {r['launch_id'] for r in self.records()}

    def records(self):
        return ownership_registry.Registry(self.registry).load()

    def containers(self):
        return sorted(path.name for path in self.docker.glob('container-*'))

    def run_lane(self, lane):
        lanes.run(lane, self.root, self.manifest, dict(os.environ))
        return experiments.read_json(self.root / 'registry-lanes' / (lane + '.json'))

    def cleanup(self):
        return indexed.verify_cleanup(self.root, self.manifest, None)

    def test_the_three_lanes_pass_and_the_later_checks_still_account_for_every_record(self):
        record = self.run_lane('registry-inspect')
        self.assertEqual(record['command']['report']['before']['total'], 4)
        record = self.run_lane('registry-recover')
        self.assertEqual((len(record['retained']), record['receipt']['status']), (1, 'RECONCILED'))
        recovered = record['retained'][0]
        self.assertEqual(self.containers(), [])
        record = self.run_lane('registry-compact')
        lost = record['retained'][0]
        self.assertEqual({line['launch_id'] for line in record['after']['archive']}, self.seeded | {recovered})
        self.assertEqual([r['launch_id'] for r in self.records()], [lost])
        self.assertEqual(self.containers(), [])
        # Two launches, as planned, and the headroom only grows.
        self.assertEqual(indexed.launch_derivation()['infrastructure_paths']['registry_lane_workers'], 2)
        with resources.admission_lock(self.lease) as registry:
            self.assertEqual(registry.require_capacity(845)['retained_records'], 1)
            later = registry.network_intent('pi-lab-network-later')
            later['status'] = 'absent'
            registry.write(later)
        for unused in ('infrastructure', 'A', 'B'):
            self.assertEqual(self.cleanup(), {'confirmed_absent': True, 'registered_resources': 7, 'broker_private_stores_removed': True})
        # An archived record is checked like any other.
        (self.docker / 'container-pi-lab-gateway').write_text('[{}]')
        with self.assertRaisesRegex(RuntimeError, 'Owned absence unconfirmed'):
            self.cleanup()
        (self.docker / 'container-pi-lab-gateway').unlink()
        self.private.mkdir()
        with self.assertRaisesRegex(RuntimeError, 'private store retained'):
            self.cleanup()
        self.private.rmdir()
        archive = self.registry / 'released-archive.jsonl'
        whole = archive.read_bytes()
        archive.write_bytes(b''.join(whole.splitlines(keepends=True)[1:]))
        with self.assertRaisesRegex(RuntimeError, 'missing from the registry and from its archive'):
            self.cleanup()
        archive.write_bytes(whole)
        (self.registry / (lost + '.json')).unlink()
        with self.assertRaisesRegex(RuntimeError, 'missing from the registry and from its archive'):
            self.cleanup()

    def test_records_archived_before_the_campaign_are_not_its_own(self):
        with patch('builtins.print'):
            self.assertEqual(indexed.lab.main(['registry-compact', '--lock-file', str(self.lease)]), 0)
        self.assertEqual({r['launch_id'] for r in lanes.archived_records(self.registry)}, self.seeded)
        indexed.controls.atomic(self.root / 'registry-baseline.json', {'launch_ids': sorted(self.seeded)})
        self.assertEqual(self.cleanup()['registered_resources'], 0)

    def test_a_lane_that_fails_half_way_leaves_no_container_and_no_pending_record(self):
        for lane in ('registry-recover', 'registry-compact'):
            with self.subTest(lane=lane):
                seen = []

                def fail(*args):
                    seen.append(self.containers())
                    raise TimeoutError('synthetic failure')
                with patch.object(lanes, 'command', side_effect=fail), self.assertRaisesRegex(TimeoutError, 'synthetic'):
                    self.run_lane(lane)
                self.assertEqual([len(names) for names in seen], [1])
                self.assertEqual(self.containers(), [])
                self.assertEqual({r['status'] for r in self.records()}, {'released'})
                self.cleanup()

    def test_the_observation_sees_content_new_files_and_modes(self):
        path = self.registry / (sorted(self.seeded)[0] + '.json')
        original = path.read_bytes()

        def content():
            path.write_bytes(original.replace(b'released', b'Released'))
            return lambda: path.write_bytes(original)

        def new_file():
            (self.registry / 'new').write_text('')
            return (self.registry / 'new').unlink

        def mode():
            path.chmod(0o400)
            return lambda: path.chmod(0o600)

        def directory_mode():
            self.registry.chmod(0o500)
            return lambda: self.registry.chmod(0o700)
        for change in (content, new_file, mode, directory_mode):
            with self.subTest(change=change.__name__), patch.object(indexed.predecessor, 'registry_records', return_value=[]):
                before = lanes.current()['files']
                self.assertEqual(lanes.current()['files'], before)
                undo = change()
                try:
                    self.assertNotEqual(lanes.current()['files'], before)
                finally:
                    undo()

    def test_the_owner_loss_lane_still_passes_with_its_two_writers(self):
        indexed.predecessor.infrastructure_owner_loss(self.root, self.manifest)
        self.assertEqual(len(experiments.read_json(self.root / 'owner-loss-ready.json')['containers']), 2)
        self.assertTrue(experiments.read_json(self.root / 'infrastructure-owner-loss.json')['passed'])
        self.assertEqual((self.containers(), {r['status'] for r in self.records()}), ([], {'released'}))


if __name__ == '__main__':
    unittest.main()
