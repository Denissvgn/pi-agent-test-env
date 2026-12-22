"""The guard judges every file that Pi's write and edit tools may open for a path, or refuses the path. In a shell
command it judges a link by the place it leads to, whether that place exists or not.

The tables hold the path forms that the tools of the admitted Pi releases accept, and the commands that write a file.
`{out}` is a folder outside the workspace. A link is written as (where, target); the workspace holds `src/a.txt` and
the outside `a.txt`.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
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
    ('link to itself', 'l.txt', ('l.txt', 'l.txt')), ('decomposed spelling is a link', NFC, (NFD, '{out}/a.txt')),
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
    ('file elsewhere', False, 'l.txt', ('l.txt', '{out}/new.txt')), ('itself', False, 'l.txt', ('l.txt', 'l.txt')),
)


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
                judged = node(f"""
import register from '{GUARD.as_uri()}';
let handler;
register({{ on(event, given) {{ if (event === 'tool_call') handler = given; }} }});
console.log(JSON.stringify({json.dumps(commands)}.map((command) =>
  handler({{ toolName: 'bash', input: {{ command }} }}, {{ cwd: {json.dumps(places['work'])} }})?.block === true)));
""")
            for command, answer in zip(commands, judged, strict=True):
                with self.subTest(form=form, command=command):
                    self.assertEqual(answer, blocked)


if __name__ == '__main__':
    unittest.main()
