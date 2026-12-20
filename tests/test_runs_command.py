"""`runs list`, `runs show` and `runs prune` on genuine sealed runs in a temporary results directory.

Prune deletes evidence for good, so most of this file is about what it must never delete: every case checks
the whole tree afterwards, not only the names. No test or trial touches the results of this machine: HOME,
XDG, PI_LAB_* and --results-dir are temporary (tests/runs_fixture.py), and no Docker, model or network is used.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import sys
import types
import unittest
from unittest import mock
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runs_fixture as fixtures
from runs_fixture import DAY, Store, tree
import outcomes
import ownership_registry
import pi_lab as lab
import run_store
import runs_command
import stage_control as controls

AS_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0


def failure_lines(err):
    """The start of each failure line on stderr; notes before and after it are not looked at."""
    return [line.split(':')[0] for line in err.splitlines() if re.match(r'(BLOCKED|INCOMPLETE|INTERNAL|INTERRUPTED)\b', line)]


class Case(unittest.TestCase):
    def setUp(self):
        self.top = fixtures.isolate(self)
        self.store = Store(self.top)

    def sealed(self, count=5, start=10):
        """`count` sealed runs, the oldest first, started `start`, `start - 1`, ... days ago."""
        return [self.store.make(age_days=start - index) for index in range(count)]

    def ids(self, document, key='removed'):
        return [row['id'] for row in document[key]]

    def protected(self, document, run):
        rows = {row['id']: row['protected'] for row in document['kept']}
        return rows[run.name]

    def stays(self, runs, before):
        """Every named run has exactly the tree it had before the command."""
        for run in runs:
            self.assertEqual(tree(run), before[run.name], run.name)

    def snapshot(self, runs):
        return {run.name: tree(run) for run in runs}


class AcceptanceTests(Case):
    def fixture_store(self):
        """Five sealed runs, one unsealed run and one sealed run with quarantined records, as in the brief."""
        quarantined = self.store.make(age_days=40)
        old = self.sealed(5, start=30)
        unsealed = self.store.make(age_days=1, unsealed=True)
        self.store.latest(unsealed)
        write_record(self.store, quarantined, 'quarantined')
        return quarantined, old, unsealed

    def test_prune_keep_2_removes_exactly_the_three_oldest_sealed_runs(self):
        quarantined, old, unsealed = self.fixture_store()
        before = self.snapshot([quarantined, unsealed, old[3], old[4]])
        code, document, _, err = self.store.prune('--keep', '2', '--yes')
        self.assertEqual((code, document['status'], err), (0, 'PRUNED', ''), document)
        self.assertEqual(self.ids(document), [run.name for run in old[:3]])
        for run in old[:3]:
            self.assertFalse(run.exists(), run.name)
        self.stays([quarantined, unsealed, old[3], old[4]], before)
        self.assertEqual(self.store.names(), sorted([quarantined.name, unsealed.name, old[3].name, old[4].name, 'latest']))
        self.assertEqual(os.readlink(self.store.results / 'latest'), str(unsealed))
        self.assertEqual(self.protected(document, quarantined), ['registry-pending'])
        self.assertEqual(self.protected(document, unsealed), ['unsealed', 'latest'])

    def test_without_yes_it_removes_nothing_and_lists_the_same_three(self):
        quarantined, old, unsealed = self.fixture_store()
        before = tree(self.store.results)
        for fmt in ('json', 'text'):
            code, document, out, err = self.store.prune('--keep', '2', fmt=fmt)
            self.assertEqual((code, failure_lines(err)), (0, []))
            self.assertEqual(tree(self.store.results), before)
            if fmt == 'json':
                self.assertEqual((document['status'], document['dry_run']), ('DRY_RUN', True))
                self.assertEqual(self.ids(document, 'selected'), [run.name for run in old[:3]])
                self.assertEqual(document['removed'], [])
            else:
                for run in old[:3]:
                    self.assertIn('Would remove ' + run.name, out)
                self.assertIn('Nothing was removed', out)
                self.assertIn(f'Kept {quarantined.name}', out)
        self.assertEqual(tree(self.store.results), before)

    def test_list_json_is_one_valid_document_with_size_and_outcome_of_every_run(self):
        quarantined, old, unsealed = self.fixture_store()
        code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease), '--format', 'json')
        self.assertEqual((code, err), (0, ''))
        document = json.loads(out)
        self.assertEqual(document['document_type'], 'run_list')
        rows = {row['id']: row for row in document['runs']}
        self.assertEqual(sorted(rows), sorted(path.name for path in self.store.results.iterdir() if path.name != 'latest'))
        for run in (quarantined, *old):
            row = rows[run.name]
            self.assertEqual((row['outcome'], row['sealed']), ('PASS', True))
            self.assertEqual(row['size_bytes'], run_store.disk_bytes(run))
            self.assertIs(type(row['size_bytes']), int)
        self.assertEqual((rows[unsealed.name]['sealed'], rows[unsealed.name]['outcome']), (False, 'RUNNING'))
        self.assertIs(type(rows[unsealed.name]['size_bytes']), int)
        starts = [row['started_at'] for row in document['runs'] if row['started_at']]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(out.strip().splitlines()) > 1, True)  # indented, but a single document: json.loads took all of it

    def test_list_text_has_one_line_per_run(self):
        self.sealed(3)
        code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease))
        self.assertEqual((code, failure_lines(err)), (0, []))
        self.assertEqual(len([line for line in out.splitlines() if 'PASS' in line and ' sealed' in line]), 3)
        self.assertTrue(out.startswith('Runs in '))


class SelectionTests(Case):
    def test_without_a_rule_nothing_is_removed_and_the_command_says_why(self):
        runs = self.sealed(3)
        before = tree(self.store.results)
        for options in ((), ('--yes',)):
            code, document, out, err = self.store.prune(*options)
            self.assertEqual((code, document['reason']), (2, 'invalid-arguments'))
        self.assertEqual(tree(self.store.results), before)

    def test_bad_numbers_are_refused_as_arguments(self):
        self.sealed(2)
        before = tree(self.store.results)
        for options in (('--keep', '-1'), ('--keep', 'x'), ('--older-than', '-0.5'), ('--older-than', 'nan'),
                        ('--older-than', 'inf'), ('--keep', '1.5')):
            code, out, err = self.store.cli('runs', 'prune', *options, '--yes', '--lock-file', str(self.store.lease),
                                            '--format', 'json')
            self.assertEqual(code, 2, options)
            self.assertEqual(out, '')
            self.assertEqual(json.loads(err)['reason'], 'invalid-arguments')
        self.assertEqual(tree(self.store.results), before)

    def test_older_than_measures_from_now_and_combines_with_keep(self):
        runs = [self.store.make(age_days=age) for age in (30, 20, 10, 5, 1)]
        self.store.latest(runs[-1])
        code, document, _, _ = self.store.prune('--older-than', '15')
        self.assertEqual(self.ids(document, 'selected'), [runs[0].name, runs[1].name])
        # keep 4 spares all but the oldest, and only that one is also old enough
        code, document, _, _ = self.store.prune('--older-than', '15', '--keep', '2')
        self.assertEqual(self.ids(document, 'selected'), [runs[0].name, runs[1].name])
        code, document, _, _ = self.store.prune('--older-than', '25', '--keep', '1')
        self.assertEqual(self.ids(document, 'selected'), [runs[0].name])
        code, document, _, _ = self.store.prune('--older-than', '15', '--yes')
        self.assertEqual(self.ids(document), [runs[0].name, runs[1].name])
        self.assertEqual(self.store.names(), sorted([*(run.name for run in runs[2:]), 'latest']))

    def test_the_latest_run_is_protected_and_is_not_counted_by_keep(self):
        runs = self.sealed(4)
        self.store.latest(runs[-1])
        code, document, _, _ = self.store.prune('--keep', '1', '--yes')
        # three runs may go; the newest of them is spared, the latest one stays as well
        self.assertEqual(self.ids(document), [runs[0].name, runs[1].name])
        self.assertTrue(runs[2].exists() and runs[3].exists())

    def test_a_broken_latest_link_still_protects_the_run_it_names(self):
        runs = self.sealed(3)
        # The link points to where this run lived before the directory moved: it is broken, and names the run.
        self.store.latest(self.top / 'moved-away' / runs[0].name)
        self.assertFalse((self.store.results / 'latest').exists())
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [runs[1].name, runs[2].name])
        self.assertTrue(runs[0].exists())

    def test_latest_through_another_link_protects_the_run_it_leads_to(self):
        runs = self.sealed(3)
        os.symlink(runs[0], self.top / 'current')  # its name says nothing about the run
        self.store.latest(self.top / 'current')
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [runs[1].name, runs[2].name])
        self.assertEqual(self.protected(document, runs[0]), ['latest'])
        self.assertTrue((runs[0] / 'result.json').exists())

    def test_an_unreadable_latest_protects_everything(self):
        runs = self.sealed(3)
        with mock.patch.object(run_store.os, 'readlink', side_effect=PermissionError(13, 'denied')):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['removed']), (0, []))
        self.assertTrue(all(run.exists() for run in runs))
        self.assertTrue(all(row['protected'] == ['latest-unknown'] for row in document['kept']))

    def test_a_second_prune_has_nothing_left_to_do(self):
        self.sealed(4)
        self.store.prune('--keep', '1', '--yes')
        before = tree(self.store.results)
        code, document, _, _ = self.store.prune('--keep', '1', '--yes')
        self.assertEqual((code, document['status'], document['removed']), (0, 'PRUNED', []))
        self.assertEqual(tree(self.store.results), before)

    def test_a_missing_results_directory_is_empty_and_is_not_created(self):
        for command in (('runs', 'list'), ('runs', 'prune', '--keep', '1', '--yes')):
            code, out, err = self.store.cli(*command, '--lock-file', str(self.store.lease), '--format', 'json')
            self.assertEqual(code, 0, err)
            self.assertFalse(self.store.results.exists())

    def test_other_entries_are_never_touched(self):
        self.sealed(3)
        (self.store.results / 'notes.txt').write_text('mine')
        (self.store.results / 'scratch').mkdir()
        (self.store.results / 'scratch' / 'a').write_text('x')
        (self.store.results / '.pruning-short').mkdir()
        (self.store.results / '.pruning-short' / 'b').write_text('y')
        before = {name: tree(self.store.results / name) for name in ('scratch', '.pruning-short')}
        self.assertTrue(before['.pruning-short'] and before['scratch'])
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(len(document['removed']), 2)  # the third is the latest run
        self.assertEqual((self.store.results / 'notes.txt').read_text(), 'mine')
        self.assertEqual({name: tree(self.store.results / name) for name in before}, before)


class ProtectionTests(Case):
    """A run that may not go survives with every byte, whatever the rules say."""

    def prune_all(self, *extra, expect_removed=()):
        code, document, out, err = self.store.prune('--keep', '0', '--yes', *extra)
        self.assertEqual(code, 0, (document, err))
        self.assertEqual(self.ids(document), [run.name for run in expect_removed])
        return document

    def case(self, name, damage, reason, apply=None):
        """One protected run among two plain old ones."""
        good = self.sealed(2, start=20)
        bad = self.store.make(age_days=30)
        damage(bad)
        self.store.latest(good[-1])
        before = self.snapshot([bad, good[-1]])
        document = self.prune_all(expect_removed=[good[0]])
        self.assertIn(reason, self.protected(document, bad) if bad.name in {r['id'] for r in document['kept']}
                      else [], name)
        self.stays([bad, good[-1]], before)
        return document

    def test_a_damaged_record_is_never_deleted(self):
        def invalid(run):
            (run / 'result.json').write_text('{not json')

        def other_run(run):
            value = json.loads((run / 'result.json').read_text())
            value['run_id'] = str(uuid.uuid4())
            (run / 'result.json').write_text(json.dumps(value))

        def not_sealed(run):
            value = json.loads((run / 'result.json').read_text())
            value['sealed'] = False
            (run / 'result.json').write_text(json.dumps(value))

        def no_start(run):
            value = json.loads((run / 'result.json').read_text())
            value['started_at'] = 'yesterday'
            (run / 'result.json').write_text(json.dumps(value))

        def wrong_type(run):
            value = json.loads((run / 'result.json').read_text())
            value['document_type'] = 'preflight_report'
            (run / 'result.json').write_text(json.dumps(value))

        def old_schema(run):
            value = json.loads((run / 'result.json').read_text())
            value['schema'] = 1
            (run / 'result.json').write_text(json.dumps(value))

        def empty_identity(run):
            (run / 'identity.json').write_text('[]')

        def lost_identity(run):
            (run / 'identity.json').unlink()

        def a_link(run):
            (run / 'result.json').rename(run / 'real-result.json')
            os.symlink('real-result.json', run / 'result.json')

        def too_big(run):
            (run / 'result.json').write_bytes(b' ' * (9 * 1024 * 1024))

        for damage in (invalid, other_run, not_sealed, no_start, wrong_type, old_schema, empty_identity, lost_identity, a_link,
                       too_big):
            with self.subTest(damage.__name__):
                self.setUp()
                self.case(damage.__name__, damage, 'record-damaged')

    def test_an_unsealed_run_is_never_deleted_with_or_without_age(self):
        old = self.store.make(age_days=1, unsealed=True)
        runs = self.sealed(2)
        self.store.latest(runs[-1])
        before = self.snapshot([old])
        code, document, _, _ = self.store.prune('--older-than', '0', '--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [runs[0].name])
        self.stays([old], before)
        self.assertEqual(self.protected(document, old), ['unsealed'])

    def test_a_run_that_is_a_link_is_never_followed_or_deleted(self):
        runs = self.sealed(2)
        elsewhere = self.top / 'elsewhere'
        elsewhere.mkdir()
        real = self.store.make(age_days=50)
        shutil.move(str(real), elsewhere / real.name)
        os.symlink(elsewhere / real.name, self.store.results / real.name)
        self.store.latest(runs[-1])
        before = tree(elsewhere)
        code, document, _, _ = self.store.prune('--keep', '0', '--older-than', '0', '--yes')
        self.assertEqual(self.ids(document), [runs[0].name])
        self.assertEqual(tree(elsewhere), before)
        self.assertTrue((self.store.results / real.name).is_symlink())
        self.assertEqual(self.protected(document, self.store.results / real.name)[:1], ['link'])

    def test_a_link_inside_a_run_is_removed_and_never_followed(self):
        outside = self.top / 'outside'
        (outside / 'deep').mkdir(parents=True)
        (outside / 'deep' / 'precious').write_text('mine')
        os.link(outside / 'deep' / 'precious', self.top / 'second-name')
        run = self.store.make(age_days=20, files={'workspace/data': 'x'})
        os.symlink(outside, run / 'workspace' / 'dir-link')
        os.symlink(outside / 'deep' / 'precious', run / 'workspace' / 'file-link')
        os.symlink('..', run / 'workspace' / 'up')
        os.link(outside / 'deep' / 'precious', run / 'workspace' / 'hard')
        keep = self.store.make(age_days=1)
        self.store.latest(keep)
        before = tree(outside)
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [run.name])
        self.assertFalse(run.exists())
        self.assertEqual(tree(outside), before)
        self.assertEqual((outside / 'deep' / 'precious').read_text(), 'mine')
        self.assertTrue(keep.exists())

    @unittest.skipIf(AS_ROOT, 'root owns everything it reads')
    def test_a_run_of_another_owner_is_protected(self):
        runs = self.sealed(2)
        self.store.latest(runs[-1])
        with mock.patch.object(run_store.os, 'geteuid', return_value=os.geteuid() + 1):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['removed']), (0, []))
        self.assertTrue(all('other-owner' in row['protected'] for row in document['kept']))
        self.assertTrue(all(run.exists() for run in runs))

    def test_a_run_inside_an_experiment_is_protected(self):
        runs = self.sealed(2)
        self.store.latest(runs[-1])
        value = json.loads((runs[0] / 'result.json').read_text())
        value['experiment_id'], value['trial_id'] = str(uuid.uuid4()), 'trial-1'
        (runs[0] / 'result.json').write_text(json.dumps(value))
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(document['removed'], [])
        self.assertEqual(self.protected(document, runs[0]), ['experiment'])

    def test_a_results_directory_of_an_experiment_is_protected_as_a_whole(self):
        experiment = Store(self.top, 'experiment/runs')
        runs = [experiment.make(age_days=day) for day in (9, 8)]
        (self.top / 'experiment' / 'experiment.json').write_text('{}')
        before = tree(experiment.results)
        code, document, _, _ = experiment.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['removed']), (0, []))
        self.assertEqual(tree(experiment.results), before)
        self.assertTrue(all('experiment' in row['protected'] for row in document['kept']))

    def test_pending_and_quarantined_registry_records_protect_a_run(self):
        for status in ('intent', 'running', 'absent', 'quarantined'):
            with self.subTest(status):
                self.setUp()
                old, plain = self.store.make(age_days=30), self.sealed(2, start=20)
                self.store.latest(plain[-1])
                write_record(self.store, old, status)
                before = self.snapshot([old])
                code, document, _, _ = self.store.prune('--keep', '0', '--yes')
                self.assertEqual(self.ids(document), [plain[0].name])
                self.assertEqual(self.protected(document, old), ['registry-pending'])
                self.stays([old], before)

    def test_a_released_record_protects_nothing_but_an_owner_proof_record_does(self):
        old, plain = self.store.make(age_days=30), self.sealed(1, start=20)
        self.store.latest(plain[-1])
        write_record(self.store, old, 'released')
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [old.name])
        old = self.store.make(age_days=30)
        self.store.latest(plain[-1])
        write_record(self.store, old, 'released', application_helper=True)
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.protected(document, old), ['registry-pending'])
        self.assertTrue(old.exists())

    def test_a_registry_that_cannot_be_read_protects_every_run_of_its_lease(self):
        runs = self.sealed(3)
        self.store.latest(runs[-1])
        registry = Path(str(self.store.lease) + '.registry')
        registry.mkdir(mode=0o700, exist_ok=True)
        (registry / 'stray.txt').write_text('not a record')
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['removed']), (0, []))
        self.assertTrue(all('registry-unknown' in row['protected'] for row in document['kept']))
        self.assertTrue(all(run.exists() for run in runs))

    def test_an_unfinished_or_unreadable_apply_protects_a_run(self):
        runs = self.sealed(4)
        self.store.latest(runs[-1])
        (runs[0] / 'apply.json').write_text(json.dumps({'status': 'APPLYING'}))
        (runs[1] / 'apply.json').write_text('{damaged')
        (runs[2] / 'apply.json').write_text(json.dumps({'status': 'APPLIED'}))
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [runs[2].name])
        self.assertEqual(self.protected(document, runs[0]), ['applying'])
        self.assertEqual(self.protected(document, runs[1]), ['applying'])

    def test_a_run_whose_supervisor_holds_its_lease_is_protected(self):
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        other = self.top / 'other-lease'
        record_lease(old, other)
        with hold(other):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
            self.assertEqual((code, document['removed']), (0, []))
            self.assertEqual(self.protected(document, old), ['supervisor-active'])
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [old.name])

    @unittest.skipIf(AS_ROOT, 'root reads a lease of mode 0')
    def test_a_lease_that_cannot_be_examined_protects_the_run(self):
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        other = self.top / 'unreadable-lease'
        other.write_text('')
        os.chmod(other, 0)
        record_lease(old, other)
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(document['removed'], [])
        self.assertIn('lease-unknown', self.protected(document, old))
        os.chmod(other, 0o600)
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [old.name])

    def test_a_held_host_lease_stops_prune_and_removes_nothing(self):
        runs = self.sealed(3)
        before = tree(self.store.results)
        with hold(self.store.lease):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
            self.assertEqual((code, document['reason']), (2, 'host-admission-busy'))
            self.assertEqual(json.loads(err)['reason'], 'host-admission-busy')
            code, document, out, err = self.store.prune('--keep', '0')
            self.assertEqual((code, document['selected']), (0, []))
            self.assertTrue(all('supervisor-active' in row['protected'] for row in document['kept']))
        self.assertEqual(tree(self.store.results), before)

    def test_a_missing_host_lease_stops_prune_and_removes_nothing(self):
        self.sealed(2)
        self.store.lease.unlink()
        before = tree(self.store.results)
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['reason']), (2, 'admission-lock-unavailable'))
        self.assertEqual(tree(self.store.results), before)
        self.assertFalse(self.store.lease.exists(), 'prune never creates the lease')

    def test_a_renamed_or_copied_run_is_protected_and_so_is_its_original(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        copy = self.store.results / str(uuid.uuid4())
        shutil.copytree(runs[0], copy, symlinks=True)
        renamed = self.store.results / 'keep-this-one'
        shutil.copytree(runs[1], renamed, symlinks=True)
        shutil.rmtree(runs[1])
        before = self.snapshot([copy, renamed])
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        # The original still carries its identity, so it is the one run that may go.
        self.assertEqual(self.ids(document), [runs[0].name])
        self.stays([copy, renamed], before)
        self.assertEqual(self.protected(document, copy), ['identity-mismatch'])

    def test_a_moved_results_directory_is_still_pruned(self):
        runs = self.sealed(3, start=20)
        moved = self.top / 'moved-results'
        self.store.results.rename(moved)
        self.store.results = moved
        code, document, _, _ = self.store.prune('--keep', '1', '--yes')
        # `latest` pointed into the old place and so names the newest run only by its last component
        self.assertEqual(self.ids(document), [runs[0].name])

    def test_runs_that_start_after_now_or_whose_times_disagree_are_protected(self):
        runs = self.sealed(4, start=20)
        self.store.latest(runs[-1])
        self.store.start(runs[0], -3)
        value = json.loads((runs[1] / 'result.json').read_text())
        value['finished_at'] = '2000-01-01T00:00:00+00:00'
        (runs[1] / 'result.json').write_text(json.dumps(value))
        os.utime(runs[2] / 'result.json', (1, 1))
        before = self.snapshot(runs[:3])
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(document['removed'], [])
        for run in runs[:3]:
            self.assertEqual(self.protected(document, run), ['clock'])
        self.stays(runs[:3], before)

    def test_a_clock_that_went_back_protects_the_runs_it_has_not_reached(self):
        runs = self.sealed(3, start=3)
        self.store.latest(runs[-1])
        back = types.SimpleNamespace(time=lambda: runs_start(runs[0]) - 10 * DAY, strftime=runs_command.time.strftime,
                                     gmtime=runs_command.time.gmtime)
        before = tree(self.store.results)
        with mock.patch.object(runs_command, 'time', back):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['removed']), (0, []))
        self.assertEqual(tree(self.store.results), before)
        self.assertTrue(all('clock' in row['protected'] for row in document['kept']))
        # with the right time the same command removes the two that are not the latest
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(self.ids(document), [runs[0].name, runs[1].name])

    def test_a_directory_that_is_deeper_than_the_limit_is_refused_untouched(self):
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        deep = old / 'workspace'
        depth = 0
        fd = os.open(deep, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for _ in range(run_store.MAX_DEPTH + 5):
                os.mkdir('d', dir_fd=fd)
                child = os.open('d', os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
        finally:
            os.close(fd)
        before = tree(old)
        code, document, _, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['removed']), (0, []))
        self.assertEqual(self.protected(document, old), ['unreadable-tree'])
        self.assertEqual(tree(old), before)
        self.assertTrue((old / 'result.json').exists())

    def test_a_tree_that_cannot_be_read_when_the_removal_starts_is_refused_untouched(self):
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        before = tree(old)
        real = run_store.walk

        def strict_fails(fd, strict=False):
            if strict:
                raise run_store.StoreError('a directory of the tree is another file system (a mount)', 'other-device')
            return real(fd, strict)
        with mock.patch.object(run_store, 'walk', side_effect=strict_fails):
            code, document, _, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['failed']), (0, 'PRUNED', []))
        self.assertEqual([row['id'] for row in document['skipped']], [old.name])
        self.assertEqual(tree(old), before)
        self.assertTrue((old / 'result.json').exists())


class InterruptionTests(Case):
    def test_an_interrupt_between_two_runs_leaves_whole_runs_or_none(self):
        runs = self.sealed(4, start=20)
        self.store.latest(runs[-1])
        real = run_store.remove_run
        calls = []

        def interrupted(context, chosen, done):
            calls.append(chosen.name)
            if len(calls) == 2:
                # The signal arrives while the second run is being removed: it is held until that run is gone.
                os.kill(os.getpid(), signal.SIGINT)
            return real(context, chosen, done)
        with mock.patch.object(run_store, 'remove_run', side_effect=interrupted):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(code, 130)
        self.assertEqual(document['status'], 'INTERRUPTED')
        self.assertEqual([row['id'] for row in document['removed']], [runs[0].name])
        # the interrupt came before the second run started its removal, so it is whole
        for run in runs[1:]:
            self.assertTrue(run.exists() and (run / 'result.json').exists(), run.name)
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])

    def test_a_signal_during_one_removal_is_held_until_that_run_is_gone(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        real = run_store.remove_contents
        fired = []

        def slow(fd):
            if not fired:
                fired.append(True)
                os.kill(os.getpid(), signal.SIGINT)
            return real(fd)
        with mock.patch.object(run_store, 'remove_contents', side_effect=slow):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(code, 130)
        self.assertEqual([row['id'] for row in document['removed']], [runs[0].name])
        self.assertFalse(runs[0].exists())
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])
        self.assertTrue(runs[1].exists() and (runs[1] / 'result.json').exists())

    def test_a_removal_that_dies_half_way_leaves_nothing_that_looks_sealed(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        real = run_store._unlink
        seen = []

        def dying(fd, name, directory=False):
            seen.append(name)
            if len(seen) == 3:
                raise PermissionError(13, 'denied')
            return real(fd, name, directory)
        with mock.patch.object(run_store, '_unlink', side_effect=dying):
            code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['reason']), (2, 'INCOMPLETE', 'prune-incomplete'))
        (failure,) = document['failed']
        self.assertEqual(failure['error'], 'partial')
        husk = self.store.results / failure['left']
        self.assertTrue(husk.is_dir() and failure['left'].startswith('.pruning-'))
        self.assertFalse((husk / 'result.json').exists())
        self.assertFalse((husk / 'identity.json').exists())
        self.assertFalse(runs[0].exists())
        # it is no run any more: list does not show it, and says what waits
        code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease), '--format', 'json')
        listed = json.loads(out)
        self.assertNotIn(runs[0].name, [row['id'] for row in listed['runs']])
        self.assertEqual(listed['partial_removals'], [failure['left']])
        # the next prune finishes it
        code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['partial_finished']), (0, [failure['left']]))
        self.assertFalse(husk.exists())
        self.assertTrue(runs[2].exists())

    def test_a_run_that_becomes_latest_while_prune_works_is_left_alone(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        real = run_store.remove_run
        calls = []

        def moving(context, chosen, done):
            calls.append(chosen.name)
            if len(calls) == 2:
                self.store.latest(Path(chosen.path))  # a new run published itself as latest, by name of this one
            return real(context, chosen, done)
        with mock.patch.object(run_store, 'remove_run', side_effect=moving):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status']), (0, 'PRUNED'))
        self.assertEqual([row['id'] for row in document['removed']], [runs[0].name])
        self.assertEqual([row['id'] for row in document['skipped']], [runs[1].name])
        self.assertTrue(runs[1].exists())

    def test_a_run_that_is_sealed_or_changed_after_the_selection_is_left_alone(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        real = run_store.remove_run

        def changing(context, chosen, done):
            if chosen.name == runs[1].name:
                (runs[1] / 'apply.json').write_text(json.dumps({'status': 'APPLYING'}))
            return real(context, chosen, done)
        with mock.patch.object(run_store, 'remove_run', side_effect=changing):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual([row['id'] for row in document['skipped']], [runs[1].name])
        self.assertTrue((runs[1] / 'result.json').exists())

    def test_a_name_replaced_by_a_link_after_the_selection_is_not_followed(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        outside = self.top / 'outside'
        outside.mkdir()
        (outside / 'precious').write_text('mine')
        real = run_store.remove_run

        def swapping(context, chosen, done):
            if chosen.name == runs[1].name:
                moved = self.top / 'parked'
                runs[1].rename(moved)
                os.symlink(outside, runs[1])
            return real(context, chosen, done)
        with mock.patch.object(run_store, 'remove_run', side_effect=swapping):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((outside / 'precious').read_text(), 'mine')
        self.assertTrue(runs[1].is_symlink())
        self.assertTrue((self.top / 'parked' / 'result.json').exists())
        self.assertEqual([row['id'] for row in document['skipped']], [runs[1].name])


class RefusalTests(Case):
    """Every step of a removal that the system can refuse: nothing is lost, and the report says what happened."""

    def setup_runs(self, count=4):
        runs = self.sealed(count, start=20)
        self.store.latest(runs[-1])
        return runs

    def failed(self, document):
        return {row['id']: row for row in document['failed']}

    @unittest.skipIf(AS_ROOT, 'root may write to any directory')
    def test_a_results_directory_that_cannot_be_written_fails_every_run_and_tries_them_all(self):
        runs = self.setup_runs(4)
        before = tree(self.store.results)
        os.chmod(self.store.results, 0o500)
        self.addCleanup(os.chmod, self.store.results, 0o700)
        code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['reason']), (2, 'INCOMPLETE', 'prune-incomplete'))
        self.assertEqual(json.loads(err)['reason'], 'prune-incomplete')
        self.assertEqual(sorted(self.failed(document)), sorted(run.name for run in runs[:3]))
        self.assertEqual({row['error'] for row in document['failed']}, {'EACCES'})
        self.assertEqual(document['removed'], [])
        self.assertEqual(tree(self.store.results), before)
        self.assertEqual([row for row in document['failed'] if 'left' in row], [])

    def test_a_rename_that_is_refused_leaves_the_run_whole_and_the_others_are_still_tried(self):
        runs = self.setup_runs(4)
        real = os.rename

        def refuse_first(source, target, **kw):
            if source == runs[0].name and str(target).startswith('.pruning-'):
                raise OSError(5, 'input/output error')
            return real(source, target, **kw)
        before = self.snapshot(runs)
        with mock.patch.object(run_store.os, 'rename', side_effect=refuse_first):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status']), (2, 'INCOMPLETE'))
        self.assertEqual(self.failed(document)[runs[0].name]['error'], 'EIO')
        self.assertEqual(self.ids(document), [runs[1].name, runs[2].name])
        self.stays([runs[0], runs[3]], before)
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])

    def test_a_seal_that_cannot_be_removed_gives_the_run_its_name_back(self):
        runs = self.setup_runs(3)
        real = os.unlink

        def refuse_seal(name, **kw):
            if name == 'result.json':
                raise PermissionError(1, 'operation not permitted')
            return real(name, **kw)
        before = self.snapshot(runs)
        with mock.patch.object(run_store.os, 'unlink', side_effect=refuse_seal):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, {row['error'] for row in document['failed']}), (2, {'EPERM'}))
        self.assertEqual(document['removed'], [])
        self.stays(runs, before)
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])

    def hidden_whole(self, break_step):
        """A prune where the step `break_step` fails and the rename back fails too. Returns (runs, before, document)."""
        runs = self.setup_runs(4)
        before = self.snapshot(runs)
        real_rename, real_unlink, real_fstat = os.rename, os.unlink, os.fstat
        state = {'renamed': False}

        def rename(source, target, **kw):
            if str(target).startswith('.pruning-'):
                state['renamed'] = True
                return real_rename(source, target, **kw)
            raise OSError(5, 'input/output error')  # every rename back

        def unlink(name, **kw):
            if name == 'result.json' and break_step == 'seal':
                raise PermissionError(1, 'operation not permitted')
            return real_unlink(name, **kw)

        def fstat(fd):
            if state['renamed'] and break_step == 'identity':
                state['renamed'] = False
                raise OSError(5, 'input/output error')
            return real_fstat(fd)
        with mock.patch.object(run_store.os, 'rename', side_effect=rename), \
                mock.patch.object(run_store.os, 'unlink', side_effect=unlink), \
                mock.patch.object(run_store.os, 'fstat', side_effect=fstat):
            code, document, _, err = self.store.prune('--keep', '1', '--yes')
        self.assertEqual((code, document['reason']), (2, 'prune-incomplete'))
        return runs, before, document

    def test_a_run_that_cannot_be_put_back_stays_whole_and_hidden_and_the_next_prune_restores_it(self):
        for step in ('seal', 'identity'):
            with self.subTest(step):
                self.setUp()
                runs, before, document = self.hidden_whole(step)
                rows = [row for row in document['failed'] if 'left' in row]
                self.assertEqual(len(rows), 2, document['failed'])  # both runs that were selected
                for row in rows:
                    husk = self.store.results / row['left']
                    self.assertTrue((husk / 'result.json').exists() and (husk / 'identity.json').exists())
                    self.assertEqual(row['error'], 'partial')
                self.assertFalse(runs[0].exists() or runs[1].exists())
                # nothing was lost: no later command takes it for a half removed run
                code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease), '--format', 'json')
                self.assertEqual(len(json.loads(out)['partial_removals']), 2)
                code, document, _, _ = self.store.prune('--keep', '5', '--yes')
                self.assertEqual((code, sorted(document['partial_restored'])), (0, sorted([runs[0].name, runs[1].name])))
                self.assertEqual(document['removed'], [])
                self.stays(runs, before)
                self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])

    def test_a_directory_that_cannot_be_removed_at_the_end_is_hidden_without_its_seal(self):
        runs = self.setup_runs(4)
        real = os.rmdir

        def refuse(name, **kw):
            if str(name).startswith('.pruning-'):
                raise OSError(16, 'busy')
            return real(name, **kw)
        with mock.patch.object(run_store.os, 'rmdir', side_effect=refuse):
            code, document, _, _ = self.store.prune('--keep', '1', '--yes')
        self.assertEqual({row['error'] for row in document['failed']}, {'partial'})
        for row in document['failed']:
            self.assertEqual(sorted(path.name for path in (self.store.results / row['left']).iterdir()), [])
        code, document, _, _ = self.store.prune('--keep', '1', '--yes')
        self.assertEqual((code, len(document['partial_finished'])), (0, 2))

    def test_an_error_while_a_run_is_looked_at_again_or_read_is_one_failed_row_and_the_others_go_on(self):
        for target in ('examine', 'walk'):
            with self.subTest(target):
                self.setUp()
                runs = self.setup_runs(4)
                real = getattr(run_store, target)
                before = self.snapshot([runs[1], runs[3]])
                with mock.patch.object(run_store, target, side_effect=self.raiser(target, runs[1], real)):
                    code, document, _, _ = self.store.prune('--keep', '0', '--yes')
                self.assertEqual((code, self.failed(document)[runs[1].name]['error']), (2, 'EIO'))
                self.assertEqual(self.ids(document), [runs[0].name, runs[2].name])
                self.stays([runs[1], runs[3]], before)

    def raiser(self, target, run, real):
        identity = os.stat(run).st_ino

        def raising(*args, **kw):
            if target == 'examine':
                if args[0] == run.name and args[2:] == () and kw.get('measure', True) is False:
                    raise OSError(5, 'input/output error')
            elif kw.get('strict') or (len(args) > 1 and args[1]):
                if os.fstat(args[0]).st_ino == identity:
                    raise OSError(5, 'input/output error')
            return real(*args, **kw)
        return raising

    def test_a_listing_that_fails_is_a_blocked_command_and_removes_nothing(self):
        runs = self.setup_runs(3)
        before = tree(self.store.results)
        with mock.patch.object(run_store.os, 'listdir', side_effect=OSError(5, 'input/output error')):
            code, document, _, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)['status'], 'BLOCKED')
        self.assertEqual(tree(self.store.results), before)


class LinkRepairTests(Case):
    """A directory of ours that its owner cannot open is repaired by name only while the name is still that directory."""

    def swapped(self, follow_supported):
        outside = self.top / 'outside'
        outside.mkdir()
        os.chmod(outside, 0o500)
        self.addCleanup(os.chmod, outside, 0o700)
        parent = self.top / 'parent'
        parent.mkdir()
        locked = parent / 'locked'
        locked.mkdir()
        info = os.lstat(locked)
        fd = os.open(parent, run_store.OPEN_DIR)
        self.addCleanup(os.close, fd)
        real_open = os.open
        swapped = []

        def swapping(path, flags, *args, **kw):
            if path == 'locked' and not swapped:
                swapped.append(True)
                raise PermissionError(13, 'denied')  # the first open is refused, as for a closed directory
            return real_open(path, flags, *args, **kw)
        # between the lstat and the repair the name becomes a link to the outside directory
        locked.rename(self.top / 'moved')
        os.symlink(outside, locked)
        supported = set(os.supports_follow_symlinks) if follow_supported else set(os.supports_follow_symlinks) - {os.chmod}
        with mock.patch.object(run_store.os, 'open', side_effect=swapping), \
                mock.patch.object(run_store.os, 'supports_follow_symlinks', supported):
            with self.assertRaises(run_store.StoreError):
                run_store._open_child(fd, 'locked', info, repair=True)
        return outside

    @unittest.skipIf(AS_ROOT, 'root opens every directory')
    def test_a_name_swapped_for_a_link_does_not_change_the_mode_of_its_target(self):
        for follow_supported in (False, True):
            with self.subTest(follow_supported=follow_supported):
                if follow_supported and os.chmod not in os.supports_follow_symlinks:
                    self.skipTest('this platform cannot change the mode of a link itself')
                self.setUp()
                outside = self.swapped(follow_supported)
                self.assertEqual(stat.S_IMODE(os.lstat(outside).st_mode), 0o500)


class CommandLineTests(Case):
    """The real program in a child process, with the same isolation, on the same store."""

    def child(self, *argv, timeout=60):
        import subprocess
        environment = {'PATH': os.environ['PATH'], 'HOME': os.environ['HOME'], 'XDG_STATE_HOME': os.environ['XDG_STATE_HOME'],
                       'PYTHONDONTWRITEBYTECODE': '1'}
        return subprocess.run([sys.executable, str(fixtures.ROOT / 'scripts' / 'pi_lab.py'), *argv,
                               '--results-dir', str(self.store.results)], env=environment, capture_output=True,
                              text=True, timeout=timeout)

    def test_help_lists_the_command_and_its_actions(self):
        import subprocess
        done = subprocess.run([sys.executable, str(fixtures.ROOT / 'scripts' / 'pi_lab.py'), 'runs', '--help'],
                              env={'PATH': os.environ['PATH'], 'HOME': os.environ['HOME'], 'PYTHONDONTWRITEBYTECODE': '1'},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0)
        for word in ('list', 'show', 'prune'):
            self.assertIn(word, done.stdout)

    def test_list_and_prune_through_the_program(self):
        runs = self.sealed(4, start=20)
        self.store.latest(runs[-1])
        lease = ['--lock-file', str(self.store.lease)]
        listed = self.child('runs', 'list', *lease, '--format', 'json')
        self.assertEqual((listed.returncode, listed.stderr), (0, ''))
        self.assertEqual(len(json.loads(listed.stdout)['runs']), 4)
        dry = self.child('runs', 'prune', '--keep', '1', *lease)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn('Would remove', dry.stdout)
        self.assertEqual(len(list(self.store.results.iterdir())), 5)
        done = self.child('runs', 'prune', '--keep', '1', '--yes', *lease, '--format', 'json')
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertEqual(self.ids(json.loads(done.stdout)), [runs[0].name, runs[1].name])
        self.assertEqual(self.store.names(), sorted([runs[2].name, runs[3].name, 'latest']))

    def test_a_signal_to_the_program_removes_whole_runs_only(self):
        import subprocess
        import time
        runs = self.sealed(6, start=20)
        for run in runs:  # enough files that the removal takes a moment
            for number in range(300):
                (run / 'workspace' / f'f{number}').write_text('x')
        self.store.latest(runs[-1])
        before = tree(runs[-1])
        environment = {'PATH': os.environ['PATH'], 'HOME': os.environ['HOME'], 'XDG_STATE_HOME': os.environ['XDG_STATE_HOME'],
                       'PYTHONDONTWRITEBYTECODE': '1'}
        child = subprocess.Popen([sys.executable, str(fixtures.ROOT / 'scripts' / 'pi_lab.py'), 'runs', 'prune', '--keep', '0',
                                  '--yes', '--results-dir', str(self.store.results), '--lock-file', str(self.store.lease),
                                  '--format', 'json'], env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 30
        while time.time() < deadline and len(list(self.store.results.iterdir())) > 6:
            time.sleep(0.001)
        child.send_signal(signal.SIGINT)
        out, err = child.communicate(timeout=60)
        names = [path.name for path in self.store.results.iterdir()]
        self.assertIn(child.returncode, (0, 130), err)
        self.assertEqual([name for name in names if name.startswith('.pruning')], [])
        for run in runs:
            if run.exists():
                self.assertTrue((run / 'result.json').exists() and (run / 'identity.json').exists(), run.name)
        self.assertEqual(tree(runs[-1]), before)


    def test_a_directory_swapped_in_between_the_last_look_and_the_removal_is_not_removed(self):
        runs = self.sealed(3, start=20)
        self.store.latest(runs[-1])
        real = run_store.examine
        swapped = []

        def swapping(name, context, measure=True):
            found = real(name, context, measure)
            if name == runs[1].name and not measure and not swapped:
                swapped.append(True)
                runs[1].rename(self.top / 'parked')
                shutil.copytree(self.top / 'parked', runs[1], symlinks=True)  # same content, another directory
            return found
        with mock.patch.object(run_store, 'examine', side_effect=swapping):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual([row['id'] for row in document['skipped']], [runs[1].name])
        self.assertTrue((runs[1] / 'result.json').exists())
        self.assertTrue((self.top / 'parked' / 'result.json').exists())


class ShowTests(Case):
    def show(self, *argv):
        with mock.patch('run_cleanup.labelled_resources', return_value={'state': 'unknown', 'detail': 'fixture'}):
            return self.store.cli('runs', 'show', *argv)

    def test_show_prints_the_status_view_of_a_run_by_id_latest_or_directory(self):
        runs = self.sealed(2)
        self.store.latest(runs[-1])
        for reference in (runs[0].name, 'latest', str(runs[0])):
            code, out, err = self.show(reference, '--format', 'json')
            self.assertEqual((code, err), (0, ''), reference)
            document = json.loads(out)
            self.assertEqual(document['document_type'], 'run_show')
            self.assertEqual((document['sealed'], document['status']), (True, 'PASS'))
            self.assertEqual(Path(document['run_dir']).resolve(), (runs[-1] if reference == 'latest' else runs[0]).resolve())
        code, out, err = self.show(runs[0].name)
        self.assertIn('=== PI RUN STATUS ===', out)
        self.assertIn(runs[0].name, out)

    def test_show_of_a_missing_run_is_run_not_found_with_one_document(self):
        self.sealed(1)
        code, out, err = self.show(str(uuid.uuid4()), '--format', 'json')
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)['reason'], 'run-not-found')
        self.assertEqual(json.loads(err)['reason'], 'run-not-found')


def runs_start(run):
    import datetime as dt
    return dt.datetime.fromisoformat(json.loads((run / 'result.json').read_text())['started_at']).timestamp()


def write_record(store, run, status, application_helper=False, lease=None):
    """A launch-registry record that names `run`, in the registry that belongs to a lease (default: the store's)."""
    root = Path(str(lease or store.lease) + '.registry')
    registry = ownership_registry.Registry(root)
    identity = json.loads((run / 'identity.json').read_text())
    record = {'schema': 1, 'launch_id': str(uuid.uuid4()), 'generation': str(uuid.uuid4()),
              'registry': registry.registry_id, 'status': status, 'container': 'fixture-container',
              'image': 'sha256:' + 'a' * 64, 'mounts': [], 'binding': {'run_id': identity['run_id']},
              'runroot': str(run), 'created_at': controls.now(), 'owner_pid': 1, 'daemon': None}
    if application_helper:
        record['application_helper'] = True
    registry.write(record)


def record_lease(run, lease, label='setup-9-extra', kind='check'):
    """One more stage of `run`, admitted under `lease`, as stages/*/descriptor.json records it."""
    folder = run / 'stages' / str(uuid.uuid4())
    folder.mkdir(parents=True)
    (folder / 'descriptor.json').write_text(json.dumps({'admission_lock_file': str(lease), 'label': label, 'kind': kind}))


@contextlib.contextmanager
def hold(path):
    """Hold a lease exclusively, as a supervisor does."""
    handle = open(path, 'a+')
    os.chmod(path, 0o600)
    fcntl.flock(handle, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


if __name__ == '__main__':
    unittest.main()
