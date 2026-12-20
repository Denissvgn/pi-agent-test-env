"""`diff` and `apply`: a run's change as a patch, and every way in which apply must not touch the project.

Runs are real sealed records of the suite with a synthetic agent stage; some are damaged afterwards. No
Docker, model or network. Every refusal compares both trees completely, with inodes and modification
times, so a file that was written and removed again is seen too. Only the tests that give a diff to Git
need Git, and they skip without it; what `diff` prints and `apply` does is checked without it."""
import contextlib
import io
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import change_diff
import pi_lab as lab
import provenance
import run_changes
from test_results import fixture, mocked_suite

AS_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0
SHA = 'a' * 64
needs_git = unittest.skipUnless(shutil.which('git'), 'Git is required to check that git apply accepts the diff')


def tree(root):
    """Everything about a tree: kind, mode, content or link text, inode and modification time."""
    rows = {}
    for base, dirs, files in os.walk(root):
        for path in [Path(base), *(Path(base) / name for name in dirs + files)]:
            info = path.lstat()
            body = os.readlink(path) if stat.S_ISLNK(info.st_mode) else path.read_bytes() if stat.S_ISREG(info.st_mode) else None
            rows[str(path)] = (info.st_mode, body, info.st_ino, info.st_mtime_ns)
    return rows


def files(root):
    """Content and mode of every file, for comparing two trees with each other."""
    return {os.path.relpath(path, root): (mode, body) for path, (mode, body, _, _) in tree(root).items() if not stat.S_ISDIR(mode)}


def names(root):
    return sorted(path.relative_to(root).as_posix() for path in Path(root).rglob('*'))


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    os.chmod(path, mode)


def seed(project):
    write(project / 'edit.txt', 'one\ntwo\nthree\n')
    write(project / 'gone.txt', 'gone\n')
    write(project / 'tool.sh', '#!/bin/sh\n')
    write(project / 'keep.txt', 'keep\n')
    write(project / 'tests/check.py', 'assert True\n')
    write(project / '.env', 'TOKEN=synthetic\n')


def mutate(workspace):
    write(workspace / 'edit.txt', 'one\n2\nthree\n')
    (workspace / 'gone.txt').unlink()
    os.chmod(workspace / 'tool.sh', 0o755)
    write(workspace / 'new/added.txt', 'added\n')


def seed_types(project):
    seed(project)
    write(project / 'folder/a/one.txt', '1')
    write(project / 'folder/two.txt', '2')
    write(project / 'plain', 'plain')
    write(project / 'becomes-link', 'text\n')
    os.symlink('keep.txt', project / 'becomes-file')
    os.symlink('keep.txt', project / 'moved-link')


def change_types(workspace):
    shutil.rmtree(workspace / 'folder')
    write(workspace / 'folder', 'a file now\n')
    (workspace / 'plain').unlink()
    write(workspace / 'plain/inside/x', 'x')
    for name in ('becomes-link', 'becomes-file', 'moved-link'):
        (workspace / name).unlink()
    os.symlink('tests/check.py', workspace / 'becomes-link')
    write(workspace / 'becomes-file', 'file\n')
    os.symlink('./tests/../tool.sh', workspace / 'moved-link')
    os.symlink('../keep.txt', workspace / 'tests/up')


# Old and new content by file name; None is a file that does not exist.
SHAPES = {'no-newline': ('a\nb', 'a\nc'), 'newline-added': ('a\nb', 'a\nb\n'), 'newline-removed': ('a\nb\n', 'a\nb'),
          'emptied': ('a\n', ''), 'filled': ('', 'a\n'), 'empty-new': (None, ''), 'empty-gone': ('', None),
          'crlf': ('a\r\nb\r\n', 'a\r\nc\r\n'), 'form\x0cfeed': ('a\x0cb\nc\n', 'a\x0cb\nd\n'), 'with space': ('a\n', 'b\n'),
          'new with space': (None, 'b\n'), 'r\u00e9sum\u00e9 \u65e5\u672c': ('a\n', 'b\n'), 'quote"back\\slash': ('a\n', 'b\n'),
          'tab\tbell\x07new\nline': ('a\n', 'b\n'), 'latin': (b'\xe9\n', b'\xe8\n'), '-- dashes': ('-- a\n', '++ b\n'),
          'far': ('\n'.join(map(str, range(60))), '\n'.join(str(n) if n not in (3, 30, 31, 59) else 'x' for n in range(60))),
          'repeated': ('x\n' * 300, 'x\n' * 150 + 'y\n' + 'x\n' * 148)}


def seed_shapes(project):
    seed(project)
    for name, (old, _) in SHAPES.items():
        if old is not None:
            write(project / name, old)
    write(project / 'both', 'a\n')


def change_shapes(workspace):
    for name, (_, new) in SHAPES.items():
        (workspace / name).unlink(missing_ok=True)
        if new is not None:
            write(workspace / name, new)
    write(workspace / 'both', 'b\n', 0o755)
    os.chmod(workspace / 'tool.sh', 0o755)


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.project = self.top / 'project'

    def make(self, seed=seed, mutate=mutate, protected=(), check_exit=0, **options):
        """A sealed run of the suite whose agent stage is `mutate`."""
        args = fixture(self.top)
        seed(self.project)
        plan = json.loads(Path(args.plan).read_text())
        plan['protected_paths'] = list(protected)
        lab.save(Path(args.plan), plan)
        for name, value in options.items():
            setattr(args, name, value)

        def stage(args, image, run, workspace, label, operation, **kw):
            (run / label).mkdir()
            if label.startswith('agent'):
                mutate(workspace)
            return {'exit_code': check_exit if label.startswith('check') else 0, 'cleanup_confirmed': True}
        with contextlib.ExitStack() as stack:
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            lab.run_suite(args)
        self.run_dir = (self.top / 'results/latest').resolve()
        self.workspace = self.run_dir / 'workspace'
        return self.run_dir

    def cli(self, *argv):
        out, err = io.TextIOWrapper(io.BytesIO(), encoding='utf-8'), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(sys, 'stdin', io.StringIO('')):
            code = lab.cli([argv[0], '--run', str(self.run_dir), '--project', str(self.project), *argv[1:]])
        out.flush()
        self.raw = out.buffer.getvalue()
        return code, self.raw.decode('utf-8', 'surrogateescape'), err.getvalue()

    def refuse(self, reason, *options):
        """apply and apply --check refuse with this reason and leave the project and the run untouched."""
        for flags in (('--yes',), ('--check',)):
            before = tree(self.top)
            code, out, err = self.cli('apply', *flags, *options)
            self.assertEqual((code, err.split(':')[0]), (2, f'BLOCKED [{reason}]'), out + err)
            self.assertEqual(tree(self.top), before)
            self.assertFalse((self.run_dir / 'apply.json').exists())
        return err

    def edit(self, name, change):
        path = self.run_dir / name
        value = json.loads(path.read_text())
        change(value)
        path.write_text(json.dumps(value))

    def record(self, entries, kind='added'):
        """Put entries into changes.json and count them in the sealed result, as a forged record would."""
        self.edit('changes.json', lambda value: value.update(entries))
        self.edit('result.json', lambda value: value['changes'].update({kind: value['changes'][kind] + len(entries)}))

    def applied(self):
        return json.loads((self.run_dir / 'apply.json').read_text())

    def copy_project(self, name='copy'):
        copy = self.top / name
        shutil.copytree(self.project, copy, symlinks=True)
        return copy

    def git(self, patch, target, *options):
        """`git apply` in a directory that is no repository, whatever surrounds this test."""
        env = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}
        env.update(GIT_CEILING_DIRECTORIES=str(self.top), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        return subprocess.run(['git', 'apply', *options, str(patch)], cwd=target, env=env, capture_output=True)

    def git_apply(self, patch, target):
        for options in (('--check',), ()):
            done = self.git(patch, target, *options)
            self.assertEqual(done.returncode, 0, done.stderr + patch.read_bytes())


class NormalPathTests(Base):
    @needs_git
    def test_git_accepts_the_patch_and_makes_the_same_change_as_apply(self):
        self.make()
        copy, patch = self.copy_project(), self.top / 'change.patch'
        self.assertEqual(self.cli('diff', '--patch', str(patch))[0], 0)
        self.git_apply(patch, copy)
        self.assertEqual(self.cli('apply', '--yes')[0], 0)
        self.assertEqual(files(self.project), files(copy))

    def test_apply_makes_the_project_equal_to_the_copy_for_exactly_the_recorded_paths(self):
        self.make()
        original = files(self.project)
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('added=1 modified=2 deleted=1', out)
        # Equal to the copy of the run for exactly the recorded paths; the rest is as it was.
        changed = set(json.loads((self.run_dir / 'changes.json').read_text()))
        self.assertEqual(changed, {'edit.txt', 'gone.txt', 'tool.sh', 'new/added.txt'})
        now, theirs = files(self.project), files(self.workspace)
        for path in changed:
            self.assertEqual(now.get(path), theirs.get(path), path)
        self.assertEqual({k: v for k, v in now.items() if k not in changed},
                         {k: v for k, v in original.items() if k not in changed})
        self.assertEqual(stat.S_IMODE((self.project / 'tool.sh').stat().st_mode), 0o755)
        record = self.applied()
        self.assertEqual((record['status'], record['counts']), ('APPLIED', {'added': 1, 'modified': 2, 'deleted': 1}))
        self.assertEqual({row['path'] for row in record['applied']}, changed)
        self.assertEqual((record['not_applied'], record['created_directories'], record['error']), ([], ['new'], None))

    def test_a_second_apply_is_refused_and_keeps_the_record(self):
        self.make()
        self.assertEqual(self.cli('apply', '--yes')[0], 0)
        before = tree(self.top)
        code, _, err = self.cli('apply', '--yes')
        self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [project-changed]'))
        self.assertEqual(tree(self.top), before)

    def test_check_prints_the_actions_and_writes_nothing(self):
        self.make()
        before = tree(self.top)
        code, out, err = self.cli('apply', '--check')
        self.assertEqual((code, err), (0, ''))
        for line in ('add new/added.txt', 'modify edit.txt', 'modify tool.sh (executable)', 'delete gone.txt'):
            self.assertIn(line, out.splitlines())
        self.assertIn('added=1 modified=2 deleted=1', out)
        self.assertEqual(tree(self.top), before)

    def test_the_command_line_finds_the_latest_run(self):
        self.make()
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/pi_lab.py'), 'apply', '--results-dir', str(self.top / 'results'),
                               '--project', str(self.project), '--yes', '--format', 'json'], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        document = json.loads(done.stdout)
        self.assertEqual((document['document_type'], document['status'], document['exit_code']), ('run_apply', 'APPLIED', 0))
        self.assertEqual((self.project / 'edit.txt').read_text(), 'one\n2\nthree\n')

    @needs_git
    def test_git_accepts_type_changes_and_links(self):
        self.make(seed_types, change_types)
        copy, patch = self.copy_project(), self.top / 'p'
        self.assertEqual(self.cli('diff', '--patch', str(patch))[0], 0)
        self.git_apply(patch, copy)
        (copy / '.env').unlink()
        self.assertEqual(files(copy), files(self.workspace))

    def test_type_changes_and_links(self):
        self.make(seed_types, change_types)
        code, out, err = self.cli('diff')
        self.assertEqual((code, err), (0, ''))
        # A file that becomes a link is two parts of the diff, and a link is shown by its text.
        self.assertEqual(out.count('diff --git a/becomes-link b/becomes-link\n'), 2)
        self.assertIn('new file mode 120000', out)
        self.assertIn('+tests/check.py\n\\ No newline at end of file\n', out)
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual(code, 0, out + err)
        (self.project / '.env').unlink()
        self.assertEqual(files(self.project), files(self.workspace))
        # A type change is a deletion and then an addition.
        rows = [(row['action'], row['path']) for row in self.applied()['applied']]
        for name in ('becomes-link', 'becomes-file'):
            self.assertLess(rows.index(('delete', name)), rows.index(('add', name)))
        self.assertLess(rows.index(('delete', 'folder/two.txt')), rows.index(('add', 'folder')))
        self.assertLess(rows.index(('delete', 'plain')), rows.index(('add', 'plain/inside/x')))

    def test_other_permission_bits_stay_and_only_the_executable_bit_is_taken(self):
        def start(project):
            seed(project)
            write(project / 'private', 'a', 0o600)
            write(project / 'private-tool', 'a', 0o600)
            write(project / 'shared', 'a', 0o664)
            write(project / 'was-tool', 'a', 0o755)

        def change(workspace):
            write(workspace / 'private', 'b', 0o644)
            os.chmod(workspace / 'private-tool', 0o755)
            os.chmod(workspace / 'shared', 0o600)
            os.chmod(workspace / 'was-tool', 0o644)
            write(workspace / 'open', 'x', 0o666)
            write(workspace / 'closed', 'x', 0o600)
            write(workspace / 'program', 'x', 0o755)
        self.make(start, change)
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual(code, 0, err)
        modes = {name: stat.S_IMODE((self.project / name).stat().st_mode)
                 for name in ('private', 'private-tool', 'shared', 'was-tool', 'open', 'closed', 'program')}
        self.assertEqual(modes, {'private': 0o600, 'private-tool': 0o700, 'shared': 0o664, 'was-tool': 0o644,
                                 'open': 0o644, 'closed': 0o600, 'program': 0o755})
        self.assertIn('1 path(s) differ only in permission bits', out)
        self.assertEqual(self.applied()['permissions_not_applied'], ['shared'])

    def test_only_directories_that_the_change_emptied_are_removed(self):
        def start(project):
            seed(project)
            write(project / 'deep/er/only.txt', 'x')
            write(project / 'kept/only.txt', 'x')
            write(project / 'mixed/only.txt', 'x')
            write(project / 'mixed/.env', 'not copied')
            (project / 'empty').mkdir()

        def change(workspace):
            shutil.rmtree(workspace / 'deep')
            (workspace / 'kept/only.txt').unlink()
            shutil.rmtree(workspace / 'mixed')
            (workspace / 'empty').rmdir()
        self.make(start, change)
        self.assertEqual(self.cli('apply', '--yes')[0], 0)
        self.assertEqual([name for name in names(self.project) if name.split('/')[0] in ('deep', 'kept', 'mixed', 'empty')],
                         ['empty', 'kept', 'mixed', 'mixed/.env'])
        self.assertEqual(self.applied()['removed_directories'], ['deep/er', 'deep'])

    def test_hard_links_of_a_project_file_are_not_written_through(self):
        outside = self.top / 'outside'

        def start(project):
            seed(project)
            os.link(project / 'edit.txt', outside)
        self.make(start)
        self.assertEqual(self.cli('apply', '--yes')[0], 0)
        self.assertEqual(outside.read_text(), 'one\ntwo\nthree\n')
        self.assertEqual((self.project / 'edit.txt').read_text(), 'one\n2\nthree\n')

    def test_omitted_paths_are_counted_by_rule_and_not_applied(self):
        def change(workspace):
            mutate(workspace)
            write(workspace / 'node_modules/x/index.js', 'x')
            write(workspace / 'sub/__pycache__/x', 'x')
            os.mkfifo(workspace / 'pipe')
        self.make(mutate=change)
        for command in (('apply', '--check'), ('apply', '--yes')):
            code, out, err = self.cli(*command)
            self.assertEqual(code, 0, err)
            self.assertIn('leaves out 3 path(s) (excluded-name:__pycache__ 1, excluded-name:node_modules 1, special-file 1)', out)
            self.assertIn('not applied', out)
        self.assertFalse((self.project / 'node_modules').exists() or (self.project / 'pipe').exists())

    def test_a_run_without_changes_applies_nothing(self):
        self.make(mutate=lambda workspace: None)
        before = tree(self.project)
        self.assertEqual(self.cli('apply', '--yes')[0], 0)
        self.assertEqual(tree(self.project), before)
        self.assertEqual(self.applied()['applied'], [])


class RefusedRunTests(Base):
    def test_one_changed_byte_is_project_changed(self):
        self.make()
        write(self.project / 'keep.txt', 'keeq\n')
        self.refuse('project-changed')

    def test_a_changed_file_that_the_copy_left_out_is_project_changed(self):
        self.make()
        write(self.project / '.env', 'TOKEN=other\n')
        self.refuse('project-changed')

    def test_failed_run_needs_allow_failed(self):
        self.make(check_exit=1)
        self.refuse('run-not-passed')
        self.assertEqual(self.cli('apply', '--yes', '--allow-failed')[0], 0)
        self.assertEqual((self.project / 'edit.txt').read_text(), 'one\n2\nthree\n')

    def test_unsealed_run(self):
        self.make()
        result = self.run_dir / 'result.json'
        self.edit('result.json', lambda value: value.update(sealed=False))
        self.refuse('run-not-sealed')
        result.unlink()
        self.refuse('run-not-sealed', '--allow-failed')

    def test_in_place_run_and_run_without_a_change_record(self):
        self.make(in_place=True)
        self.assertIn('worked in place', self.refuse('run-not-applicable'))
        self.edit('result.json', lambda value: value.update(workspace_mode='isolated-copy', changes=None))
        self.refuse('run-not-applicable')
        self.edit('result.json', lambda value: value.update(workspace_mode=None, status='BLOCKED'))
        self.refuse('run-not-passed')
        self.refuse('run-not-applicable', '--allow-failed')

    def test_damaged_records(self):
        self.make()
        good = {name: (self.run_dir / name).read_bytes() for name in ('changes.json', 'plan.json', 'result.json')}

        def drop_entry(value):
            value.pop('gone.txt')

        def drop_source(value):
            value['provenance']['source_sha256'] = None
        damages = [('changes.json', lambda value: value.update({'edit.txt': {'before': None, 'after': None}})),
                   ('changes.json', lambda value: value.update({'edit.txt': {'before': 'x', 'after': None}})),
                   ('changes.json', lambda value: value.update({'edit.txt': 'x'})),
                   ('changes.json', drop_entry),
                   ('plan.json', lambda value: value.update(name='other')),
                   ('result.json', drop_source),
                   ('result.json', lambda value: value['changes'].update(omitted='x')),
                   ('result.json', lambda value: value['protected_inputs'].update(link_targets=[3]))]
        for name, damage in damages:
            with self.subTest(file=name, damage=damage):
                self.edit(name, damage)
                self.refuse('change-record-invalid')
                (self.run_dir / name).write_bytes(good[name])
        # A name that occurs twice would hide one of its two entries.
        twice = b'{"gone.txt": ' + json.dumps(json.loads(good['changes.json'])['gone.txt']).encode() + b', ' + good['changes.json'].lstrip()[1:]
        for body in (b'', b'[]', twice, b'[' * 100000, b'\xff'):
            with self.subTest(body=body[:20]):
                (self.run_dir / 'changes.json').write_bytes(body)
                self.refuse('change-record-invalid')
        (self.run_dir / 'changes.json').unlink()
        self.refuse('change-record-invalid')
        write(self.top / 'elsewhere.json', good['changes.json'])
        os.symlink(self.top / 'elsewhere.json', self.run_dir / 'changes.json')
        self.refuse('change-record-invalid')

    def test_file_and_something_below_it_in_one_record(self):
        self.make()
        self.record({'new/added.txt/below': {'before': None, 'after': '0644:' + SHA}})
        self.refuse('change-record-invalid')

    def test_copy_changed_after_the_run(self):
        def added_again(workspace):
            write(workspace / 'gone.txt', 'gone\n')
        changes = {'content': lambda w: write(w / 'edit.txt', 'one\n3\nthree\n'), 'mode': lambda w: os.chmod(w / 'edit.txt', 0o755),
                   'removed': lambda w: (w / 'edit.txt').unlink(), 'deleted file is back': added_again,
                   'fifo': lambda w: ((w / 'edit.txt').unlink(), os.mkfifo(w / 'edit.txt')),
                   'link': lambda w: ((w / 'edit.txt').unlink(), os.symlink(self.project / 'edit.txt', w / 'edit.txt')),
                   'linked parent': lambda w: ((w / 'new').rename(self.top / 'moved'), os.symlink(self.top / 'moved', w / 'new'))}
        for name, change in changes.items():
            with self.subTest(change=name):
                self.make()
                change(self.workspace)
                self.refuse('workspace-changed')
                shutil.rmtree(self.top / 'moved', ignore_errors=True)
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()
        self.make()
        shutil.rmtree(self.workspace)
        self.refuse('workspace-changed')
        os.symlink(self.project, self.workspace)
        self.refuse('workspace-changed')

    @unittest.skipIf(AS_ROOT, 'root reads every file')
    def test_a_file_that_became_unreadable_is_not_deleted(self):
        # The record calls it deleted, because it could not be read; the copy still has it.
        self.make(mutate=lambda workspace: os.chmod(workspace / 'keep.txt', 0))
        self.assertIsNone(json.loads((self.run_dir / 'changes.json').read_text())['keep.txt']['after'])
        self.addCleanup(os.chmod, self.workspace / 'keep.txt', 0o644)
        before = files(self.project)
        code, _, err = self.cli('apply', '--yes')
        self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [workspace-changed]'))
        self.assertEqual(files(self.project), before)

    def test_project_directory_that_is_not_one(self):
        self.make()
        real = self.project
        for path, reason in ((self.top / 'missing', 'invalid-project'), (real / 'keep.txt', 'invalid-project'),
                             (Path('/'), 'invalid-project'), (self.workspace, 'path-inside-project'),
                             (self.top, 'path-inside-project')):
            with self.subTest(project=path):
                self.project = path
                self.refuse(reason)

    def test_another_apply_holds_the_project(self):
        import fcntl
        self.make()
        fd = os.open(self.project, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = tree(self.top)
        code, _, err = self.cli('apply', '--yes')
        self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [project-busy]'))
        self.assertEqual(tree(self.top), before)


class RefusedPathTests(Base):
    def test_protected_paths_in_both_directions_and_under_other_spellings(self):
        cases = [('tests', 'tests/check.py'), ('tests/check.py', 'tests/check.py'), ('tests/data/golden', 'tests/data'),
                 ('tests', 'Tests/other.py'), ('docs/r\u00e9sum\u00e9', 'docs/re\u0301sume\u0301'), ('tests', 'te\u200dsts/x')]
        for protected, path in cases:
            with self.subTest(protected=protected, path=path):
                def start(project):
                    seed(project)
                    write(project / 'tests/data/golden', 'golden')
                    write(project / 'docs/r\u00e9sum\u00e9', 'cv')
                self.make(start, protected=[protected])
                # Only changes.json: the path is refused before the numbers of the record are compared.
                self.edit('changes.json', lambda value: value.update({path: {'before': None, 'after': '0644:' + SHA}}))
                self.refuse('protected-path')
                self.record({})
                self.refuse('protected-path', '--allow-failed')
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def test_an_agent_that_changed_a_protected_file(self):
        self.make(mutate=lambda workspace: write(workspace / 'tests/check.py', 'assert 1\n'), protected=['tests'])
        self.refuse('run-not-passed')
        self.refuse('protected-path', '--allow-failed')

    def test_target_of_a_protected_link(self):
        def start(project):
            seed(project)
            os.symlink('../keep.txt', project / 'tests/data')
        self.make(start, lambda workspace: write(workspace / 'keep.txt', 'changed'), protected=['tests'])
        self.refuse('protected-path', '--allow-failed')
        # The sealed result still names the target when the separate record is gone.
        (self.run_dir / 'protected-links.json').unlink()
        self.refuse('protected-path', '--allow-failed')

    def test_paths_that_leave_the_project_or_are_reserved(self):
        self.make()
        write(self.top / 'outside.txt', 'outside')
        value = {'before': None, 'after': '0644:' + SHA}
        for path in ('../outside.txt', 'a/../../outside.txt', '..', '.', '', '/etc/hosts', str(self.top / 'outside.txt'), 'a//b',
                     './edit.txt', 'a/./b', 'a/', 'nul\0', '\ud800', '.git/config', 'sub/.git/hooks/x', '.GIT/config',
                     '.g\u200dit/config', '.git./config', 'GIT~1/config', '.pi-lab/x', 'a/.pi-runtime/x', '.Pi-Lab/x',
                     'node_modules/x', '.ssh/config'):
            with self.subTest(path=path):
                kept = (self.run_dir / 'changes.json').read_bytes(), (self.run_dir / 'result.json').read_bytes()
                self.record({path: value})
                self.refuse('unsafe-change-path')
                code, _, err = self.cli('diff')
                self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [unsafe-change-path]'))
                (self.run_dir / 'changes.json').write_bytes(kept[0])
                (self.run_dir / 'result.json').write_bytes(kept[1])

    def test_path_through_a_link_of_the_project(self):
        outside = self.top / 'outside'
        outside.mkdir()
        write(outside / 'victim.txt', 'victim')

        def start(project):
            seed(project)
            os.symlink(outside, project / 'door')
            os.symlink('tests', project / 'inner')
        for path in ('door/new.txt', 'door/victim.txt', 'inner/new.txt', 'keep.txt/new.txt'):
            with self.subTest(path=path):
                def change(workspace):
                    # The copy has no such link, so the agent can make a directory of that name.
                    if (workspace / path.split('/')[0]).is_file():
                        (workspace / path.split('/')[0]).unlink()
                    write(workspace / path, 'new')
                self.make(start, change)
                if path.startswith('keep'):
                    # Without the deletion of the file, its new children have nowhere to go.
                    self.edit('changes.json', lambda value: value.pop('keep.txt'))
                    self.edit('result.json', lambda value: value['changes'].update(type_changed=0))
                self.refuse('unsafe-change-path')
                self.assertEqual(sorted(os.listdir(outside)), ['victim.txt'])
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def test_links_that_must_not_be_created(self):
        def start(project):
            seed(project)
            os.symlink('/etc', project / 'absolute')  # Not copied, so the agent does not see it.
            write(project / 'node_modules/x', 'x')
        targets = {'x': '/etc/hosts', 'up': '../outside', 'sub/up': '../../outside', 'down/up': 'a/../../../outside',
                   'chain': 'first', 'secret': '.env', 'ignored': 'node_modules/x', 'git': '.git/config', 'git2': './.GIT',
                   'through': 'absolute/hosts', 'itself': 'itself'}
        for name, target in targets.items():
            with self.subTest(link=name, target=target):
                def change(workspace):
                    os.symlink('keep.txt', workspace / 'first')
                    (workspace / name).parent.mkdir(exist_ok=True)
                    os.symlink(target, workspace / name)
                self.make(start, change)
                self.refuse('unsafe-change-path')
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def test_a_dangling_link_inside_the_project_is_applied_as_a_link(self):
        self.make(mutate=lambda workspace: os.symlink('build/later', workspace / 'out'))
        self.assertEqual(self.cli('apply', '--yes')[0], 0)
        self.assertEqual(os.readlink(self.project / 'out'), 'build/later')

    def test_a_file_that_the_copy_left_out_is_never_overwritten(self):
        for name, options in (('.env', {}), ('keep.txt', {'exclude': ['keep.txt']}), ('tests/check.py', {'exclude': ['tests']}),
                              ('plain-link', {})):
            with self.subTest(path=name):
                def start(project):
                    seed(project)
                    os.symlink('/dev/null', project / 'plain-link')
                self.make(start, lambda workspace: write(workspace / name, 'from the agent'), **options)
                self.assertIsNone(json.loads((self.run_dir / 'changes.json').read_text())[name]['before'])
                self.refuse('uncopied-path-exists')
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def test_a_directory_with_something_left_out_is_not_replaced_by_a_file(self):
        for extra in ('folder/.env', 'folder/node_modules/x', 'folder/void/'):
            with self.subTest(extra=extra):
                def start(project):
                    seed(project)
                    write(project / 'folder/a', 'a')
                    (project / extra).mkdir(parents=True) if extra.endswith('/') else write(project / extra, 'kept')

                def change(workspace):
                    shutil.rmtree(workspace / 'folder')
                    write(workspace / 'folder', 'a file')
                self.make(start, change)
                self.refuse('uncopied-path-exists')
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def folds(self):
        write(self.top / 'probe', '')
        return (self.top / 'PROBE').exists()

    def test_two_spellings_of_one_path(self):
        value = {'before': None, 'after': '0644:' + SHA}
        self.make()
        # Two Unicode forms are refused on every file system, two cases only where they are one path.
        self.record({'caf\u00e9': value, 'cafe\u0301': value})
        self.refuse('unsafe-change-path')
        shutil.rmtree(self.project)
        (self.top / 'results/latest').unlink()

        def rename(workspace):
            (workspace / 'keep.txt').rename(workspace / 'Keep.txt')
        self.make(mutate=rename)
        self.assertEqual(set(json.loads((self.run_dir / 'changes.json').read_text())), {'keep.txt', 'Keep.txt'})
        if self.folds():
            self.refuse('unsafe-change-path')
        else:
            self.assertEqual(self.cli('apply', '--yes')[0], 0)
            self.assertEqual([name for name in names(self.project) if name.lower() == 'keep.txt'], ['Keep.txt'])

    def test_new_path_that_is_another_spelling_of_something_in_the_project(self):
        self.make(lambda project: (seed(project), write(project / '.Env.local', 'x'), write(project / 'Data/x', 'x')),
                  lambda workspace: (write(workspace / '.env.LOCAL', 'agent'), shutil.rmtree(workspace / 'Data'),
                                     write(workspace / 'dATA/y', 'y')))
        if self.folds():
            self.refuse('unsafe-change-path')  # Data and dATA are one directory here.
        else:
            self.assertEqual(self.cli('apply', '--yes')[0], 0)
            self.assertEqual((self.project / '.Env.local').read_text(), 'x')
        shutil.rmtree(self.project)
        (self.top / 'results/latest').unlink()
        self.make(lambda project: (seed(project), write(project / '.Env.local', 'x')),
                  lambda workspace: write(workspace / '.env.LOCAL', 'agent'))
        if self.folds():
            self.refuse('uncopied-path-exists')


class WritePhaseTests(Base):
    def entries(self, record):
        return [(row['action'], row['path']) for row in record['applied']], [(row['action'], row['path']) for row in record['not_applied']]

    def assert_truthful(self, original):
        """apply.json agrees with the project for every step, and nothing temporary is left."""
        record, now, theirs = self.applied(), files(self.project), files(self.workspace)
        self.assertEqual([name for name in names(self.project) if '.pi-apply-' in name], [])
        done, open_steps = self.entries(record)
        for action, path in done:
            if action == 'delete':
                self.assertTrue(path not in now or ('add', path) in done, path)
            else:
                self.assertEqual(now[path], theirs[path], path)
        touched = {path for _, path in done}
        for action, path in open_steps:
            if path not in touched:
                self.assertEqual(now.get(path), original.get(path), path)
        self.assertEqual({path for path in now if path not in touched}, {path for path in original if path not in touched})
        return record

    @unittest.skipIf(AS_ROOT, 'root writes everywhere')
    def test_a_deletion_that_fails_half_way(self):
        def start(project):
            seed(project)
            write(project / 'locked/a', 'a')

        def change(workspace):
            mutate(workspace)
            (workspace / 'locked/a').unlink()
        self.make(start, change)
        original = files(self.project)
        os.chmod(self.project / 'locked', 0o555)
        self.addCleanup(os.chmod, self.project / 'locked', 0o755)
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [apply-failed]'))
        record = self.assert_truthful(original)
        self.assertEqual(record['status'], 'FAILED')
        self.assertEqual(self.entries(record)[1], [('delete', 'locked/a')])
        self.assertIn('locked/a', record['error'])
        # The message says the same.
        done, open_ = err.split('Not applied: ')
        self.assertIn('delete locked/a', open_)
        for path in ('edit.txt', 'gone.txt', 'tool.sh', 'new/added.txt'):
            self.assertIn(path, done)

    @unittest.skipIf(AS_ROOT, 'root writes everywhere')
    def test_a_directory_that_cannot_be_written_is_found_before_anything_changes(self):
        def start(project):
            seed(project)
            write(project / 'locked/a', 'a')

        def change(workspace):
            mutate(workspace)
            write(workspace / 'locked/a', 'b')
        self.make(start, change)
        original = files(self.project)
        os.chmod(self.project / 'locked', 0o555)
        self.addCleanup(os.chmod, self.project / 'locked', 0o755)
        self.assertEqual(self.cli('apply', '--yes')[0], 2)
        self.assertEqual(files(self.project), original)
        self.assertEqual((self.applied()['applied'], self.applied()['created_directories']), ([], []))

    def test_every_rename_can_fail(self):
        real = os.rename
        for index in range(3):
            with self.subTest(rename=index):
                self.make()
                original, calls = files(self.project), []

                def fail(*args, **options):
                    if 'src_dir_fd' in options:
                        calls.append(args)
                        if len(calls) == index + 1:
                            raise OSError(28, 'No space left on device')
                    return real(*args, **options)
                with mock.patch.object(run_changes.workspace_patch, 'check_capabilities'), \
                        mock.patch.object(run_changes.os, 'rename', side_effect=fail):
                    code, _, err = self.cli('apply', '--yes')
                self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [apply-failed]'))
                record = self.assert_truthful(original)
                self.assertEqual((record['status'], len(record['applied'])), ('FAILED', index))
                self.assertEqual((self.project / 'new').exists(), ('add', 'new/added.txt') in self.entries(record)[0])
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def test_an_interrupt_stops_between_two_steps(self):
        for method, index, done in (('prepare', 0, 0), ('prepare', 2, 0), ('place', 0, 1), ('place', 2, 3), ('delete', 0, 4)):
            with self.subTest(method=method, index=index):
                self.make()
                original, calls = files(self.project), []
                real = getattr(run_changes.Writer, method)

                def step(writer, value):
                    real(writer, value)
                    calls.append(value)
                    if len(calls) == index + 1:
                        os.kill(os.getpid(), signal.SIGINT)
                with mock.patch.object(run_changes.Writer, method, step):
                    code, _, err = self.cli('apply', '--yes', '--format', 'json')
                self.assertEqual(code, 130)
                self.assertEqual(json.loads(err)['status'], 'INTERRUPTED')
                record = self.assert_truthful(original)
                self.assertEqual(len(record['applied']), done)
                # The last deletion was complete, so nothing was left to interrupt.
                self.assertEqual(record['status'], 'APPLIED' if done == 4 else 'INTERRUPTED')
                self.assertEqual(json.loads(self.raw)['status'], record['status'])
                shutil.rmtree(self.project)
                (self.top / 'results/latest').unlink()

    def test_a_project_file_that_changes_during_the_writes_is_kept(self):
        self.make()
        real = run_changes.Writer.prepare

        def prepare(writer, step):
            real(writer, step)
            write(self.project / 'edit.txt', 'typed meanwhile')
            write(self.project / 'new/added.txt', 'typed meanwhile')
        with mock.patch.object(run_changes.Writer, 'prepare', prepare):
            self.assertEqual(self.cli('apply', '--yes')[0], 2)
        self.assertEqual((self.project / 'edit.txt').read_text(), 'typed meanwhile')
        self.assertEqual((self.project / 'new/added.txt').read_text(), 'typed meanwhile')

    def test_a_parent_that_becomes_a_link_during_the_writes_is_not_followed(self):
        outside = self.top / 'outside'
        outside.mkdir()
        self.make(mutate=lambda workspace: write(workspace / 'tests/check.py', 'changed'))
        real = run_changes.Writer.prepare

        def prepare(writer, step):
            real(writer, step)
            (self.project / 'tests').rename(self.top / 'moved')
            os.symlink(self.top / 'moved', self.project / 'tests')
        with mock.patch.object(run_changes.Writer, 'prepare', prepare):
            code, _, err = self.cli('apply', '--yes')
        self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [apply-failed]'))
        self.assertEqual((self.top / 'moved/check.py').read_text(), 'assert True\n')
        self.assertEqual(self.applied()['applied'], [])
        # The temporary file went with the directory; the record names it instead of hiding it.
        self.assertEqual(len(self.applied()['temporary_files_left']), 1)

    def test_a_run_directory_without_room_for_the_record_changes_nothing(self):
        self.make()
        os.symlink(self.top / 'elsewhere', self.run_dir / 'apply.json')
        before = tree(self.project)
        self.assertEqual(self.cli('apply', '--yes')[0], 2)
        self.assertEqual(tree(self.project), before)
        self.assertFalse((self.top / 'elsewhere').exists())


class ConfirmationTests(Base):
    def test_without_a_terminal_yes_is_required(self):
        self.make()
        for options in ((), ('--format', 'json')):
            before = tree(self.top)
            code, out, err = self.cli('apply', *options)
            self.assertEqual(code, 2)
            self.assertIn('confirmation-required', err)
            self.assertEqual(tree(self.top), before)
        self.assertEqual(json.loads(out)['reason'], 'confirmation-required')

    def ask(self, answer, while_open=lambda: None, options=()):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        child = subprocess.Popen([sys.executable, str(ROOT / 'scripts/pi_lab.py'), 'apply', '--run', str(self.run_dir),
                                  '--project', str(self.project), *options], stdin=slave, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        os.close(slave)
        asked = b''
        while not asked.endswith(b'[y/N] ') and select.select([child.stderr], [], [], 30)[0]:
            byte = os.read(child.stderr.fileno(), 1)
            if not byte:
                break
            asked += byte
        while_open()
        if answer:
            os.write(master, answer)
        out, err = child.communicate(timeout=30)
        return child.returncode, asked.decode(), out.decode(), err.decode()

    def test_a_terminal_is_asked_once(self):
        self.make()
        before = tree(self.project)
        for answer in (b'n\n', b'\n', b'\x04'):
            code, asked, _, err = self.ask(answer)
            self.assertEqual(code, 2, err)
            self.assertEqual(asked.count('[y/N]'), 1)
            self.assertIn('confirmation-required', err)
            self.assertEqual(tree(self.project), before)
        # What changed while the question was open is seen.
        code, _, _, err = self.ask(b'y\n', lambda: write(self.project / 'keep.txt', 'edited'))
        self.assertEqual(code, 2)
        self.assertIn('project-changed', err)
        self.assertFalse((self.run_dir / 'apply.json').exists())
        write(self.project / 'keep.txt', 'keep\n')
        code, _, out, err = self.ask(b'y\n')
        self.assertEqual(code, 0, err)
        self.assertIn('Applied: added=1 modified=2 deleted=1', out)

    def test_json_never_asks_on_a_terminal(self):
        self.make()
        code, asked, out, _ = self.ask(b'', options=('--format', 'json'))
        self.assertEqual((code, json.loads(asked)['reason'], json.loads(out)['reason']),
                         (2, 'confirmation-required', 'confirmation-required'))


class DiffTests(Base):
    # By line, and with the one replacement that stands in for a comparison that is too large.
    LIMITS = (('compared', change_diff.PAIR_LIMIT), ('replaced', 0))

    @needs_git
    def test_git_accepts_every_text_shape(self):
        self.make(seed_shapes, change_shapes)
        for name, limit in self.LIMITS:
            with self.subTest(limit=name), mock.patch.object(change_diff, 'PAIR_LIMIT', limit):
                copy, patch = self.copy_project('copy-' + name), self.top / (name + '.patch')
                self.assertEqual(self.cli('diff', '--patch', str(patch))[0], 0)
                self.git_apply(patch, copy)
                (copy / '.env').unlink()
                self.assertEqual(files(copy), files(self.workspace))

    def test_every_text_shape_is_in_the_diff_and_its_names_are_quoted(self):
        self.make(seed_shapes, change_shapes)
        for name, limit in self.LIMITS:
            with self.subTest(limit=name), mock.patch.object(change_diff, 'PAIR_LIMIT', limit):
                patch = self.top / (name + '.patch')
                code, _, err = self.cli('diff', '--patch', str(patch))
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(self.cli('diff')[0], 0)
                self.assertEqual(self.raw, patch.read_bytes())
                lines = self.raw.split(b'\n')
                self.assertEqual(sum(line.startswith(b'diff --git ') for line in lines), len(SHAPES) + 2)  # both, tool.sh
                # No control character of a name is in the headers.
                headers = [line for line in lines if line.startswith((b'diff --git', b'--- ', b'+++ '))]
                self.assertFalse(any(byte < 32 and byte != 9 for line in headers for byte in line))
                self.assertIn(b'+++ "b/tab\\tbell\\anew\\nline"', lines)
                self.assertIn(b'+++ b/with space\t', lines)
                # The executable bit is in the diff, with and without a change of the content.
                for path in (b'both', b'tool.sh'):
                    header = b'diff --git a/%s b/%s\nold mode 100644\nnew mode 100755\n' % (path, path)
                    self.assertIn(header, self.raw)

    def test_binary_file_is_listed_without_its_content(self):
        self.make(mutate=lambda workspace: (mutate(workspace), write(workspace / 'image', b'\0\1')))
        code, out, err = self.cli('diff')
        self.assertEqual(code, 0)
        self.assertIn('Binary files /dev/null and b/image differ', out)
        self.assertNotIn('\0', out)
        self.assertIn('1 binary', err)
        self.assertIn('image | binary', self.cli('diff', '--stat')[1])

    @needs_git
    def test_git_refuses_a_diff_with_a_binary_file_instead_of_leaving_it_out(self):
        self.make(mutate=lambda workspace: (mutate(workspace), write(workspace / 'image', b'\0\1')))
        patch = self.top / 'p'
        self.assertEqual(self.cli('diff', '--patch', str(patch))[0], 0)
        done = self.git(patch, self.project, '--check')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(b'image', done.stderr)

    def test_changed_project_prints_the_paths_only(self):
        self.make()
        write(self.project / 'keep.txt', 'other')
        code, out, err = self.cli('diff')
        self.assertEqual(code, 0)
        self.assertEqual(sorted(out.splitlines()), ['add new/added.txt', 'delete gone.txt', 'modify edit.txt', 'modify tool.sh (executable)'])
        self.assertIn('not in the state that the run copied', err)
        document = json.loads(self.cli('diff', '--format', 'json')[1])
        self.assertEqual((document['status'], document['files'], document['patch']), ('PATHS_ONLY', None, None))
        self.assertEqual(len(document['paths']), 4)
        patch = self.top / 'p'
        code, _, err = self.cli('diff', '--patch', str(patch))
        self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [project-changed]'))
        self.assertFalse(patch.exists())

    def test_diff_shows_nothing_of_a_file_that_the_copy_left_out(self):
        self.make(mutate=lambda workspace: write(workspace / '.env', 'agent\n'))
        code, out, err = self.cli('diff')
        self.assertEqual((code, out), (0, 'add .env\n'))
        self.assertIn('did not copy', err)
        self.assertNotIn('synthetic', out + err)

    def test_patch_file_is_never_overwritten(self):
        self.make()
        for target in (self.project / 'keep.txt', self.top / 'dangling'):
            if not target.exists():
                os.symlink(self.top / 'nowhere', target)
            before = tree(self.top)
            code, _, err = self.cli('diff', '--patch', str(target))
            self.assertEqual((code, err.split(':')[0]), (2, 'BLOCKED [output-exists]'))
            self.assertEqual(tree(self.top), before)
        self.assertIn('[output-invalid]', self.cli('diff', '--patch', str(self.top / 'missing/p'))[2])
        code, _, err = self.cli('diff', '--patch', str(self.project / 'p'))
        self.assertEqual(code, 0)
        self.assertIn('inside the project', err)

    def test_json_document_and_failed_run(self):
        self.make(check_exit=1)
        code, out, err = self.cli('diff', '--format', 'json')
        document = json.loads(out)
        self.assertEqual((code, err, document['document_type'], document['run_status']), (0, '', 'run_diff', 'FAIL'))
        self.assertEqual(document['patch'], self.cli('diff')[1])
        rows = {row['path']: row for row in document['files']}
        self.assertEqual((rows['edit.txt']['insertions'], rows['edit.txt']['deletions'], rows['gone.txt']['change']), (1, 1, 'deleted'))

    def test_json_failure_is_one_document_on_each_stream(self):
        self.make()
        (self.run_dir / 'result.json').unlink()
        for command, kind in ((('diff',), 'run_diff'), (('apply', '--yes'), 'run_apply')):
            code, out, err = self.cli(*command, '--format', 'json')
            document, failure = json.loads(out), json.loads(err)
            self.assertEqual((code, document['document_type'], document['exit_code']), (2, kind, 2))
            self.assertEqual((document['reason'], failure['reason']), ('run-not-sealed', 'run-not-sealed'))

    def test_names_and_contents_cannot_drive_a_terminal(self):
        name = 'evil\x1b[2J\u202e.txt'
        self.make(mutate=lambda workspace: write(workspace / name, 'x\x1b]0;title\x07\n\tok\n'))
        for command in (('diff', '--stat'), ('apply', '--check'), ('apply', '--yes')):
            code, out, err = self.cli(*command)
            self.assertEqual(code, 0)
            self.assertNotIn('\x1b', out + err)
            self.assertNotIn('\u202e', out + err)
            self.assertIn('\\x1b[2J', out)
        shown = run_changes.visible(lab, b'+x\x1b]0;title\x07\n+\tok\n')
        self.assertEqual(shown, b'+x\\x1b]0;title\\x07\n+\tok\n')


if __name__ == '__main__':
    unittest.main()
