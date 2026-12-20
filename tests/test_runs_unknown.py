"""What `runs prune` does with a run of which something cannot be read: it never goes.

A table over every file and directory that the command reads in a run, each made unreadable, truncated, of
another type, a link and missing. Only a part that is missing for a reason that the code can name lets the run
go: no apply.json (nothing was applied), and no stages/ where nothing else in the run says that a stage ran.
HOME, XDG and every path are temporary; no Docker, model or network.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runs_fixture import tree
from test_runs_command import AS_ROOT, Case, hold, record_lease, write_record
import run_store

OTHER_LEASE = 'other-lease'


def unreadable(path):
    os.chmod(path, 0)


def truncated(path):
    path.write_bytes(path.read_bytes()[:7])


def other_type(path):
    """A file becomes a directory, a directory becomes a file."""
    if path.is_dir():
        shutil.rmtree(path)
        path.write_text('x')
    else:
        path.unlink()
        path.mkdir()


def as_link(path):
    target = path.parent / ('real-' + path.name)
    path.rename(target)
    os.symlink(target.name, path)


def missing(path):
    shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()


DAMAGES = {'unreadable': unreadable, 'truncated': truncated, 'other type': other_type, 'link': as_link,
           'missing': missing}
FILE, DIRECTORY = 'file', 'directory'
# The part of a run with stages that may be missing: without apply.json nothing was applied.
MAY_BE_MISSING = ('apply.json',)


class TableTests(Case):
    """Item 1: unknown protects, without exception."""

    def prepared(self):
        """An old run whose stages were admitted under another lease, and a newer latest run."""
        lease = self.top / OTHER_LEASE
        own, self.store.lease = self.store.lease, lease
        old = self.store.make(age_days=20)
        self.store.lease = own
        new = self.store.make(age_days=19)
        self.store.latest(new)
        (old / 'apply.json').write_text(json.dumps({'status': 'APPLIED'}))
        return old, new, lease

    def stage(self, run, label):
        """The directory of the stage with this label."""
        (found,) = [path.parent for path in (run / 'stages').glob('*/descriptor.json')
                    if json.loads(path.read_text())['label'] == label]
        return found

    def kept(self, run, *options):
        """Prune everything: `run` must stay with every byte. Returns its reasons."""
        before = tree(run)
        code, document, _, err = self.store.prune('--keep', '0', '--yes', *options)
        self.assertEqual((code, document['removed']), (0, []), err)
        self.assertEqual(tree(run), before)
        return next(row['protected'] for row in document['kept'] if row['id'] == run.name)

    def goes(self, run):
        code, document, _, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, [row['id'] for row in document['removed']]), (0, [run.name]), (document['kept'], err))
        self.assertFalse(run.exists())

    def edit(self, run, change):
        path = run / 'result.json'
        stamp = path.stat().st_mtime
        value = json.loads(path.read_text())
        change(value)
        path.write_text(json.dumps(value))
        os.utime(path, (stamp, stamp))

    def parts(self, old):
        stage = self.stage(old, 'check-1-oracle')
        return {'identity.json': (old / 'identity.json', FILE), 'result.json': (old / 'result.json', FILE),
                'apply.json': (old / 'apply.json', FILE), 'stages': (old / 'stages', DIRECTORY),
                'stage directory': (stage, DIRECTORY), 'descriptor.json': (stage / 'descriptor.json', FILE)}

    def test_every_damage_of_every_part_protects_the_run_except_a_part_that_may_be_missing(self):
        for part in ('identity.json', 'result.json', 'apply.json', 'stages', 'stage directory', 'descriptor.json'):
            for name, damage in DAMAGES.items():
                with self.subTest(part=part, damage=name):
                    if name == 'unreadable' and AS_ROOT:
                        continue
                    self.setUp()
                    old, new, lease = self.prepared()
                    path, kind = self.parts(old)[part]
                    if name == 'truncated' and kind == DIRECTORY:
                        continue  # a directory is not cut short
                    damage(path)
                    self.addCleanup(self.restore, old)
                    before = tree(old)
                    may_go = name == 'missing' and part in MAY_BE_MISSING
                    code, document, _, err = self.store.prune('--keep', '0')
                    self.assertEqual(code, 0, err)
                    selected = [row['id'] for row in document['selected']]
                    if may_go:
                        self.assertEqual(selected, [old.name], document['kept'])
                    else:
                        self.assertEqual(selected, [], document['kept'])
                        row = next(row for row in document['kept'] if row['id'] == old.name)
                        self.assertTrue(row['protected'], 'a protected run says why')
                    code, document, _, err = self.store.prune('--keep', '0', '--yes')
                    if may_go:
                        self.assertFalse(old.exists())
                    else:
                        self.assertEqual(tree(old), before)
                        self.assertEqual(document['removed'], [])

    def restore(self, old):
        for base, dirs, names in os.walk(old):
            for name in dirs + names:
                path = Path(base) / name
                if not path.is_symlink():
                    try:
                        os.chmod(path, 0o700)
                    except OSError:
                        pass
        try:
            os.chmod(old, 0o700)
        except OSError:
            pass

    def test_the_run_of_the_review_is_protected_when_its_descriptor_or_stages_cannot_be_read(self):
        """A sealed run, admitted under another lease that is held, with a quarantined record in that lease's registry."""
        for damage in ('descriptor', 'stages'):
            with self.subTest(damage):
                self.setUp()
                old, new, lease = self.prepared()
                write_record(self.store, old, 'quarantined', lease=lease)
                stage = next((old / 'stages').iterdir())
                if damage == 'descriptor':
                    (stage / 'descriptor.json').write_text('{damaged')
                elif AS_ROOT:
                    self.skipTest('root reads everything')
                else:
                    os.chmod(old / 'stages', 0)
                    self.addCleanup(os.chmod, old / 'stages', 0o700)
                before = tree(old) if damage == 'descriptor' else None
                with hold(lease):
                    code, document, _, _ = self.store.prune('--keep', '0', '--yes')
                self.assertEqual((code, document['removed']), (0, []))
                self.assertTrue((old / 'result.json').exists())
                row = next(row for row in document['kept'] if row['id'] == old.name)
                self.assertIn('stages-damaged', row['protected'])

    def test_a_descriptor_without_a_lease_field_or_with_a_relative_one_or_too_many_stages_protect(self):
        for variant in ('no field', 'null', 'relative', 'not text', 'not an object', 'many stages', 'file in stages'):
            with self.subTest(variant):
                self.setUp()
                old, new, lease = self.prepared()
                stage = self.stage(old, 'check-1-oracle')
                value = json.loads((stage / 'descriptor.json').read_text())
                if variant == 'no field':
                    del value['admission_lock_file']
                elif variant == 'null':
                    value['admission_lock_file'] = None
                elif variant == 'relative':
                    value['admission_lock_file'] = 'lease'
                elif variant == 'not text':
                    value['admission_lock_file'] = 7
                elif variant == 'not an object':
                    value = ['x']
                (stage / 'descriptor.json').write_text(json.dumps(value))
                if variant == 'many stages':
                    for _ in range(300):
                        record_lease(old, lease)
                if variant == 'file in stages':
                    (old / 'stages' / 'stray').write_text('x')
                code, document, _, _ = self.store.prune('--keep', '0', '--yes')
                self.assertEqual(document['removed'], [])
                row = next(row for row in document['kept'] if row['id'] == old.name)
                self.assertIn('stages-damaged', row['protected'])
        # the same descriptor with an absolute lease field is fine
        self.setUp()
        old, new, lease = self.prepared()
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual([row['id'] for row in document['removed']], [old.name])

    def test_other_unknowns_protect(self):
        # an apply.json with a status that is not one of the four
        old, new, lease = self.prepared()
        (old / 'apply.json').write_text(json.dumps({'status': 'WHATEVER'}))
        # a result without the experiment keys, or with a finished_at that is not a time
        other = self.store.make(age_days=25)
        self.store.latest(new)
        value = json.loads((other / 'result.json').read_text())
        del value['experiment_id']
        (other / 'result.json').write_text(json.dumps(value))
        third = self.store.make(age_days=26)
        self.store.latest(new)
        value = json.loads((third / 'result.json').read_text())
        value['finished_at'] = 'later'
        (third / 'result.json').write_text(json.dumps(value))
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(document['removed'], [])
        for run in (old, other, third):
            self.assertTrue(next(row for row in document['kept'] if row['id'] == run.name)['protected'], run.name)

    @unittest.skipIf(AS_ROOT, 'root reads everything')
    def test_a_directory_inside_a_run_that_cannot_be_opened_protects_the_run_and_is_not_repaired(self):
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        (old / 'workspace' / 'closed').mkdir()
        (old / 'workspace' / 'closed' / 'file').write_text('x' * 5000)
        os.chmod(old / 'workspace' / 'closed', 0)
        self.addCleanup(os.chmod, old / 'workspace' / 'closed', 0o700)
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual(document['removed'], [])
        row = next(row for row in document['kept'] if row['id'] == old.name)
        self.assertEqual(row['protected'], ['unreadable-tree'])
        self.assertEqual(os.lstat(old / 'workspace' / 'closed').st_mode & 0o777, 0, 'a protected run is not changed')
        code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease))
        self.assertIn('unreadable-tree', out)

    @unittest.skipIf(AS_ROOT, 'root reads everything')
    def test_untouched_before_the_first_rename(self):
        """A tree that was readable at the look and not at the removal fails without a single mode changed."""
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        (old / 'workspace' / 'late').mkdir()
        real = run_store.walk

        def closing(fd, strict=False):
            if strict:
                os.chmod(old / 'workspace' / 'late', 0)
            return real(fd, strict)
        self.addCleanup(os.chmod, old / 'workspace' / 'late', 0o700)
        with mock.patch.object(run_store, 'walk', side_effect=closing):
            code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, [row['id'] for row in document['skipped']], document['removed']), (0, [old.name], []))
        self.assertEqual(os.lstat(old / 'workspace' / 'late').st_mode & 0o777, 0)
        self.assertTrue((old / 'result.json').exists())
        self.assertEqual([path.name for path in self.store.results.iterdir() if path.name.startswith('.pruning')], [])


    # Stages that the rest of the run names ----------------------------------------------------------

    def test_stages_that_the_result_names_and_stages_does_not_hold_protect_the_run(self):
        """The run of the review again: its lease is held and its registry holds a quarantined record, but nothing
        in stages/ says so any more. The sealed result still names the stages."""
        def gone(old):
            shutil.rmtree(old / 'stages')

        def emptied(old):
            gone(old)
            (old / 'stages').mkdir()

        def one_gone(old):
            shutil.rmtree(self.stage(old, 'agent-1-dev'))

        def another_instead(old):
            path = self.stage(old, 'check-1-oracle') / 'descriptor.json'
            path.write_text(json.dumps({**json.loads(path.read_text()), 'label': 'check-1-other'}))
        for damage in (gone, emptied, one_gone, another_instead):
            with self.subTest(damage.__name__):
                self.setUp()
                old, new, lease = self.prepared()
                write_record(self.store, old, 'quarantined', lease=lease)
                damage(old)
                with hold(lease):
                    self.assertIn('stages-damaged', self.kept(old))

    def test_a_descriptor_that_cannot_be_read_protects_also_when_nothing_else_names_its_stage(self):
        """An interrupted stage may leave no log, so its descriptor is all that says which lease it had."""
        for damage in (truncated, unreadable):
            if damage is unreadable and AS_ROOT:
                continue
            with self.subTest(damage.__name__):
                self.setUp()
                old, new, lease = self.prepared()
                third = self.top / 'third-lease'
                record_lease(old, third)
                path = self.stage(old, 'setup-9-extra') / 'descriptor.json'
                damage(path)
                with hold(third):
                    self.assertEqual(self.kept(old), ['stages-damaged'])

    def test_a_run_whose_lease_is_not_known_is_left_alone_because_no_command_can_tell_what_needs_it(self):
        """An application-helper record keeps a run for good. Once the lease is not known, prune cannot see that
        record, and registry-inspect answers for the lease that it is given and names no run."""
        old, new, lease = self.prepared()
        write_record(self.store, old, 'released', application_helper=True, lease=lease)
        self.assertEqual(self.kept(old), ['registry-pending'])
        truncated(self.stage(old, 'check-1-oracle') / 'descriptor.json')
        self.assertEqual(self.kept(old), ['stages-damaged'])
        helpers = []
        for path in (self.store.lease, lease):
            code, out, err = self.store.cli('registry-inspect', '--lock-file', str(path), results=False)
            self.assertEqual(code, 0, err)
            helpers.append(json.loads(out)['before']['application_helpers'])
            self.assertNotIn(old.name, out)
        self.assertEqual(helpers, [0, 1])
        code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--lock-file', str(self.store.lease))
        (row,) = [line for line in out.splitlines() if line.startswith(f'Kept {old.name}')]
        self.assertIn('leave the run as it is', row)
        self.assertNotIn('remove', row)

    def test_each_place_that_names_a_stage_is_asked(self):
        def nothing(old):
            self.edit(old, lambda value: (value.update(agents=[], checks=[]), value['invocation'].update(attempted_stages=0)))
            for label in ('boundary', 'preflight', 'agent-1-dev', 'check-1-oracle'):
                shutil.rmtree(old / label)
        cases = {'agents': lambda old: self.edit(old, lambda value: value.update(agents=[{'logs': 'agent-1-dev', 'process': {'cleanup_confirmed': True}}])),
                 'checks': lambda old: self.edit(old, lambda value: value.update(checks=[{'logs': 'check-1-oracle', 'process': {'cleanup_confirmed': True}}])),
                 'attempted': lambda old: self.edit(old, lambda value: value['invocation'].update(attempted_stages=1)),
                 'last process': lambda old: self.edit(old, lambda value: value.update(last_process={'cleanup_confirmed': True})),
                 'log directory': lambda old: ((old / 'boundary').mkdir(), (old / 'boundary' / 'process.json').write_text('{}'))}
        for name, names_a_stage in cases.items():
            with self.subTest(name):
                self.setUp()
                old, new, lease = self.prepared()
                shutil.rmtree(old / 'stages')
                nothing(old)
                names_a_stage(old)
                self.assertEqual(self.kept(old), ['stages-damaged'])
        # nothing names a stage any more: then no stages/ says that none was started
        self.setUp()
        old, new, lease = self.prepared()
        shutil.rmtree(old / 'stages')
        nothing(old)
        self.goes(old)

    def test_a_result_that_does_not_say_which_stages_ran_protects(self):
        for name, change in {'no agents': lambda value: value.pop('agents'), 'checks is text': lambda value: value.update(checks='x'),
                             'no logs': lambda value: value['checks'][0].pop('logs'), 'no invocation': lambda value: value.pop('invocation'),
                             'no process': lambda value: value['agents'][0].pop('process')}.items():
            with self.subTest(name):
                self.setUp()
                old, new, lease = self.prepared()
                self.edit(old, change)
                self.assertIn('record-damaged', self.kept(old))

    def test_a_run_that_ended_before_its_first_stage_goes_without_stages_or_with_an_empty_one(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                self.setUp()
                old = self.store.make(age_days=20, blocked=True)
                new = self.store.make(age_days=1)
                self.store.latest(new)
                self.assertFalse((old / 'stages').exists())
                if empty:
                    (old / 'stages').mkdir()
                self.goes(old)

    def test_ordinary_differences_are_no_contradiction(self):
        # a check that was never started, a project with a process.json of its own, a stage without a log
        old, new, lease = self.prepared()
        shutil.rmtree(self.stage(old, 'check-1-oracle'))
        shutil.rmtree(old / 'check-1-oracle')
        self.edit(old, lambda value: value['checks'][0]['process'].update(not_started='check-target-missing'))
        (old / 'workspace' / 'process.json').write_text('{}')
        shutil.rmtree(old / 'preflight')
        self.goes(old)

    # A container that may still be there -----------------------------------------------------------

    UNCONFIRMED = {
        'agent': lambda value: value['agents'][0]['process'].update(cleanup_confirmed=False),
        'check': lambda value: value['checks'][0]['process'].update(cleanup_confirmed=False),
        'check that does not say': lambda value: value['checks'][0]['process'].pop('cleanup_confirmed'),
        'last process': lambda value: value.update(last_process={'exit_code': 130}),
        'ending': lambda value: value['termination'].update(reason='cleanup_error'),
        'cause of the ending': lambda value: value['termination'].update(reason='cancelled', trigger='cleanup_error'),
        'relay network': lambda value: value.update(network={'mode': 'endpoint-only', 'cleanup': {'confirmed': False}})}

    def test_an_unconfirmed_cleanup_protects_while_no_registry_can_tell_the_rest(self):
        for name, change in self.UNCONFIRMED.items():
            with self.subTest(name):
                self.setUp()
                old, new, lease = self.prepared()
                self.edit(old, change)
                registry = Path(str(lease) + '.registry')
                shutil.rmtree(registry, ignore_errors=True)
                self.assertEqual(self.kept(old), ['cleanup-unconfirmed'])
                code, out, err = self.store.cli('runs', 'prune', '--keep', '0', '--lock-file', str(self.store.lease))
                self.assertIn('docker ps', out)
                # a registry that is there and holds no record of the run says that the container is gone
                registry.mkdir(mode=0o700)
                self.goes(old)

    def test_a_confirmed_cleanup_goes_without_a_registry(self):
        old, new, lease = self.prepared()
        shutil.rmtree(str(lease) + '.registry', ignore_errors=True)
        self.edit(old, lambda value: value.update(network={'mode': 'bridge'}))
        self.goes(old)

    def test_the_receipt_of_an_image_probe_speaks_for_a_run_that_has_no_stages(self):
        """No stage names the lease of such a run, so the registry of the command's lease says nothing about it."""
        receipts = {'confirmed': ({'process': {'cleanup_confirmed': True}}, True),
                    'unconfirmed': ({'process': {'cleanup_confirmed': False}}, False),
                    'killed before it ended': ({'process': None}, False), 'not an object': ([], False)}
        for name, (receipt, may_go) in receipts.items():
            with self.subTest(name):
                self.setUp()
                old = self.store.make(age_days=20, blocked=True)
                new = self.store.make(age_days=1)
                self.store.latest(new)
                (old / 'image-probes').mkdir()
                (old / 'image-probes' / 'pi-lab-probe-0.json').write_text(json.dumps(receipt))
                if may_go:
                    self.goes(old)
                else:
                    self.assertEqual(self.kept(old), ['cleanup-unconfirmed'])

    # Looks that fail --------------------------------------------------------------------------------

    def failing_look(self, function, ends_with):
        """Patch os.stat or os.lstat so that it cannot tell about this path."""
        real = getattr(os, function)

        def look(path, *args, **kw):
            if str(path).endswith(ends_with):
                raise PermissionError(13, 'denied')
            return real(path, *args, **kw)
        return mock.patch.object(run_store.os, function, side_effect=look)

    def test_a_directory_whose_identity_cannot_be_looked_at_is_a_protected_run_and_not_another_entry(self):
        old, new, lease = self.prepared()
        renamed = self.store.results / 'kept-by-hand'
        old.rename(renamed)
        with self.failing_look('stat', 'identity.json'):
            reasons = self.kept(renamed)
        self.assertIn('identity-mismatch', reasons)
        (renamed / 'identity.json').unlink()
        with self.failing_look('stat', 'identity.json'):
            self.assertIn('record-damaged', self.kept(renamed))

    def test_an_experiment_that_cannot_be_looked_at_protects_its_runs(self):
        old, new, lease = self.prepared()
        with self.failing_look('lstat', 'experiment.json'):
            self.assertEqual(self.kept(old), ['experiment'])
        self.goes(old)

    def test_a_mount_inside_a_run_protects_it_in_the_listing(self):
        old, new, lease = self.prepared()
        real = run_store.walk

        def mounted(fd, strict=False):
            total = real(fd, strict)
            if os.fstat(fd).st_ino == inode:
                total['mounts'] = 1
            return total
        inode = os.stat(old).st_ino
        with mock.patch.object(run_store, 'walk', side_effect=mounted):
            self.assertEqual(self.kept(old), ['other-device'])
        self.goes(old)


class EmptyNamedDirectoryTests(Case):
    def test_an_empty_directory_with_a_run_name_is_listed_as_a_damaged_run_and_never_removed(self):
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        empty = self.store.results / str(uuid.uuid4())
        empty.mkdir()
        code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease), '--format', 'json')
        row = next(row for row in json.loads(out)['runs'] if row['id'] == empty.name)
        self.assertEqual((row['sealed'], 'record-damaged' in row['protected']), (False, True))
        code, document, _, _ = self.store.prune('--keep', '0', '--yes')
        self.assertTrue(empty.is_dir())
        self.assertEqual(document['removed'][0]['id'], old.name)
        # a directory with another name and nothing in it is no run at all
        plain = self.store.results / 'scratch'
        plain.mkdir()
        code, out, err = self.store.cli('runs', 'list', '--lock-file', str(self.store.lease), '--format', 'json')
        self.assertNotIn('scratch', [row['id'] for row in json.loads(out)['runs']])
        self.assertEqual(json.loads(out)['other_entries'], 1)


if __name__ == '__main__':
    unittest.main()
