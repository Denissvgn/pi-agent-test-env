"""The project snapshot: relative links, --include, the one-line summary and the saved record.

The snapshot decides which files of a user's project reach a sandbox that an AI agent controls, so
these tests use hostile and careless trees as well as the ordinary one."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import application_credentials
import pi_lab as lab
from test_results import fixture, mocked_suite

SENTINEL = 'SENTINEL-SECRET-0123456789'


def write(path, text='plain'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def listing(root):
    """Every path below root without following links: relative path -> 'file', 'dir' or 'link -> text'."""
    result = {}
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(base) / name
            rel = path.relative_to(root).as_posix()
            result[rel] = ('link -> ' + os.readlink(path)) if path.is_symlink() else 'dir' if path.is_dir() else 'file'
    return result


def contents(root):
    """The bytes of every regular file below root, without following links."""
    found = b''
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(base) / name
            if not path.is_symlink():
                found += path.read_bytes()
    return found


def run_project(populate, include=(), exclude=(), mutate=None, plan=None, **options):
    """Run the mocked suite on a project made by `populate(project)`; return what the agent stage saw."""
    seen = {}
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        top = Path(td)
        args = fixture(top)
        populate(top / 'project')
        args.include, args.exclude = list(include), list(exclude)
        for name, value in options.items():
            setattr(args, name, value)
        if plan:
            lab.save(Path(args.plan), plan)

        def fake_stage(a, image, run, workspace, label, operation, **kw):
            (run / label).mkdir(exist_ok=True)
            seen.setdefault('stages', {})[label] = listing(workspace)
            if label.startswith('agent'):
                seen['workspace'] = listing(workspace)
                if mutate:
                    mutate(workspace)
            return {'exit_code': 0, 'cleanup_confirmed': True}
        mocked_suite(stack)
        stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=fake_stage))
        error = io.StringIO()
        stack.enter_context(contextlib.redirect_stderr(error))
        seen['code'] = lab.run_suite(args)
        run = (top / 'results' / 'latest').resolve()
        seen['stderr'] = error.getvalue()
        seen['summary'] = lab.controls.read(run / 'summary.json')
        seen['result'] = lab.controls.read(run / 'result.json')
        seen['before'] = lab.controls.read(run / 'files-before.json')
        seen['changes'] = lab.controls.read(run / 'changes.json') if (run / 'changes.json').exists() else None
        seen['workspace_path'] = run / 'workspace'
        seen['project'] = top / 'project'
    return seen


def standard_project(project):
    write(project / 'main.py', 'print(1)')
    write(project / 'config' / 'app.cfg', 'cfg')
    write(project / '.env.example', 'KEY=')
    write(project / 'certs' / 'server.pem', SENTINEL)
    os.symlink('main.py', project / 'entry')
    os.symlink('../main.py', project / 'config' / 'up')


class AcceptanceTests(unittest.TestCase):
    """A project with a relative link inside the tree, .env.example and a *.pem file."""

    def lines(self, text):
        return [line for line in text.splitlines() if line.startswith('Snapshot:')]

    def test_default_copy_has_the_links_but_not_env_example_or_pem(self):
        seen = run_project(standard_project)
        self.assertEqual(seen['code'], 0)
        tree = seen['workspace']
        self.assertEqual(tree['entry'], 'link -> main.py')
        self.assertEqual(tree['config/up'], 'link -> ../main.py')
        self.assertNotIn('.env.example', tree)
        self.assertNotIn('certs/server.pem', tree)
        line, = self.lines(seen['stderr'])
        self.assertIn('skipped 2 paths', line)
        self.assertIn('2 secret patterns', line)  # .env.example and the *.pem file
        self.assertEqual(seen['summary']['copy']['links_copied'], 2)
        self.assertEqual(seen['summary']['copy']['includes'], [])

    def test_env_example_is_copied_only_with_include_and_pem_never(self):
        seen = run_project(standard_project, include=['.env.example', '*.pem'])
        tree = seen['workspace']
        self.assertEqual(tree['.env.example'], 'file')
        self.assertNotIn('certs/server.pem', tree)
        self.assertEqual(tree['entry'], 'link -> main.py')
        line, = self.lines(seen['stderr'])
        self.assertIn('--include restored 1', line)
        self.assertIn('--include never restores 1', line)
        record = seen['summary']['copy']
        self.assertEqual(record['includes'], ['.env.example', '*.pem'])
        self.assertEqual(record['included'], ['.env.example'])
        self.assertEqual(record['include_refused'], ['certs/server.pem'])
        self.assertEqual(record['include_unmatched'], [])
        self.assertIn('certs/server.pem', record['skipped'])
        self.assertNotIn(SENTINEL, json.dumps(seen['summary']))
        self.assertNotIn(SENTINEL.encode(), contents(seen['workspace_path']))

    def test_one_summary_line_even_when_nothing_was_skipped(self):
        seen = run_project(lambda p: write(p / 'main.py'))
        line, = self.lines(seen['stderr'])
        self.assertIn('skipped 0 paths', line)

    def test_a_pattern_that_matches_nothing_is_said_so(self):
        seen = run_project(standard_project, include=['.env.example', 'nothing-like-this', '../outside', '/etc/passwd'])
        warnings = [line for line in seen['stderr'].splitlines() if line.startswith('--include ')]
        self.assertEqual(len(warnings), 3)
        for pattern in ('nothing-like-this', '../outside', '/etc/passwd'):
            self.assertTrue(any(f"'{pattern}'" in line for line in warnings), pattern)
        self.assertEqual(seen['summary']['copy']['include_unmatched'], ['nothing-like-this', '../outside', '/etc/passwd'])

    def test_the_help_of_the_option_states_the_default_and_the_limits(self):
        action = next(a for a in lab.parser()._subparsers._group_actions[0].choices['run']._actions if '--include' in a.option_strings)
        self.assertIn('default: none', action.help)
        for never in ('*.pem', '*.key', 'id_*', 'version-control'):
            self.assertIn(never, action.help)


class IncludeNeverRestoresTests(unittest.TestCase):
    def tree(self, project):
        for name in ('server.pem', 'SERVER.PEM', 'Mixed.Pem', 'deploy.key', 'DEPLOY.KEY', 'id_rsa', 'ID_RSA', 'id_rsa.pub',
                     'id_ed25519', 'Id_Ed25519', 'id_ecdsa', 'ID_DSA.pub', 'nested/deep/id_rsa', 'nested/x.pem',
                     'certs/server.pem', 'certs/sub/other.key', '.git/config', '.GIT/config'):
            write(project / name, SENTINEL)
        for name in ('.env', '.env.example', '.env.local', 'ok.txt'):
            write(project / name, 'allowed-when-asked')
        # A directory a secret pattern skips, holding both kinds of file.
        write(project / '.env.d' / 'ok.txt', 'inside a restored directory')
        write(project / '.env.d' / 'id_rsa', SENTINEL)
        write(project / '.env.d' / 'a.pem', SENTINEL)
        write(project / 'dir.pem' / 'inside.txt', SENTINEL)

    PATTERNS = ['*.pem', '*.PEM', 'server.pem', './server.pem', 'certs/server.pem', './certs/server.pem', 'certs/*', 'certs', 'certs/',
                '*', '**', '?*', '*.*', 'id_*', 'ID_*', 'ID_RSA', 'id_rsa', 'id_rsa*', '*rsa*', '*.key', '*.KEY', 'nested/deep/id_rsa',
                'nested/*', '**/*.pem', '[a-z]*', '.env.d', '.env.d/*', '.env.d/id_rsa', '.env.d/a.pem', 'dir.pem', 'dir.pem/*',
                '.git', '.git/config', '.GIT', 'Mixed.Pem', 'mixed.pem']

    def test_no_pattern_brings_back_a_key_a_certificate_or_version_control(self):
        for pattern in self.PATTERNS:
            with self.subTest(pattern=pattern), tempfile.TemporaryDirectory() as td:
                top = Path(td)
                self.tree(top / 'src')
                lab.snapshot(top / 'src', top / 'dst', [], 5, include=[pattern])
                self.assertNotIn(SENTINEL.encode(), contents(top / 'dst'))
                found = listing(top / 'dst')
                for path in found:
                    names = [part.casefold() for part in path.split('/')]
                    self.assertNotIn('.git', names)
                    self.assertFalse(names[-1].endswith(('.pem', '.key')) or names[-1].startswith('id_'), path)

    def test_every_pattern_at_once_and_a_directory_pattern_that_holds_a_key(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            self.tree(top / 'src')
            report = {}
            lab.snapshot(top / 'src', top / 'dst', [], 5, include=self.PATTERNS + ['.env', '.env.*'], report=report)
            found = listing(top / 'dst')
            self.assertEqual(found['.env.example'], 'file')
            self.assertEqual(found['.env.d/ok.txt'], 'file')  # The directory came back; its keys did not.
            self.assertNotIn('.env.d/id_rsa', found)
            self.assertNotIn('.env.d/a.pem', found)
            self.assertNotIn('dir.pem', found)
            self.assertNotIn(SENTINEL.encode(), contents(top / 'dst'))
            self.assertIn('.env.d/id_rsa', report['refused'])

    def test_an_include_cannot_reach_version_control_a_built_in_name_a_user_exclude_or_the_outside(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'ok.txt')
            write(top / 'src' / '.git' / 'HEAD')
            write(top / 'src' / 'node_modules' / 'm' / '.env.example')
            write(top / 'src' / '.ssh' / 'config')
            write(top / 'src' / '.npmrc', SENTINEL)
            write(top / 'src' / 'private.env.example')
            write(top / 'src' / 'build' / '.env.example')
            write(top / 'outside' / '.env.example', SENTINEL)
            patterns = ['.git', '.git/HEAD', 'node_modules', 'node_modules/m/.env.example', '.ssh', '.ssh/config', '.npmrc',
                        '../outside/.env.example', '../outside', '/etc/passwd', str(top / 'outside' / '.env.example'), 'build',
                        'build/.env.example', '', '.']
            report = {}
            lab.snapshot(top / 'src', top / 'dst', ['build'], 5, include=patterns, report=report)
            self.assertEqual(sorted(listing(top / 'dst')), ['ok.txt', 'private.env.example'])
            self.assertNotIn(SENTINEL.encode(), contents(top / 'dst'))
            self.assertEqual(report['included'], [])

    def test_case_does_not_hide_a_secret_from_the_default_copy(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            for name in ('ID_RSA', 'Id_Ed25519.pub', '.ENV', '.Env.Local', 'KEY.PEM', 'tls.Key', '.GIT/config', 'NODE_MODULES/x', '.NpmRc'):
                write(top / 'src' / name, SENTINEL)
            write(top / 'src' / 'ok.txt')
            lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(sorted(listing(top / 'dst')), ['ok.txt'])

    def test_user_exclude_wins_over_include_and_keeps_its_case(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / '.env.example'); write(top / 'src' / '.env.sample'); write(top / 'src' / 'Notes.txt')
            lab.snapshot(top / 'src', top / 'dst', ['.env.example', 'notes.txt'], 5, include=['.env.*'])
            self.assertEqual(sorted(listing(top / 'dst')), ['.env.sample', 'Notes.txt'])

    def test_include_patterns_ignore_the_case_of_the_name_they_name(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / '.ENV.Example')
            lab.snapshot(top / 'src', top / 'dst', [], 5, include=['.env.example'])
            self.assertEqual(sorted(listing(top / 'dst')), ['.ENV.Example'])

    def test_control_characters_in_names_and_patterns_never_reach_the_terminal_line(self):
        evil = 'x\n\x1b[31mred.pem'
        pattern = 'no\nmatch\x1b[2J'
        seen = run_project(lambda p: (write(p / 'ok.txt'), write(p / evil, SENTINEL), write(p / 'a\tb\n.env.local')),
                           include=[pattern])
        self.assertNotIn('\x1b', seen['stderr'])
        for line in seen['stderr'].splitlines():
            self.assertFalse(line.startswith('red.pem') or line.startswith('\x1b'), line)
        warnings = [line for line in seen['stderr'].splitlines() if line.startswith('--include ')]
        self.assertEqual(len(warnings), 1)
        self.assertIn('\\x0a', warnings[0]); self.assertIn('\\x1b', warnings[0])
        self.assertEqual(sum(line.startswith('Snapshot:') for line in seen['stderr'].splitlines()), 1)
        self.assertNotIn(evil, seen['stderr'])
        self.assertIn(evil, seen['summary']['copy']['skipped'])  # The record is JSON and keeps the exact name.


class LinkTests(unittest.TestCase):
    def copy(self, populate, **kw):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'outside.txt', SENTINEL)
            (top / 'src').mkdir()
            populate(top / 'src', top)
            report = {}
            result = lab.snapshot(top / 'src', top / 'dst', kw.pop('additional', []), kw.pop('limit', 5), report=report, **kw)
            found = listing(top / 'dst')
            self.assertNotIn(SENTINEL.encode(), contents(top / 'dst'))
            # Whatever link came across must land on a regular file inside the copy.
            real = (top / 'dst').resolve()
            for path, shape in found.items():
                if shape.startswith('link'):
                    target = (top / 'dst' / path).resolve()
                    self.assertTrue(target.is_file() and real in target.parents, path)
            return found, result, report

    def test_links_that_stay_inside_are_copied_as_links(self):
        def make(src, top):
            write(src / 'a.txt'); write(src / 'sub' / 'inner.txt')
            os.symlink('a.txt', src / 'link'); os.symlink('../a.txt', src / 'sub' / 'up')
            os.symlink('./inner.txt', src / 'sub' / 'dot'); os.symlink('sub/../a.txt', src / 'around')
            os.symlink('../sub/inner.txt', src / 'sub' / 'zig')
        found, result, report = self.copy(make)
        self.assertEqual({k: v for k, v in found.items() if v.startswith('link')},
                         {'link': 'link -> a.txt', 'sub/up': 'link -> ../a.txt', 'sub/dot': 'link -> ./inner.txt',
                          'around': 'link -> sub/../a.txt', 'sub/zig': 'link -> ../sub/inner.txt'})
        self.assertEqual(report['links_copied'], 5)
        self.assertEqual(result['skipped'], [])

    def test_a_link_that_leaves_the_project_is_skipped_and_counted(self):
        def make(src, top):
            write(src / 'a.txt'); (src / 'sub').mkdir()
            os.symlink('../outside.txt', src / 'out')                      # Through ..
            os.symlink('../../outside.txt', src / 'sub' / 'out2')
            os.symlink('sub/../../outside.txt', src / 'out3')
            os.symlink('../src/a.txt', src / 'sub' / 'reenter')            # Leaves and comes back: still refused
            os.symlink('../a.txt', src / 'sibling')                        # One step above the project, the name exists inside
            os.symlink('../../a.txt', src / 'sub' / 'twice')
            os.symlink(str(top / 'outside.txt'), src / 'abs_out')          # Absolute, outside
            os.symlink(str(src / 'a.txt'), src / 'abs_in')                 # Absolute, into the project
            os.symlink('/', src / 'root')
        found, result, report = self.copy(make)
        self.assertEqual([v for v in found.values() if v.startswith('link')], [])
        self.assertEqual(report['links_copied'], 0)
        self.assertEqual(report['classes']['symbolic link'], 9)
        self.assertEqual(sorted(x for x in result['skipped']), sorted(
            ['abs_in [symlink]', 'abs_out [symlink]', 'out [symlink]', 'out3 [symlink]', 'root [symlink]', 'sibling [symlink]',
             'sub/out2 [symlink]', 'sub/reenter [symlink]', 'sub/twice [symlink]']))

    def test_links_through_another_link_or_a_link_to_a_directory_are_skipped(self):
        def make(src, top):
            write(src / 'a.txt'); write(src / 'real' / 'inner.txt')
            os.symlink('a.txt', src / 'first')
            os.symlink('first', src / 'second')                            # A link to a link
            os.symlink('real', src / 'dirlink')                            # A link to a directory
            os.symlink('real/', src / 'dirslash')
            os.symlink('dirlink/inner.txt', src / 'thru')                  # Through a directory link
            os.symlink('dirlink/../a.txt', src / 'thru_up')
            os.symlink('real/..', src / 'parent')
            os.symlink('.', src / 'here')
            os.symlink('../real/', src / 'real' / 'back')
            os.symlink('../real', src / 'real' / 'self')                   # A directory loop
            os.symlink('../dirlink/inner.txt', src / 'real' / 'via')
        found, result, report = self.copy(make)
        self.assertEqual({k for k, v in found.items() if v.startswith('link')}, {'first'})
        self.assertEqual(report['links_copied'], 1)

    def test_dangling_loops_and_odd_targets_are_skipped(self):
        def make(src, top):
            write(src / 'a.txt')
            os.symlink('missing', src / 'dangling'); os.symlink('loop_b', src / 'loop_a'); os.symlink('loop_a', src / 'loop_b')
            os.symlink('self', src / 'self');
            os.symlink('a.txt/', src / 'slash_file'); os.symlink('./', src / 'dot'); os.symlink('..', src / 'dotdot')
            os.symlink('A.TXT', src / 'wrong_case'); os.symlink('a.txt//', src / 'double')
            os.symlink('a.txt', src / 'fine')
        found, result, report = self.copy(make)
        self.assertEqual({k for k, v in found.items() if v.startswith('link')}, {'fine'})

    def test_a_link_to_an_excluded_secret_or_version_control_target_brings_nothing(self):
        def make(src, top):
            write(src / 'ok.txt')
            for name in ('.env', 'ID_RSA', 'id_ed25519', 'server.pem', 'deploy.key', '.ENV', '.git/HEAD', 'node_modules/m/x',
                         '.ssh/config', 'build/out.txt'):
                write(src / name, SENTINEL)
            for index, target in enumerate(('.env', 'ID_RSA', 'id_ed25519', 'server.pem', 'deploy.key', '.ENV', '.git/HEAD',
                                            'node_modules/m/x', '.ssh/config', 'build/out.txt', '.git/../.env')):
                os.symlink(target, src / f'to_{index}')
        found, result, report = self.copy(make, additional=['build'])
        self.assertEqual(sorted(found), ['ok.txt'])
        self.assertEqual(report['classes']['symbolic link'], 11)

    def test_a_link_to_a_protected_file_stays_skipped_even_with_include(self):
        def make(src, top):
            write(src / 'server.pem', SENTINEL); write(src / '.env.example', 'ok'); write(src / 'id_rsa', SENTINEL)
            os.symlink('server.pem', src / 'cert'); os.symlink('id_rsa', src / 'identity')
            os.symlink('.env.example', src / 'template')
        found, result, report = self.copy(make, include=['*.pem', 'id_*', '.env.example'])
        self.assertEqual(sorted(found), ['.env.example', 'template'])

    def test_a_file_that_a_link_names_comes_with_it_when_it_is_included(self):
        def make(src, top):
            write(src / '.env.example', 'ok'); os.symlink('.env.example', src / 'template')
        found, _, _ = self.copy(make)
        self.assertEqual(found, {})
        found, _, _ = self.copy(make, include=['.env.example'])
        self.assertEqual(sorted(found), ['.env.example', 'template'])

    def test_a_link_in_a_directory_that_was_skipped_is_not_copied(self):
        def make(src, top):
            write(src / 'a.txt'); write(src / '.git' / 'x'); os.symlink('../a.txt', src / '.git' / 'up')
            write(src / 'node_modules' / 'm'); os.symlink('../a.txt', src / 'node_modules' / 'up')
        found, _, report = self.copy(make)
        self.assertEqual(sorted(found), ['a.txt'])

    def test_a_loop_through_two_directories_cannot_be_made(self):
        def make(src, top):
            write(src / 'a' / 'f.txt'); write(src / 'b' / 'g.txt')
            os.symlink('../b', src / 'a' / 'to_b'); os.symlink('../a', src / 'b' / 'to_a')
        found, _, report = self.copy(make)
        self.assertEqual(sorted(found), ['a', 'a/f.txt', 'b', 'b/g.txt'])

    def test_links_false_copies_none_and_counts_them(self):
        def make(src, top):
            write(src / 'a.txt'); os.symlink('a.txt', src / 'link')
        found, result, report = self.copy(make, links=False)
        self.assertEqual(found, {'a.txt': 'file'})
        self.assertEqual(result['skipped'], ['link [symlink]'])

    def test_a_copied_link_is_read_by_a_container_as_the_same_relative_path(self):
        # The workspace is mounted at /workspace: only relative text resolves the same way there.
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a.txt', 'one'); os.symlink('a.txt', top / 'src' / 'l')
            lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(os.readlink(top / 'dst' / 'l'), 'a.txt')
            self.assertEqual((top / 'dst' / 'l').read_text(), 'one')
            self.assertNotEqual((top / 'dst' / 'a.txt').stat().st_ino, (top / 'src' / 'a.txt').stat().st_ino)


class ChangedWhileCopyingTests(unittest.TestCase):
    def test_a_file_swapped_for_a_link_to_a_secret_is_taken_back(self):
        real = shutil.copy2
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'outside.txt', SENTINEL); write(top / 'src' / 'a.txt', 'fine'); write(top / 'src' / 'b.txt', 'fine')

            def swap(source, target, *a, **k):
                if Path(source).name == 'a.txt':
                    os.unlink(source); os.symlink(top / 'outside.txt', source)
                return real(source, target, *a, **k)
            with mock.patch.object(lab.shutil, 'copy2', side_effect=swap):
                result = lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(sorted(listing(top / 'dst')), ['b.txt'])
            self.assertNotIn(SENTINEL.encode(), contents(top / 'dst'))
            self.assertEqual(result['skipped'], ['a.txt [changed during copy]'])

    def test_a_file_rewritten_while_it_is_copied_is_taken_back(self):
        real = shutil.copy2
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a.txt', 'first')

            def rewrite(source, target, *a, **k):
                out = real(source, target, *a, **k)
                Path(source).write_text('second, longer')
                return out
            with mock.patch.object(lab.shutil, 'copy2', side_effect=rewrite):
                result = lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(listing(top / 'dst'), {})
            self.assertEqual(result['skipped'], ['a.txt [changed during copy]'])

    def test_a_link_pointed_outside_after_the_walk_is_refused(self):
        real = shutil.copy2
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'outside.txt', SENTINEL); write(top / 'src' / 'a.txt'); write(top / 'src' / 'z.txt')
            os.symlink('a.txt', top / 'src' / 'link')

            def repoint(source, target, *a, **k):
                if Path(source).name == 'z.txt':
                    os.unlink(top / 'src' / 'link'); os.symlink('../outside.txt', top / 'src' / 'link')
                return real(source, target, *a, **k)
            with mock.patch.object(lab.shutil, 'copy2', side_effect=repoint):
                result = lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(sorted(listing(top / 'dst')), ['a.txt', 'z.txt'])
            self.assertEqual(result['skipped'], ['link [symlink]'])

    def test_a_link_replaced_by_a_file_or_removed_after_the_walk_is_skipped(self):
        real = shutil.copy2
        for change in ('file', 'removed'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as td:
                top = Path(td)
                write(top / 'src' / 'a.txt'); write(top / 'src' / 'z.txt'); os.symlink('a.txt', top / 'src' / 'link')

                def swap(source, target, *a, **k):
                    if Path(source).name == 'z.txt':
                        os.unlink(top / 'src' / 'link')
                        if change == 'file':
                            write(top / 'src' / 'link', 'now a file')
                    return real(source, target, *a, **k)
                with mock.patch.object(lab.shutil, 'copy2', side_effect=swap):
                    result = lab.snapshot(top / 'src', top / 'dst', [], 5)
                self.assertEqual(sorted(listing(top / 'dst')), ['a.txt', 'z.txt'])
                self.assertEqual(len(result['skipped']), 1)

    def test_a_directory_swapped_for_a_link_to_another_directory_is_not_followed(self):
        real = Path.iterdir
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'outside' / 'secret.txt', SENTINEL); write(top / 'src' / 'sub' / 'a.txt'); write(top / 'src' / 'ok.txt')

            def iterate(path):
                if path == top / 'src' / 'sub':
                    shutil.rmtree(path); os.symlink(top / 'outside', path)
                return real(path)
            with mock.patch.object(Path, 'iterdir', iterate):
                result = lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(sorted(listing(top / 'dst')), ['ok.txt'])
            self.assertNotIn(SENTINEL.encode(), contents(top / 'dst'))
            self.assertEqual(result['skipped'], ['sub [changed during copy]'])

    def test_an_entry_that_vanishes_is_skipped_instead_of_stopping_the_run(self):
        real = os.lstat
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a.txt'); write(top / 'src' / 'gone.txt')

            def vanish(path, *a, **k):
                if Path(path).name == 'gone.txt':
                    raise FileNotFoundError(2, 'gone', str(path))
                return real(path, *a, **k)
            with mock.patch.object(lab.os, 'lstat', side_effect=vanish):
                result = lab.snapshot(top / 'src', top / 'dst', [], 5)
            self.assertEqual(result['skipped'], ['gone.txt [changed during copy]'])


class LimitTests(unittest.TestCase):
    def test_an_included_file_counts_against_the_size_limit(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            (top / 'src').mkdir(); (top / 'src' / '.env.example').write_bytes(b'x' * (1024 * 1024 + 1)); write(top / 'src' / 'a.txt')
            lab.snapshot(top / 'src', top / 'one', [], 1)  # Skipped, so it does not count.
            with self.assertRaises(lab.LabError) as caught:
                lab.snapshot(top / 'src', top / 'two', [], 1, include=['.env.example'])
            self.assertEqual(caught.exception.reason, 'project-too-large')

    def test_links_count_against_the_size_limit(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a' / 'f.txt')
            target = 'a/../' * 190 + 'a/f.txt'  # Under the 1024 bytes a link may hold on every platform.
            self.assertLess(len(target), 1024)
            for index in range(1200):
                os.symlink(target, top / 'src' / f'link{index:04d}')
            with self.assertRaises(lab.LabError) as caught:
                lab.snapshot(top / 'src', top / 'dst', [], 1)
            self.assertEqual(caught.exception.reason, 'project-too-large')
            report = {}
            lab.snapshot(top / 'src', top / 'big', [], 8, report=report)
            self.assertEqual(report['links_copied'], 1200)

    def test_the_default_size_limit_and_the_option_are_unchanged(self):
        args = lab.parser().parse_args(['run'])
        self.assertEqual(args.max_project_mb, 2048)
        self.assertEqual(args.include, [])


class ConsumerTests(unittest.TestCase):
    """What the code that reads a workspace does with the links that a snapshot now holds."""

    def test_the_inventory_records_a_copied_link_and_its_replacement(self):
        def replace(ws):
            (ws / 'entry').unlink(); (ws / 'entry').write_text('now a file')
        seen = run_project(standard_project, mutate=replace)
        self.assertEqual(seen['before']['entry'], 'symlink:main.py')
        self.assertEqual(seen['before']['config/up'], 'symlink:../main.py')
        self.assertEqual(seen['changes']['entry'], {'before': 'symlink:main.py', 'after': seen['changes']['entry']['after']})
        self.assertIn('type_changed=1 links=1', seen['stderr'])
        self.assertNotIn('config/up', seen['changes'])  # The link nobody touched is not a change.
        self.assertEqual(seen['code'], 0)

    def test_a_check_directory_that_became_a_link_is_a_failed_check_not_a_crash(self):
        plan = {'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
                'checks': [{'name': 'oracle', 'argv': ['true'], 'cwd': 'sub'}]}

        def replace(ws):
            shutil.rmtree(ws / 'sub'); os.symlink('../main.py', ws / 'sub')
        seen = run_project(lambda p: (write(p / 'main.py'), write(p / 'sub' / 'x.txt')), mutate=replace, plan=plan)
        self.assertEqual([c['scorer']['reason'] for c in seen['summary']['checks']], ['check-target-missing'])

    def test_the_score_copy_keeps_links_as_they_are_and_keeps_included_files(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'ws' / 'a.txt'); write(top / 'ws' / '.env.example'); write(top / 'ws' / 'server.pem', SENTINEL)
            os.symlink('a.txt', top / 'ws' / 'rel'); os.symlink('/etc/hosts', top / 'ws' / 'abs')
            lab.snapshot(top / 'ws', top / 'plain', [], 5, score_copy=True)
            self.assertNotIn('.env.example', listing(top / 'plain'))
            lab.snapshot(top / 'ws', top / 'kept', [], 5, score_copy=True, include=['.env.example', '*.pem'])
            found = listing(top / 'kept')
            self.assertEqual(found['.env.example'], 'file')
            self.assertEqual((found['rel'], found['abs']), ('link -> a.txt', 'link -> /etc/hosts'))
            self.assertNotIn('server.pem', found)

    def test_checks_run_on_a_copy_that_keeps_the_included_files_and_the_links(self):
        plan = {'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
                'checks': [{'name': 'oracle', 'argv': ['true']}]}
        seen = run_project(standard_project, include=['.env.example', '*.pem'], plan=plan)
        check = next(tree for label, tree in seen['stages'].items() if label.startswith('check'))
        self.assertEqual(check['.env.example'], 'file')
        self.assertEqual(check['entry'], 'link -> main.py')
        self.assertNotIn('certs/server.pem', check)

    def test_the_application_run_copies_no_link_whatever_the_options(self):
        import application_dispatch

        class Stop(Exception):
            pass
        taken = {}

        def snapshot(*args, **kw):
            taken.update(kw); taken['args'] = args
            raise Stop

        fake = types.SimpleNamespace(checked_path=lambda path: path, snapshot=snapshot)
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            args = types.SimpleNamespace(_compiled_application={'plan': {}, 'manifest': {}, 'root': str(top)},
                                         _application_authority=None, project=str(top), exclude=[], include=['.env.example'],
                                         max_project_mb=5)
            with self.assertRaises(Stop):
                application_dispatch.execute(args, types.SimpleNamespace(record={}, root=top / 'run'), fake)
        self.assertIs(taken['links'], False)
        self.assertEqual(taken['include'], ['.env.example'])

    def test_a_frozen_application_source_cannot_hold_a_link(self):
        import application_experiments
        with tempfile.TemporaryDirectory() as td:
            top = Path(td).resolve()
            write(top / 'a.txt'); os.symlink('a.txt', top / 'l')
            with self.assertRaises(OSError):
                application_experiments._read_tree(top)

    def test_in_place_mode_still_refuses_a_project_with_links(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'p' / 'a.txt'); os.symlink('a.txt', top / 'p' / 'link')
            with self.assertRaises(lab.LabError) as caught:
                lab.check_in_place_tree(top / 'p')
            self.assertEqual(caught.exception.reason, 'in-place-linked-entry')

    def test_removing_a_workspace_with_links_leaves_the_project_alone(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a.txt', 'keep'); write(top / 'src' / 'sub' / 'b.txt', 'keep')
            os.symlink('a.txt', top / 'src' / 'l'); os.symlink('../a.txt', top / 'src' / 'sub' / 'u')
            lab.snapshot(top / 'src', top / 'dst', [], 5)
            shutil.rmtree(top / 'dst')
            self.assertEqual(listing(top / 'src')['a.txt'], 'file')
            self.assertEqual((top / 'src' / 'a.txt').read_text(), 'keep')

    def test_the_secret_value_scan_refuses_a_link_so_those_runs_copy_none(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td)
            write(top / 'src' / 'a.txt'); os.symlink('a.txt', top / 'src' / 'l')
            redactor = application_credentials.Redactor(['synthetic-secret-value-0123'])
            lab.snapshot(top / 'src', top / 'with', [], 5)
            self.assertFalse(application_credentials.workspace_inspected_clean(top / 'with', redactor))
            lab.snapshot(top / 'src', top / 'without', [], 5, links=False)
            self.assertTrue(application_credentials.workspace_inspected_clean(top / 'without', redactor))

    def test_runs_with_assigned_application_credentials_copy_no_link(self):
        calls = []
        real = lab.snapshot

        def spy(*args, **kw):
            calls.append(kw.get('links', True))
            return real(*args, **kw)
        value = 'synthetic-credential-value-0123456789'
        with mock.patch.object(lab, 'snapshot', side_effect=spy), \
             mock.patch.object(lab.application_credentials, 'resolve', return_value={'dev': {'PI_APP_TOKEN': value}}):
            seen = run_project(standard_project)
        self.assertEqual(calls[0], False)
        self.assertNotIn('entry', seen['workspace'])
        self.assertIn('2 symbolic links', seen['stderr'])
        calls.clear()
        with mock.patch.object(lab, 'snapshot', side_effect=spy):
            run_project(standard_project)
        self.assertEqual(calls[0], True)


if __name__ == '__main__':
    unittest.main()
