"""What `runs prune` does with a run of which something cannot be read: it never goes.

A table over every file and directory that the command reads in a run, each made unreadable, truncated, of
another type, a link and missing. Only a file or directory that is missing for a reason that the code can name
(no apply.json: nothing was applied; no stages/: no stage was started) lets the run go. HOME, XDG and every
path are temporary; no Docker, model or network.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runs_fixture import tree
from test_runs_command import AS_ROOT, Case, hold, record_lease, write_record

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
# The parts that may be missing, each for a reason that the code names: nothing was applied (no apply.json),
# no stage was started (no stages/), or a crash came between the creation of stages/ and of its first stage.
MAY_BE_MISSING = ('apply.json', 'stages', 'stage directory')


class TableTests(Case):
    """Item 1: unknown protects, without exception."""

    def prepared(self):
        """An old run that recorded a lease (a stage with a descriptor), and a newer latest run."""
        old, new = self.sealed(2, start=20)
        self.store.latest(new)
        lease = self.top / OTHER_LEASE
        record_lease(old, lease)
        (old / 'apply.json').write_text(json.dumps({'status': 'APPLIED'}))
        return old, new, lease

    def parts(self, old):
        stage = next((old / 'stages').iterdir())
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
                stage = next((old / 'stages').iterdir())
                value = {'admission_lock_file': str(lease)}
                if variant == 'no field':
                    value = {}
                elif variant == 'null':
                    value = {'admission_lock_file': None}
                elif variant == 'relative':
                    value = {'admission_lock_file': 'lease'}
                elif variant == 'not text':
                    value = {'admission_lock_file': 7}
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
        import run_store
        from unittest import mock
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
