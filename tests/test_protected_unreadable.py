"""A protected path that agents or checks made unreadable counts as changed, and the checks still run."""
import json
import os
from pathlib import Path
import tempfile
import unittest

import test_change_inventory as inventory
from test_change_inventory import AS_ROOT, lab

UNREADABLE = 'unreadable:PermissionError'


def protect(paths):
    """observe() with `paths` protected."""
    real = inventory.fixture

    def fixture(top, *args, **options):
        a = real(top, *args, **options)
        plan = json.loads(Path(a.plan).read_text())
        plan['protected_paths'] = paths
        lab.save(Path(a.plan), plan)
        return a
    return inventory.mock.patch.object(inventory, 'fixture', side_effect=fixture)


@unittest.skipIf(AS_ROOT, 'root reads every file whatever its mode')
class RunTests(unittest.TestCase):
    def check(self, mutate, paths=('sub',)):
        with protect(list(paths)):
            seen = inventory.observe(mutate)
        self.assertTrue([s for s in seen['stages'] if s.startswith('check')], seen['stderr'])
        self.assertEqual(seen['result']['protected_inputs']['status'], 'changed')
        self.assertNotEqual(seen['code'], 0)
        self.assertNotIn('internal-error', seen['stderr'])
        # The check's own copy lacks the entry before and after it alike: the check is not blamed for it.
        self.assertEqual([(c['scorer']['status'], c['scorer']['reason']) for c in seen['summary']['checks']],
                         [('completed', None)])

    def test_file(self):
        self.check(lambda ws: os.chmod(ws / 'sub/inner.txt', 0))

    def test_file_that_is_the_protected_path(self):
        self.check(lambda ws: os.chmod(ws / 'sub/inner.txt', 0), ['sub/inner.txt'])

    def test_directory(self):
        self.check(lambda ws: os.chmod(ws / 'sub', 0))

    def test_parent_of_the_protected_path(self):
        self.check(lambda ws: os.chmod(ws / 'sub', 0), ['sub/inner.txt'])

    def test_parent_that_can_be_entered_but_not_listed(self):
        self.check(lambda ws: os.chmod(ws / 'sub', 0o100), ['sub/inner.txt'])

    def test_workspace_that_can_be_entered_but_not_listed(self):
        self.check(lambda ws: os.chmod(ws, 0o100))

    def test_check_that_closes_a_protected_path(self):
        real = lab.protected_hashes
        calls = []

        def hashes(root, paths, *args, **options):
            calls.append(root)
            if len(calls) == 4:  # before the agents, after them, before the check, after the check
                os.chmod(root / 'sub', 0)
            return real(root, paths, *args, **options)
        with protect(['sub']), inventory.mock.patch.object(lab, 'protected_hashes', side_effect=hashes):
            seen = inventory.observe(lambda ws: None)
        self.assertEqual(seen['result']['protected_inputs']['status'], 'unchanged')
        self.assertEqual([c['scorer']['reason'] for c in seen['summary']['checks']], ['acceptance_inputs_changed'])

    def test_new_file_hidden_in_a_closed_directory(self):
        def mutate(ws):
            (ws / 'sub/new').mkdir()
            (ws / 'sub/new/x').write_text('hidden')
            os.chmod(ws / 'sub/new', 0)
        self.check(mutate)


@unittest.skipIf(AS_ROOT, 'root reads every file whatever its mode')
class HashTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'sub/deep').mkdir(parents=True)
        (self.root / 'sub/a').write_text('a')
        (self.root / 'sub/deep/b').write_text('b')
        self.addCleanup(lambda: [os.chmod(self.root / p, 0o700) for p in ('sub', 'sub/deep')])

    def test_recorded_value_names_the_entry(self):
        cases = (('sub/a', 0, 'sub', 'a'), ('sub/a', 0, 'sub/a', '.'), ('sub/deep', 0, 'sub', 'deep'),
                 ('sub/deep', 0o400, 'sub', 'deep/b'), ('sub', 0, 'sub', '.'), ('sub', 0, 'sub/deep/b', '.'), ('sub', 0o100, 'sub/a', '.'),
                 ('.', 0o100, 'sub', '.'))
        for path, mode, protected, entry in cases:
            with self.subTest(path=path, mode=mode, protected=protected):
                target = self.root / path
                old = target.stat().st_mode & 0o777
                os.chmod(target, mode)
                try:
                    found = lab.protected_hashes(self.root, [protected], record_unreadable=True)
                    self.assertEqual(found[protected][entry], UNREADABLE)
                    with self.assertRaises(lab.LabError) as stopped:
                        lab.protected_before(self.root, [protected], [])
                    self.assertEqual(stopped.exception.reason, 'project-unreadable')
                    self.assertIn('Protected path cannot be read: ', str(stopped.exception))
                finally:
                    os.chmod(target, old)

    def test_absent_path_below_a_closed_directory_is_not_taken_for_unchanged(self):
        before = lab.protected_before(self.root, ['sub/later'], [])
        self.assertEqual(before, {'/schema': 2, 'sub/later': {}})
        os.chmod(self.root / 'sub', 0)
        self.assertNotEqual(lab.protected_hashes(self.root, ['sub/later'], record_unreadable=True), before)

    def test_a_closed_directory_is_listed_once(self):
        os.chmod(self.root / 'sub', 0o400)
        omitted = []
        lab.tree_hashes(self.root, omitted=omitted)
        self.assertEqual(sorted(row['path'] for row in omitted), ['sub/a', 'sub/deep'])

    def test_readable_paths_keep_their_values(self):
        paths = ['sub', 'sub/a', 'missing', 'sub/a/below']
        found = lab.protected_hashes(self.root, paths)
        self.assertEqual(found, lab.protected_hashes(self.root, paths, record_unreadable=True))
        self.assertEqual(found, {'/schema': 2, 'sub': {'.': 'directory', 'deep': 'directory',
                                                     **lab.tree_hashes(self.root / 'sub', include_ignored=True)},
                                 'sub/a': lab.tree_hashes(self.root / 'sub/a', include_ignored=True),
                                 'missing': {}, 'sub/a/below': {}})


if __name__ == '__main__':
    unittest.main()
