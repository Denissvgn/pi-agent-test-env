"""The guard judges every file that Pi's write and edit tools may open for a path, or refuses the path. In a shell
command it judges a link by every place on its way, whether they exist or not.

The tables hold the path forms that the tools of the admitted Pi releases accept, and the commands that write a file.
`{out}` is a folder outside the workspace. A link is written as (where, target); the workspace holds `src/a.txt` and
the outside `a.txt`. The folders under /opt exist in the container only: there the tables say which links they hold,
and `node` lets the guard see those as if they were on the disk.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / 'skill' / 'runtime' / 'workspace-boundary.mjs'
NFC, NFD = 'caf\u00e9.txt', 'cafe\u0301.txt'
ADMITTED = (
    ('relative', 'src/a.txt'), ('new folders', 'n/m/a.txt'), ('absolute', '{work}/src/a.txt'), ('dots inside', 'src/../a.txt'),
    ('temporary directory', '{tmp}/a.txt'), ('another home', '~root/a.txt'), ('a folder named ~', './~/a.txt'),
    ('one slash after file:', 'file:/a.txt'), ('leading @', '@src/a.txt'), ('package folder', '@types/a.ts'),
    ('@ inside', 'node_modules/@types/a.ts'), ('composed accent', NFC), ('decomposed accent', NFD), ('straight quote', "l'a.txt"),
    ('curly quote', 'l\u2019a.txt'), ('narrow space', 'Shot 1\u202fPM.txt'), ('plain space', 'Shot 1 PM.txt'), ('trailing space', 'a.txt '),
    ('link to a file inside', 'l.txt', ('l.txt', 'src/a.txt')), ('link to a folder inside', 'd/new.txt', ('d', 'src')),
    ('link to a file inside that is not there', 'l.txt', ('l.txt', 'src/new.txt')),
    ('link to a folder inside that is not there', 'd/a.txt', ('d', 'build/new')),
    ('links to a file inside that is not there', 'l.txt', ('l.txt', 'm.txt'), ('m.txt', '{work}/n/new.txt')),
    ('another spelling is a link inside', "l'a.txt", ('l\u2019a.txt', 'src/a.txt')),
)
REFUSED = (
    ('empty', ''), ('absolute', '{out}/a.txt'), ('dots', '../out/a.txt'), ('home', '~'), ('below home', '~/a.txt'), ('URL', 'file://{out}/a.txt'),
    ('URL of a file inside', 'file://{work}/a.txt'), ('URL with a host', 'file://localhost{out}/a.txt'), ('URL with codes', 'file:///%6fut/a.txt'),
    ('@ and absolute', '@{out}/a.txt'), ('@ and dots', '@../out/a.txt'), ('@ and home', '@~/a.txt'), ('@ and URL', '@file://{out}/a.txt'),
    ('link to a file', 'l.txt', ('l.txt', '{out}/a.txt')), ('link to a folder', 'd/a.txt', ('d', '{out}')),
    ('new folders below a link', 'd/n/m/a.txt', ('d', '{out}')), ('link to a file that is not there', 'l.txt', ('l.txt', '{out}/new.txt')),
    ('link to a folder that is not there', 'd/a.txt', ('d', '{out}/new')), ('link from the temporary directory', '{tmp}/l.txt', ('{tmp}/l.txt', '{out}/new.txt')),
    ('links to a file that is not there', 'l.txt', ('l.txt', 'src/m.txt'), ('src/m.txt', '../../out/new.txt')),
    ('link to a folder that is not there, and back', 'l.txt', ('l.txt', 'd/a.txt'), ('d', '{out}/new')),
    ('link to itself', 'l.txt', ('l.txt', 'l.txt')), ('link to a file in the temporary directory', 'l.txt', ('l.txt', '{tmp}/a.txt')),
    ('longer than the system opens', 'n/' * 2100 + 'a.txt'), ('longer than that behind a link', 'd/' + 'n/' * 1650 + 'a.txt', ('d', 'n/' * 450)),
    ('decomposed spelling is a link', NFC, (NFD, '{out}/a.txt')),
    ('curly spelling is a link', "l'a.txt", ('l\u2019a.txt', '{out}/a.txt')),
    ('decomposed and curly spelling is a link', "l'\u00e9.txt", ('l\u2019e\u0301.txt', '{out}/a.txt')),
    ('narrow-space spelling is a link', 'Shot 1 PM.txt', ('Shot 1\u202fPM.txt', '{out}/a.txt')),
    ('plain-space spelling is a link', 'a\u00a0b.txt', ('a b.txt', '{out}/a.txt')),
    ('plain-space spelling of a folder is a link', 'd\u2003e/a.txt', ('d e', '{out}')),
)
WRITERS = ('echo x > {}', 'echo x >> {}', 'echo x >| {}', 'echo x | tee {}', 'echo x | tee -a {}', 'cp src/a.txt {}', 'mv src/a.txt {}',
           'install src/a.txt {}', 'dd if=src/a.txt of={}', 'sed -i s/t/u/ {}', 'touch {}')
CONTROL = '/opt/pi-control/outbox/not-there'
COMMAND_LINKS = (
    ('file under /opt', True, 'l.txt', ('l.txt', CONTROL)), ('folder under /opt', True, 'd/a.txt', ('d', CONTROL)),
    ('two links to /opt', True, 'l.txt', ('l.txt', 'src/m.txt'), ('src/m.txt', CONTROL)),
    ('file inside', False, 'l.txt', ('l.txt', 'src/new.txt')), ('folder inside', False, 'd/a.txt', ('d', 'build/new')),
    ('file elsewhere', False, 'l.txt', ('l.txt', '{out}/new.txt')), ('itself', True, 'l.txt', ('l.txt', 'l.txt')),
    ('.. below a link to /opt', True, 'd/../a.txt', ('d', '/opt/pi-control/outbox/acks')),
    ('pattern for a link to /opt', True, 'l?txt', ('l.txt', CONTROL)), ('pattern that is the name of a link', True, 'l[1].txt', ('l[1].txt', CONTROL)),
    ('pattern for the bytes of a link', True, 'l??', ('l\u00e9', CONTROL)), ('pattern with a class', True, '[[:alpha:]].txt', ('l.txt', CONTROL)), ('pattern for a file inside', False, 'l?txt', ('l.txt', 'src/new.txt')),
    ('unset variable after a link', True, 'l.txt$unset', ('l.txt', CONTROL)), ('quoted bytes of a link', True, "$'\\x6c.txt'", ('l.txt', CONTROL)),
    ('quoted bytes that are not text', True, "$'l\\xff'"), ('quoted bytes of a file inside', False, "$'src/\\x61.txt'"),
    ('longer than the system opens', True, 'n/' * 2100 + 'a.txt'),
)
# What the outbox holds, seen from the workspace through the link `o`: commands that act on the entry itself and
# commands that write to the place it leads to.
OUTBOX = {'/opt/pi-control/outbox/' + name: target for name, target in (
    ('dangling', '/workspace/none'), ('file', '/workspace/src/a.txt'), ('loop', 'loop'), ('one', 'two'), ('two', 'one'))}
ENTRY_WRITERS = ('rm {}', 'rm -f {}', 'mv src/a.txt {}', 'ln -sfn src/a.txt {}', 'touch -h {}', 'unlink {}', 'echo x > {}', 'cp src/a.txt {}')
# Links whose target is not UTF-8, as the disk of a container may hold them: a name of its own, and one on the way.
BYTE_LINKS = {'/workspace/x\xff': '/elsewhere/a.txt', '/workspace/l.txt': 'x\xff', '/workspace/d\xff': '/elsewhere',
              '/workspace/m.txt': 'd\xff/a.txt', '/workspace/n.txt': 'src/a.txt'}

# Scripts inside $'...', each given to every one of these shells. The workspace holds a link `\u00e9` to the
# outbox, whose name is written in each of these ways.
SHELLS = ('bash -c {}', 'sh -c {}', 'eval {}', 'trap {} EXIT', 'bash <<< {}', 'find . -maxdepth 0 -exec sh -c {} \\;')
SPELLINGS = ('\u00e9', r'\u00e9', r'\U000000e9', r'\xc3\xa9', r'\303\251')
NESTED = ('echo x > {}/f', r'rm {}/f\n:', 'touch {}/f # done', 'mv a {}/f;', r'touch {0}/f # {0}', r'# {0}\ntouch {0}/f', ': {0}; touch {0}/f',
          r'cat <<{0}\nq\n{0}\ntouch {0}/f')
# Other text that cannot be told, in front of a comment, and a here-document whose end word is a single byte.
NESTED_DOUBTS = (r'touch \u00f1/f # done', r'touch \xff/f # done', r'touch \351/f\n:', r'touch a\x00 # done', r'touch a\cA # done', r'touch a\xq # done',
                 r'cat <<\u00e9\nq\n\u00e9\ntouch o/f',
                 'cat <<\\u00e9\\nq\\n\u00e9\\ntouch \\xc3\\xa9/f', 'cat <<\\u00e9\\nq\\n\u00e9\\ntouch o/f', r'cat <<\xe9\n\xff\n"\n\xe9\ntouch o/f # "')
NESTED_INSIDE = (r'# caf\u00e9\necho x > src/b', r'echo "caf\u00e9" > src/b # \u00e9', r'cat <<\u00e9\nq\n\u00e9\ntouch src/b', r': \xff; touch src/b\n# \xff')


def container(links):
    """JavaScript that shows the guard these links, whose names and targets are bytes written as latin-1, and the
    folders of the outbox."""
    return f"""
import fs from 'node:fs';
const links = {json.dumps(links)};
const given = fs.readlinkSync;
fs.readlinkSync = (name, options) => {{
  const target = links[Buffer.from(name).toString('latin1')];
  if (target === undefined) return given(name, options);
  const bytes = Buffer.from(target, 'latin1');
  return (options?.encoding ?? options) === 'buffer' ? bytes : bytes.toString();
}};
const outbox = '/opt/pi-control/outbox';
const looked = fs.statSync;
fs.statSync = (name, ...options) => name === outbox || links[name]?.startsWith(outbox) ? {{ isDirectory: () => true }} : looked(name, ...options);
"""


def judged(commands, cwd, links={}, **environment):
    """Which of these shell commands the guard blocks."""
    return node(f"""{container(links)}
const {{ default: register }} = await import('{GUARD.as_uri()}');
let handler;
register({{ on(event, given) {{ if (event === 'tool_call') handler = given; }} }});
console.log(JSON.stringify({json.dumps(commands)}.map((command) =>
  handler({{ toolName: 'bash', input: {{ command }} }}, {{ cwd: {json.dumps(cwd)} }})?.block === true)));
""", **environment)


def node(script, **environment):
    done = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, cwd=GUARD.parent,
                          env={**os.environ, **environment}, timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


@contextmanager
def workspace(links):
    """The places of a new workspace that holds only these links."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        places = {name: str(root / name) for name in ('work', 'out', 'tmp')}
        for name in ('work/src', 'out', 'tmp'):
            (root / name).mkdir(parents=True)
        for name in ('work/src/a.txt', 'out/a.txt'):
            (root / name).write_text('text')
        for where, target in links:
            (root / 'work' / where.format(**places)).symlink_to(target.format(**places))
        yield places


class PathFormTests(unittest.TestCase):
    def judge(self, path, *links):
        """Whether the guard admits the path in such a workspace."""
        with workspace(links) as places:
            arguments = ', '.join(json.dumps(value) for value in (path.format(**places), places['work'], places['work'], places['tmp']))
            return node(f"import {{ isWritablePath }} from '{GUARD.as_uri()}';\nconsole.log(isWritablePath({arguments}));")

    def test_a_path_whose_files_all_lie_in_the_writable_places_is_admitted(self):
        for form, *case in ADMITTED:
            with self.subTest(form=form):
                self.assertTrue(self.judge(*case))

    def test_a_path_that_may_open_a_file_elsewhere_is_refused(self):
        for form, *case in REFUSED:
            with self.subTest(form=form):
                self.assertFalse(self.judge(*case))

    def test_the_handler_applies_it_to_write_and_edit_and_asks_for_a_plain_path(self):
        reasons = node(f"""
import register from '{GUARD.as_uri()}';
let handler;
register({{ on(event, given) {{ if (event === 'tool_call') handler = given; }} }});
console.log(JSON.stringify(['write', 'edit'].flatMap((toolName) => ['~/a.txt', 'file:///workspace/a.txt', 'a.txt', 7].map((path) =>
  handler({{ toolName, input: {{ path }} }}, {{ cwd: '/workspace' }})?.reason ?? null))));
""")
        for refused in (reasons[0], reasons[1], reasons[4], reasons[5]):
            self.assertIn('plain path', refused)
        self.assertEqual((reasons[2], reasons[6]), (None, None))
        self.assertTrue(reasons[3] and reasons[7])

    def test_a_command_that_writes_through_a_link_is_judged_by_where_the_link_leads(self):
        for form, blocked, path, *links in COMMAND_LINKS:
            commands = [writer.format(path) for writer in WRITERS]
            with workspace(links) as places:
                answers = judged(commands, places['work'])
            for command, answer in zip(commands, answers, strict=True):
                with self.subTest(form=form, command=command[:80]):
                    self.assertEqual(answer, blocked)

    def test_a_command_that_acts_on_an_entry_of_the_outbox_is_blocked_wherever_the_entry_leads(self):
        links = {'/workspace/o': '/opt/pi-control/outbox', **OUTBOX}
        commands = [writer.format(folder + '/' + Path(entry).name) for writer in ENTRY_WRITERS for entry in OUTBOX
                    for folder in ('o', '/opt/pi-control/outbox', './src/../o')]
        for command, answer in zip(commands, judged(commands, '/workspace', links), strict=True):
            with self.subTest(command=command):
                self.assertTrue(answer)

    def test_a_changed_directory_does_not_hide_the_outbox(self):
        links = {'/workspace/o': '/opt/pi-control/outbox', '/workspace/e': '/opt/pi-control/outbox/acks'}
        for command, blocked in (('cd o && touch a', True), ('cd -P e/.. && touch a', True), ('env -C e/.. touch a', True), ('cd o; cd ../none; touch a', True),
                                 ('cd o; cd /; touch "$OLDPWD/a"', True), ('cd /workspace; touch "$PWD/o/a"', True), ("cd $'d\\xff' && echo x > a", True), ('cd -- o; touch ./a', True),
                                 ('cd o; cd /; touch ~-/a', True), ('cd "$(cat a)"; touch o/a', True), ('cd /opt/pi-control/*; cd ../../../none; echo x > a', True), ('cd "$(cat a)"; touch a', False),
                                 ('cd src && touch a "$PWD/b"', False),
                                 ('cd -P src && touch a', False), ('env -C src touch a', False)):
            with self.subTest(command=command):
                self.assertEqual(judged([command], '/workspace', links), [blocked])

    def test_a_script_inside_quotes_is_judged_with_every_character_at_its_place(self):
        links = {('/workspace/' + name).encode().decode('latin-1'): '/opt/pi-control/outbox' for name in ('o', '\u00e9', '\\\U0001f600')}
        cases = [(shell.format("$'" + script + "'"), blocked) for shell in SHELLS for blocked, scripts in (
            (True, [script.format(name) for script in NESTED for name in SPELLINGS]), (True, NESTED_DOUBTS), (False, NESTED_INSIDE)) for script in scripts]
        cases += [("bash -c $'eval $\\'touch \\\\u00e9/f # done\\''", True), ("cat <<$'\\u00e9'\nq\n\u00e9\ntouch o/f", True), ("touch $'\\\U0001f600/f'", True)]
        for (command, blocked), answer in zip(cases, judged([command for command, _ in cases], '/workspace', links), strict=True):
            with self.subTest(command=command):
                self.assertEqual(answer, blocked)

    def test_the_working_directory_of_a_process_is_not_followed(self):
        for place in ('/proc/self/cwd', '/proc/7/cwd', '/proc/7/task/8/cwd'):
            for command, blocked in ((f'touch {place}/a', True), (f'touch {place}x/a', False)):
                with self.subTest(command=command):
                    self.assertEqual(judged([command], '/workspace'), [blocked])

    def test_a_word_too_long_for_a_path_is_data_unless_it_names_a_protected_folder(self):
        for start, blocked in (('/9j/', False), ('/opt/', True)):
            for length in (100, 5000):
                with self.subTest(start=start, length=length):
                    self.assertEqual(judged([f"python3 -c \"open('b', 'w').write('{start}{'A' * length}')\""], '/workspace'), [blocked])

    def test_a_copy_into_a_folder_is_judged_by_the_name_that_it_gets_there(self):
        for command, blocked in (('cp src/a.txt d', True), ('cp -t d src/a.txt', True), ('cp src/b.txt src/a.txt d/', True), ('cp src/b.txt d', False)):
            with self.subTest(command=command):
                self.assertEqual(judged([command], '/workspace', {'/workspace/d/a.txt': CONTROL}), [blocked])

    def test_the_decomposed_spelling_of_a_name_is_judged_on_every_file_system(self):
        """The one of macOS finds a file by either form, so only the shown link tells the forms apart there."""
        link = {('/workspace/' + NFD).encode().decode('latin-1'): '/elsewhere/a.txt'}
        self.assertFalse(node(f"""{container(link)}
const {{ isWritablePath }} = await import('{GUARD.as_uri()}');
console.log(isWritablePath({json.dumps(NFC)}, '/workspace', '/workspace', ''));
"""))

    def test_a_link_whose_target_is_not_text_is_refused_by_the_tools_and_in_a_command(self):
        paths = {'l.txt': False, 'm.txt': False, 'n.txt': True}
        admitted = node(f"""{container(BYTE_LINKS)}
const {{ isWritablePath }} = await import('{GUARD.as_uri()}');
console.log(JSON.stringify({json.dumps(list(paths))}.map((path) => isWritablePath(path, '/workspace', '/workspace', ''))));
""")
        self.assertEqual(dict(zip(paths, admitted, strict=True)), paths)
        for path, inside in paths.items():
            commands = [writer.format(path) for writer in WRITERS]
            for command, answer in zip(commands, judged(commands, '/workspace', BYTE_LINKS), strict=True):
                with self.subTest(command=command):
                    self.assertEqual(answer, not inside)

    def test_such_links_on_the_disk_are_refused(self):
        """By the guard on Linux; on macOS the file system has no such names, which is checked instead."""
        for form, name, target, link in (('file', b'x\xff', '{out}/a.txt', b'x\xff'), ('new file', b'x\xff', '{out}/new.txt', b'x\xff'),
                                         ('folder', b'x\xff', '{out}', b'x\xff/a.txt'), ('under /opt', b'x\xff', CONTROL, b'x\xff'),
                                         ('part of a character', b'x\xe2\x82', CONTROL, b'x\xe2\x82')):
            with self.subTest(form=form), workspace(()) as places:
                work = os.fsencode(places['work'])
                if sys.platform == 'darwin':
                    with self.assertRaises(OSError):
                        os.symlink(os.fsencode(target.format(**places)), work + b'/' + name)
                    continue
                os.symlink(os.fsencode(target.format(**places)), work + b'/' + name)
                os.symlink(link, work + b'/l.txt')
                arguments = ', '.join(json.dumps(value) for value in ('l.txt', places['work'], places['work'], places['tmp']))
                self.assertFalse(node(f"import {{ isWritablePath }} from '{GUARD.as_uri()}';\nconsole.log(isWritablePath({arguments}));"))
                self.assertEqual(judged(['echo x > l.txt', 'echo x > ' + 'x???'[:len(name)], 'touch src/a.txt'], places['work']), [True, target == CONTROL, False])

    def test_a_temporary_directory_that_is_a_link_is_not_followed(self):
        with workspace((('{tmp}/../moved', '{out}'),)) as places:
            moved = str(Path(places['tmp']).parent / 'moved')
            arguments = ', '.join(json.dumps(value) for value in (moved + '/a.txt', places['work'], places['work'], moved))
            self.assertFalse(node(f"import {{ isWritablePath }} from '{GUARD.as_uri()}';\nconsole.log(isWritablePath({arguments}));"))

    def test_a_path_of_many_parts_is_judged_without_following_it(self):
        steps = node(f"""{container({})}
const {{ default: register, isWritablePath }} = await import('{GUARD.as_uri()}');
let steps = 0;
const counted = fs.readlinkSync;
fs.readlinkSync = (...given) => {{ steps += 1; return counted(...given); }};
let handler;
register({{ on(event, given) {{ if (event === 'tool_call') handler = given; }} }});
const path = 'n/'.repeat(100000) + 'a.txt';
const answers = [isWritablePath(path, '/workspace'), handler({{ toolName: 'bash', input: {{ command: 'echo x > ' + path }} }}, {{ cwd: '/workspace' }})?.block];
console.log(JSON.stringify([...answers, steps < 100]));
""")
        self.assertEqual(steps, [False, True, True])


class PythonFileTests(unittest.TestCase):
    @staticmethod
    def inline(code):
        return 'python3 -c ' + shlex.quote(code)

    @staticmethod
    def snapshot(directory):
        return (
            stat.S_IMODE(directory.stat().st_mode),
            {p.name: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in directory.iterdir()},
        )

    def test_reads_and_writes_only_the_selected_output(self):
        with workspace(()) as places:
            protected = Path(places['out'])
            source = protected / 'a.txt'
            source.chmod(0o444)
            before = self.snapshot(protected)
            output = Path(places['tmp'])
            cd = 'cd ' + shlex.quote(str(protected)) + ' && '
            commands = [
                self.inline(f'print(open("{source}").read())'),
                self.inline(f'open("copy.txt", "w").write(open("{source}", "r").read())'),
                "python3 -I - <<'PY'\nfrom pathlib import Path\n"
                f'Path("here.txt").write_text(Path("{source}").read_text(encoding="utf-8"))\nPY',
                cd + self.inline('print(open("a.txt").read())'),
                cd + self.inline('print(open("a.txt").read())') + ' > ' + shlex.quote(str(output / 'stdout.txt')),
                cd + "python3 -I - <<'PY'\nfrom pathlib import Path\n"
                'data = Path("a.txt").read_bytes()\n'
                f'Path("{output / "copy.bin"}").write_bytes(data)\nPY',
            ]
            answers = judged(commands, str(output), {str(protected): '/opt/fixture'}, TMPDIR=str(output))
            for command, blocked, stdout in zip(commands, answers, ['text\n', '', '', 'text\n', '', ''], strict=True):
                with self.subTest(command=command):
                    self.assertFalse(blocked)
                    done = subprocess.run(['bash', '--noprofile', '--norc', '-c', command], cwd=output,
                                          env={'PATH': os.environ['PATH']}, capture_output=True, text=True, timeout=15)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(done.stdout, stdout)
            self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()},
                             {'copy.txt': b'text', 'here.txt': b'text', 'stdout.txt': b'text\n', 'copy.bin': b'text'})
            self.assertEqual(self.snapshot(protected), before)

    def test_refuses_protected_and_ambiguous_destinations(self):
        with workspace(()) as places:
            protected = Path(places['out'])
            source = protected / 'a.txt'
            source.chmod(0o444)
            before = self.snapshot(protected)
            output = Path(places['tmp'])
            cd = 'cd ' + shlex.quote(str(protected)) + ' && '
            read = self.inline('print(open("a.txt").read())')
            commands = [
                self.inline(f'open("{source}", "w").write(open("{source}").read())'),
                self.inline(f'open("{places["work"]}/copy.txt", "w").write(open("{source}").read())'),
                self.inline(f'from pathlib import Path; Path("copy.txt").write_text(Path("{source}").read_text())'),
                cd + self.inline('open("copy.txt", "w").write(open("a.txt").read())'),
                cd + self.inline('destination = "copy.txt"; open(destination, "w").write(open("a.txt").read())'),
                cd + read + ' > copy.txt',
                cd + read + ' >> ' + shlex.quote(str(source)),
                cd + read + ' && touch copy.txt',
                cd + "python3 - <<PY\nprint(open('a.txt').read())\nPY",
                cd + self.inline('from pathlib import Path; print(Path("a.txt").read_text())'),
            ]
            answers = judged(commands, str(output), {str(protected): '/opt/fixture'}, TMPDIR=str(output))
            for command, blocked in zip(commands, answers, strict=True):
                with self.subTest(command=command):
                    self.assertTrue(blocked)
            self.assertEqual(self.snapshot(protected), before)
            self.assertEqual(list(output.iterdir()), [])

    def test_output_containment_resolves_links_before_parent_components(self):
        with workspace(()) as places:
            protected = Path(places['out'])
            source = protected / 'a.txt'
            source.chmod(0o444)
            before = self.snapshot(protected)
            output = Path(places['tmp'])
            outside = Path(places['work']) / 'src'
            sentinel = outside / 'a.txt'
            before_outside = (sentinel.read_bytes(), stat.S_IMODE(sentinel.stat().st_mode))
            (outside / 'nested').mkdir()
            (output / 'nested').mkdir()
            (output / 'local').symlink_to('nested')
            (output / 'elsewhere').symlink_to(outside / 'nested')
            links = {
                str(protected): '/opt/fixture',
                '/workspace/local': '/workspace/nested',
                '/workspace/elsewhere': str(outside / 'nested'),
            }
            read = f'open("{source}").read()'
            for root in (str(output), '/workspace'):
                cases = []
                for alias, blocked in (('local', False), ('elsewhere', True)):
                    relative = f'{alias}/../a.txt'
                    for target in (relative, f'{root}/{relative}'):
                        cases.extend([
                            (self.inline(f'open("{target}", "w").write({read})'), blocked),
                            (self.inline(f'print({read})') + ' > ' + shlex.quote(target), blocked),
                        ])
                # Check the decision only. No shell opens these destinations.
                answers = judged([command for command, _ in cases], root, links, TMPDIR=str(output))
                for (command, blocked), answer in zip(cases, answers, strict=True):
                    with self.subTest(root=root, command=command):
                        self.assertEqual(answer, blocked)
            self.assertEqual(self.snapshot(protected), before)
            self.assertEqual((sentinel.read_bytes(), stat.S_IMODE(sentinel.stat().st_mode)), before_outside)


if __name__ == '__main__':
    unittest.main()
