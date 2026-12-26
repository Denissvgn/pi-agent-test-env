"""What a link under a protected path passes through on its way to the file it names.

A link is resolved name by name, so a folder that is only passed through, also one left again by `..`,
decides what a reader gets as much as the file at the end does. Such a folder or link is not protected:
an agent may change what else is in it. Only what the way needs of it is compared."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import pi_lab as lab
import stage_control
from test_results import fixture, mocked_suite
from test_run_changes import Base

AS_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0
needs_modes = unittest.skipIf(AS_ROOT, 'root reads every folder whatever its mode')


def write(path, text='plain'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def link(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(text, path)


def detour(root):
    """`sub/dd` reaches its file through `other`, which it enters and leaves again."""
    write(root / 'other/keep', 'k')
    write(root / 'ext/in/t', 'REAL TEST')
    link(root / 'sub/dd', '../other/../ext/in/t')


def through_a_link(root):
    """`lnk` is a link to a folder, so the `..` after it does not lead where the text seems to."""
    write(root / 'a/t', 'REAL TEST')
    (root / 'a/b').mkdir()
    write(root / 't', 'decoy')
    link(root / 'lnk', 'a/b')
    link(root / 'sub/dd', '../lnk/../t')


def lock(root):
    os.chmod(root / 'other', 0)


def delete(root):
    shutil.rmtree(root / 'other')


def replace_by_a_link(root):
    shutil.rmtree(root / 'other')
    (root / 'fake/x').mkdir(parents=True)
    write(root / 'fake/ext/in/t', 'AGENT VERSION')
    os.symlink('fake/x', root / 'other')


def rewrite_the_file_at_the_end(root):
    (root / 'a/t').write_text('AGENT VERSION')


class Tree(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / 'ws'
        self.root.mkdir()
        self.addCleanup(self.open_up)

    def open_up(self):
        for base, folders, _ in os.walk(self.top):
            for name in folders:
                if not os.path.islink(os.path.join(base, name)):
                    os.chmod(os.path.join(base, name), 0o700)

    def resolve(self, declared=('sub',)):
        """What the runner records before an agent starts."""
        self.declared, self.passages = list(declared), []
        self.added = lab.protected_link_targets(self.root, self.declared, self.passages)
        self.expected = lab.protected_before(self.root, self.declared, self.added)
        self.assertTrue(self.unchanged(), 'nothing has changed yet')
        return [row['path'] for row in self.added]

    def ways(self):
        return {row['path']: row['state'].split(':')[0] for row in self.passages}

    def now(self):
        paths = self.declared + [row['path'] for row in self.added]
        return lab.protected_hashes(self.root, paths, True, self.passages)

    def unchanged(self):
        return self.now() == self.expected


class FourCaseTests(Tree):
    def test_the_way_is_recorded_and_the_target_is_the_one_the_kernel_leads_to(self):
        detour(self.root)
        self.assertEqual(self.resolve(), ['ext/in/t'])
        self.assertEqual((self.root / 'ext/in/t').resolve(), (self.root / 'sub/dd').resolve())
        self.assertEqual(self.ways(), {'other': 'directory', 'ext': 'directory', 'ext/in': 'directory'})

    @needs_modes
    def test_a_locked_folder_on_the_way_counts_as_changed(self):
        for mode in (0, 0o100, 0o200, 0o400, 0o600):
            with self.subTest(mode=oct(mode)):
                self.setUp()
                detour(self.root)
                self.resolve()
                os.chmod(self.root / 'other', mode)
                self.assertEqual(self.now()[lab.CHANGED_PASSAGES], {'other': 'closed'})

    def test_a_deleted_folder_on_the_way_counts_as_changed(self):
        detour(self.root)
        self.resolve()
        delete(self.root)
        self.assertEqual(self.now()[lab.CHANGED_PASSAGES], {'other': 'absent'})

    def test_a_folder_on_the_way_replaced_by_a_link_counts_as_changed(self):
        detour(self.root)
        self.resolve()
        replace_by_a_link(self.root)
        self.assertEqual((self.root / 'sub/dd').read_text(), 'AGENT VERSION')
        self.assertTrue(self.now()[lab.CHANGED_PASSAGES]['other'].startswith('link:'))

    def test_a_link_on_the_way_is_followed_before_the_dots_after_it(self):
        through_a_link(self.root)
        self.assertEqual(self.resolve(), ['a/t'])
        self.assertEqual((self.root / 'a/t').resolve(), (self.root / 'sub/dd').resolve())
        self.assertEqual(self.ways(), {'lnk': 'link', 'a': 'directory', 'a/b': 'directory'})
        rewrite_the_file_at_the_end(self.root)
        self.assertFalse(self.unchanged())


class WayTests(Tree):
    """Each thing a resolution can depend on, changed in one tree of its own."""

    def check(self, populate, change, declared=('sub',)):
        self.setUp()
        populate(self.root)
        self.resolve(declared)
        change(self.root)
        self.assertFalse(self.unchanged())

    def test_several_links_and_dots_after_a_link(self):
        def populate(root):
            write(root / 'deep/er/x/keep')
            write(root / 'deep/er/file', 'real')
            link(root / 'one', 'two')              # to a link to a folder
            link(root / 'two', 'deep/er/x')
            link(root / 'sub/dd', '../one/../file')
        self.check(populate, lambda root: (root / 'deep/er/file').write_text('agent'))
        self.assertEqual([row['path'] for row in self.added], ['deep/er/file'])
        self.assertEqual(self.ways(), {'one': 'link', 'two': 'link', 'deep': 'directory', 'deep/er': 'directory',
                                       'deep/er/x': 'directory'})

        def repoint(root):
            write(root / 'fake/x/keep')
            write(root / 'fake/file', 'agent')
            (root / 'two').unlink()
            os.symlink('fake/x', root / 'two')
        self.check(populate, repoint)

    def test_a_deleted_folder_on_the_way_inside_the_protected_one(self):
        def populate(root):
            (root / 'sub/inner').mkdir(parents=True)
            write(root / 'ext/t')
            link(root / 'sub/dd', 'inner/../../ext/t')
        self.check(populate, lambda root: (root / 'sub/inner').rmdir())

    def test_a_deleted_folder_that_a_link_leads_to(self):
        def populate(root):
            (root / 'data').mkdir()
            link(root / 'sub/dd', '../data')
        self.check(populate, lambda root: (root / 'data').rmdir())

    def test_a_missing_name_on_the_way_must_stay_missing(self):
        def populate(root):
            write(root / 'ext/t')
            link(root / 'sub/dd', '../gone/../ext/t')
        self.check(populate, lambda root: (root / 'gone').mkdir())
        self.assertEqual(self.added, [])

    def test_a_file_that_a_link_waits_for_and_a_folder_in_its_place(self):
        def populate(root):
            link(root / 'sub/dd', '../gone/file')
        self.check(populate, lambda root: write(root / 'gone/file', 'agent'))
        self.assertEqual([row['path'] for row in self.added], ['gone/file'])
        self.check(lambda root: link(root / 'sub/dd', '../gone'), lambda root: (root / 'gone').mkdir())

    def test_a_file_where_the_way_needs_a_folder(self):
        def populate(root):
            write(root / 'block')
            write(root / 'ext/t')
            link(root / 'sub/dd', '../block/../ext/t')

        def folder(root):
            (root / 'block').unlink()
            (root / 'block').mkdir()
        self.check(populate, folder)

    def test_an_absolute_link_on_the_way(self):
        def populate(root):
            link(root / 'out', str(self.top))
            link(root / 'sub/dd', '../out/file')

        def repoint(root):
            (root / 'out').unlink()
            write(root / 'own/file', 'agent')
            os.symlink('own', root / 'out')
        self.check(populate, repoint)
        self.assertEqual(self.added, [])

    def test_the_links_in_a_folder_that_a_link_leads_to(self):
        def populate(root):
            write(root / 'ext/t', 'real')
            link(root / 'data/inner', '../ext/t')
            link(root / 'sub/d', '../data')
        self.check(populate, lambda root: (root / 'ext/t').write_text('agent'))
        self.assertEqual([row['path'] for row in self.added], ['data', 'ext/t'])

    def test_a_declared_path_that_is_read_through_links(self):
        def populate(root):
            write(root / 'real/er/other')
            write(root / 'real/data', 'real')
            link(root / 'first', 'second/er/..')   # the second link on the way is not in the declared name
            link(root / 'second', 'real')

        def replace(root):
            shutil.rmtree(root / 'real/er')
            write(root / 'copy/er/keep')
            write(root / 'copy/data', 'agent')
            os.symlink('../copy/er', root / 'real/er')
        self.check(populate, replace, declared=['first/data'])
        self.assertEqual([row['path'] for row in self.added], ['real/data'])

    @needs_modes
    def test_a_folder_behind_a_link_that_is_locked(self):
        self.check(through_a_link, lambda root: os.chmod(root / 'a/b', 0), declared=['sub'])


class TrailingSlashTests(Tree):
    """A link may name a file and go on with slashes or `.`. Linux refuses to read such a path and some
    systems open the file, so the file is a target on every system. Nothing here reads through the link."""

    def resolved_and_rewritten(self, links):
        self.setUp()
        write(self.root / 'v/file', 'real')
        for name, text in links.items():
            link(self.root / name, text)
        targets = self.resolve()
        (self.root / 'v/file').write_text('agent')
        return targets

    def test_a_file_named_with_a_slash_or_a_dot_is_a_target(self):
        for end in ('/', '/.', '//', '/./'):
            with self.subTest(end=end):
                self.assertEqual(self.resolved_and_rewritten({'sub/dd': '../v/file' + end}), ['v/file'])
                self.assertFalse(self.unchanged())

    def test_a_link_to_a_link_that_has_the_slash(self):
        targets = self.resolved_and_rewritten({'v/a': 'file', 'v/l': 'a/', 'sub/dd': '../v/l'})
        self.assertEqual(targets, ['v/l', 'v/file'])
        self.assertFalse(self.unchanged())

    def test_a_name_or_two_dots_after_a_file_leave_it_a_passage(self):
        for rest in ('/x', '/..', '/../other', '/./x'):
            with self.subTest(rest=rest):
                self.assertEqual(self.resolved_and_rewritten({'sub/dd': '../v/file' + rest}), [])
                self.assertEqual(self.ways(), {'v': 'directory', 'v/file': 'file'})


class SystemReaderTests(Tree):
    """Links that systems may read differently, read by the system that runs the test. Whatever it reads
    through the protected link must count as changed when it changes; where it refuses, nothing may break."""

    FILES = ('d/file', 'd/v', 'd/folder/inside')
    SHAPES = {
        'file': {'sub/dd': '../d/file'},
        'file/': {'sub/dd': '../d/file/'},
        'file//': {'sub/dd': '../d/file//'},
        'file/.': {'sub/dd': '../d/file/.'},
        'file/./': {'sub/dd': '../d/file/./'},
        'a link to a link with a slash': {'d/a': 'file', 'd/l': 'a/', 'sub/dd': '../d/l'},
        'file/../v': {'sub/dd': '../d/file/../v'},
        'link/../v': {'d/link': 'file', 'sub/dd': '../d/link/../v'},
        'folder/': {'sub/dd': '../d/folder/'},
        'folder/.': {'sub/dd': '../d/folder/.'},
    }

    def read(self):
        through = self.root / 'sub/dd'
        try:
            if os.path.isdir(through):
                return {name: (through / name).read_text() for name in os.listdir(through)}
            return through.read_text()
        except OSError:
            return None

    def test_whatever_this_system_reads_through_a_link_is_compared(self):
        for shape, links in self.SHAPES.items():
            with self.subTest(shape=shape):
                self.setUp()
                for name in self.FILES:
                    write(self.root / name, 'real')
                for name, text in links.items():
                    link(self.root / name, text)
                self.resolve()
                before = self.read()
                if shape in ('file', 'folder/'):
                    self.assertIsNotNone(before, 'every system reads this one')
                for name in self.FILES:
                    (self.root / name).write_text('agent')
                    counted = not self.unchanged()
                    if self.read() != before:
                        self.assertTrue(counted, f'{shape}: {name} is read through the link, its change is not counted')
                    (self.root / name).write_text('real')


class UnchangedTests(Tree):
    def test_other_contents_of_a_folder_on_the_way_may_change(self):
        for populate, folder in ((detour, 'other'), (through_a_link, 'a/b')):
            with self.subTest(folder=folder):
                self.setUp()
                populate(self.root)
                self.resolve()
                write(self.root / folder / 'keep', 'rewritten')
                write(self.root / folder / 'new/file', 'new')
                os.chmod(self.root / folder, 0o750)
                write(self.root / 'elsewhere', 'new')
                self.assertTrue(self.unchanged())

    def test_a_project_without_links_records_nothing_new(self):
        write(self.root / 'sub/file')
        self.assertEqual(self.resolve(), [])
        self.assertEqual(self.passages, [])

    def test_a_link_beside_its_file_needs_no_passage(self):
        write(self.root / 'main')
        link(self.root / 'sub/up', '../main')
        self.assertEqual(self.resolve(), ['main'])
        self.assertEqual(self.passages, [])

    def test_loops_and_links_that_point_out_or_upwards_end_quietly(self):
        link(self.root / 'sub/loop', 'loop')
        link(self.root / 'sub/a', 'b')
        link(self.root / 'sub/b', 'a')
        link(self.root / 'sub/absolute', '/etc/hosts')
        link(self.root / 'sub/above', '../../outside')
        link(self.root / 'sub/up', '..')
        link(self.root / 'sub/long', 'x/' * 100 + 'y')
        self.assertEqual(sorted(self.resolve()), sorted(['sub/a', 'sub/b', 'sub/loop', 'sub/' + 'x/' * 100 + 'y']))

    def test_the_links_of_one_way_are_followed_as_far_as_the_container_follows_them(self):
        for number in range(1, 60):
            link(self.root / f'l{number:02}', f'l{number + 1:02}')
        link(self.root / 'sub/dd', '../l01')
        self.assertEqual(self.resolve(), [f'l{number:02}' for number in range(1, 41)])  # Linux follows 40


class RecordTests(Tree):
    def test_the_folders_on_the_way_are_no_protected_paths(self):
        detour(self.root)
        run = self.top / 'run'
        (self.top / 'control').mkdir()
        (self.top / 'state').mkdir()
        lab.save(run / 'plan.json', {'protected_paths': ['sub']})
        summary = {'protected_inputs': {}}
        lab.record_protected_links(run, self.root, ['sub'], summary)
        record = lab.controls.read(run / 'protected-links.json')
        self.assertEqual(record['schema'], 2)
        self.assertEqual(summary['protected_inputs'], {'link_targets': record['added'], 'link_passages': record['passages']})
        self.assertEqual(lab.effective_protected(run, ['sub']), ['sub', 'ext/in/t'])
        self.assertEqual(lab.protected_passages(run), record['passages'])
        # What an agent is told and what a patch refuses names no folder on the way.
        desc = stage_control.create(run, self.root, 'agent', 'agent', None, self.top / 'control', self.top / 'state',
                                    '11111111-1111-4111-8111-111111111111', 'c')
        self.assertEqual(desc['protected_paths'], ['sub', 'ext/in/t'])

    def test_a_record_of_schema_1_has_targets_and_no_passages(self):
        lab.save(self.top / 'protected-links.json', {'schema': 1, 'added': [{'path': 'ext/t', 'link': 'sub/dd'}]})
        self.assertEqual(lab.effective_protected(self.top, ['sub']), ['sub', 'ext/t'])
        self.assertEqual(lab.protected_passages(self.top), [])

    def test_the_passages_count_toward_the_size_of_the_record(self):
        detour(self.root)
        link(self.root / 'sub/ee', '../ext/in/t')
        summary = {'protected_inputs': {}}
        lab.record_protected_links(self.top / 'run', self.root, ['sub'], summary)
        size = len((json.dumps(summary, ensure_ascii=False, indent=2) + '\n').encode())
        self.assertTrue(summary['protected_inputs']['link_passages'])
        with mock.patch.object(lab.controls, 'RECORD_LIMIT', size + lab.LINK_RECORD_RESERVE):
            lab.protected_link_targets(self.root, ['sub'], [])
        with mock.patch.object(lab.controls, 'RECORD_LIMIT', size + lab.LINK_RECORD_RESERVE - 1):
            with self.assertRaises(lab.LabError) as stopped:
                lab.protected_link_targets(self.root, ['sub'], [])
        self.assertEqual(stopped.exception.reason, 'too-many-links')


def copy_every_link(real):
    """The copy of a project, with also the links that it leaves out: those through another link."""
    def snapshot(src, dst, *args, **options):
        result = real(src, dst, *args, **options)
        if not options.get('score_copy'):
            shutil.rmtree(dst)
            shutil.copytree(src, dst, symlinks=True)
        return result
    return snapshot


class RunTests(unittest.TestCase):
    """The same cases through a whole run with a synthetic agent stage."""

    def run_project(self, populate, agent=lambda workspace: None, check=None, every_link=False, protected=('sub',)):
        seen = {}
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            top = Path(td)
            args = fixture(top)
            populate(top / 'project')
            args.include, args.exclude = [], []
            lab.save(Path(args.plan), {'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'p', 'require_tools': []}],
                                       'checks': [{'name': 'oracle', 'argv': ['true']}],
                                       'protected_paths': list(protected)})

            def stage(a, image, run, workspace, label, operation, **kw):
                (run / label).mkdir(exist_ok=True)
                if label.startswith('agent'):
                    agent(workspace)
                if label.startswith('check'):
                    try:
                        seen['read'] = (workspace / 'sub/dd').read_text()
                    except OSError:
                        seen['read'] = None
                    if check:
                        check(workspace)
                return {'exit_code': 0, 'cleanup_confirmed': True}
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if every_link:
                stack.enter_context(mock.patch.object(lab, 'snapshot', side_effect=copy_every_link(lab.snapshot)))
            seen['code'] = lab.run_suite(args)
            run = (top / 'results' / 'latest').resolve()
            seen['result'] = lab.controls.read(run / 'result.json')
            after = run / 'protected-after.json'
            seen['after'] = lab.controls.read(after) if after.exists() else None
            seen['links_record'] = (run / 'protected-links.json').exists()
            for base, folders, _ in os.walk(run):
                for name in folders:
                    if not os.path.islink(os.path.join(base, name)):
                        os.chmod(os.path.join(base, name), 0o700)
        return seen

    def changed(self, seen, read):
        self.assertEqual(seen['read'], read)
        self.assertEqual(seen['result']['protected_inputs']['status'], 'changed')
        self.assertNotEqual(seen['result']['status'], 'PASS')
        self.assertNotEqual(seen['code'], 0)

    def unchanged(self, seen):
        self.assertEqual(seen['read'], 'REAL TEST')
        self.assertEqual(seen['result']['protected_inputs']['status'], 'unchanged')
        self.assertEqual((seen['result']['status'], seen['code']), ('PASS', 0))

    def test_nothing_changed(self):
        seen = self.run_project(detour)
        self.unchanged(seen)
        self.assertEqual([row['path'] for row in seen['result']['protected_inputs']['link_passages']],
                         ['other', 'ext', 'ext/in'])

    @needs_modes
    def test_locked_folder(self):
        self.changed(self.run_project(detour, lock), None)

    def test_deleted_folder(self):
        self.changed(self.run_project(detour, delete), None)

    def test_folder_replaced_by_a_link(self):
        seen = self.run_project(detour, replace_by_a_link)
        self.changed(seen, 'AGENT VERSION')
        self.assertIn('other', seen['after'][lab.CHANGED_PASSAGES])

    def test_link_through_a_link(self):
        """The copy of a project leaves such a link out, so this run gets the links added to its copy."""
        seen = self.run_project(through_a_link, rewrite_the_file_at_the_end, every_link=True)
        self.changed(seen, 'AGENT VERSION')
        self.assertEqual(seen['result']['protected_inputs']['link_targets'], [{'path': 'a/t', 'link': 'lnk'}])

    def test_other_contents_of_a_folder_on_the_way_may_change(self):
        def agent(workspace):
            (workspace / 'other/keep').unlink()
            write(workspace / 'other/new', 'new')
        self.unchanged(self.run_project(detour, agent))

    def test_the_way_to_a_path_that_is_protected_by_name_is_watched_too(self):
        """The link adds no target here, so the passages are all that its record holds."""
        seen = self.run_project(detour, delete, protected=['sub', 'ext/in/t'])
        self.assertEqual(seen['result']['protected_inputs']['link_targets'], [])
        self.changed(seen, None)

    def test_a_check_that_changes_the_way_is_not_believed(self):
        seen = self.run_project(detour, check=delete)
        self.assertEqual(seen['result']['checks'][0]['scorer']['reason'], 'acceptance_inputs_changed')

    def test_a_project_without_links_has_no_new_record(self):
        seen = self.run_project(lambda project: write(project / 'sub/dd', 'REAL TEST'))
        self.unchanged(seen)
        self.assertEqual(seen['result']['protected_inputs'], {'status': 'unchanged', 'link_targets': []})
        self.assertFalse(seen['links_record'])


def seed(project):
    detour(project)
    write(project / 'main.py', 'print(1)\n')


def as_written_before_passages(run):
    """Rewrite the records as they were before passages existed: targets only."""
    record = json.loads((run / 'protected-links.json').read_text())
    lab.save(run / 'protected-links.json', {'schema': 1, 'added': record['added']})
    for name in ('result.json', 'summary.json'):
        value = json.loads((run / name).read_text())
        del value['protected_inputs']['link_passages']
        lab.save(run / name, value)


class ApplyTests(Base):
    def made(self, mutate, populate=seed):
        self.make(populate, mutate, protected=['sub'])

    def test_a_change_beside_the_way_is_applied(self):
        def agent(workspace):
            (workspace / 'other/keep').unlink()
            write(workspace / 'other/new', 'new')
            (workspace / 'main.py').write_text('print(2)\n')
        self.made(agent)
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.project / 'sub/dd').read_text(), 'REAL TEST')
        self.assertEqual((self.project / 'other/new').read_text(), 'new')

    def test_a_change_of_the_way_is_never_applied(self):
        def emptied(workspace):
            shutil.rmtree(workspace / 'other')  # Applying would remove the folder that the change emptied.

        def filed(workspace):
            shutil.rmtree(workspace / 'other')
            write(workspace / 'other', 'file')
        for name, agent in (('link', replace_by_a_link), ('deleted', emptied), ('file', filed)):
            with self.subTest(name=name):
                self.setUp()
                self.made(agent)
                self.refuse('run-not-passed')
                self.assertIn('other', self.refuse('protected-path', '--allow-failed'))
                # The sealed result still names the way when the separate record is gone.
                (self.run_dir / 'protected-links.json').unlink()
                self.refuse('protected-path', '--allow-failed')

    def test_a_link_on_the_way_that_is_changed_or_deleted(self):
        def populate(project):
            write(project / 'a/b/keep')
            write(project / 'a/t', 'real')
            link(project / 'lnk', 'a/b')
            link(project / 'sub/dd', '../lnk/../t')

        def deleted(workspace):
            (workspace / 'lnk').unlink()

        def repointed(workspace):
            (workspace / 'lnk').unlink()
            os.symlink('a', workspace / 'lnk')
        for name, agent in (('deleted', deleted), ('repointed', repointed)):
            with self.subTest(name=name):
                self.setUp()
                with mock.patch.object(lab, 'snapshot', side_effect=copy_every_link(lab.snapshot)):
                    self.made(agent, populate)
                self.assertIn('lnk', self.refuse('protected-path', '--allow-failed'))

    @needs_modes
    def test_a_locked_folder_deeper_on_the_way(self):
        def populate(project):
            write(project / 'other/in/keep')
            write(project / 'ext/t')
            link(project / 'sub/dd', '../other/in/../../ext/t')

        def locked(workspace):
            os.chmod(workspace / 'other', 0)
        self.made(locked, populate)
        self.addCleanup(os.chmod, self.workspace / 'other', 0o700)
        self.assertIn('other', self.refuse('protected-path', '--allow-failed'))

    def test_a_missing_name_that_the_run_creates(self):
        def populate(project):
            write(project / 'ext/t')
            link(project / 'sub/dd', '../gone/../ext/t')
        with mock.patch.object(lab, 'snapshot', side_effect=copy_every_link(lab.snapshot)):
            self.made(lambda workspace: write(workspace / 'gone/file', 'agent'), populate)
        self.assertIn('gone', self.refuse('protected-path', '--allow-failed'))

    def test_a_damaged_list_of_passages(self):
        self.made(lambda workspace: (workspace / 'main.py').write_text('print(2)\n'))
        self.edit('result.json', lambda value: value['protected_inputs'].update(link_passages=[3]))
        self.refuse('change-record-invalid')

    def test_a_run_recorded_without_passages_still_loads(self):
        self.made(lambda workspace: (workspace / 'main.py').write_text('print(2)\n'))
        as_written_before_passages(self.run_dir)
        for argv in (['report', '--run', str(self.run_dir)], ['status', '--run', str(self.run_dir)]):
            with self.subTest(command=argv[0]), contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(lab.cli(argv), 0, out.getvalue() + err.getvalue())
        for argv in (['diff'], ['apply', '--check'], ['apply', '--yes']):
            with self.subTest(command=argv):
                code, out, err = self.cli(*argv)
                self.assertEqual(code, 0, out + err)


if __name__ == '__main__':
    unittest.main()
