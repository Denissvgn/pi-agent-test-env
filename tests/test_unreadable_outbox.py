"""Whatever lies in the outbox of a stage: the commands that show a run work, and say what they could not read."""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import pi_lab as lab  # noqa: E402
import stage_control as controls  # noqa: E402
import untrusted  # noqa: E402
from test_controls import args, prepare  # noqa: E402
from test_interrupt_and_preflight_causes import Runner  # noqa: E402

# French, Japanese, Persian and an emoji of three: their spaces and joiners are no letters.
LANGUAGES = 'Déjà\xa0vu\u202f! 東京\u3000大阪 می\u200cخواهم \U0001f469\u200d\U0001f469\u200d\U0001f467'
ESCAPES = '\x1b]0;t\x07\x1b[2J\x9b1A\x7f\u202e\r'


def controls_in(text):
    """The characters of printed text that a terminal acts on, besides its line breaks."""
    return sorted({hex(ord(char)) for char in text if char != '\n' and (
        ord(char) < 32 or 127 <= ord(char) < 160 or char in '\u061c\u200e\u200f\u2028\u2029'
        or '\u202a' <= char <= '\u202e' or '\u2066' <= char <= '\u2069' or '\ud800' <= char <= '\udfff')})


def strict(text):
    """The document, when `text` is JSON as the standard has it."""
    def refuse(name):
        raise AssertionError('not JSON: ' + name)
    return json.loads(text, parse_constant=refuse)


def heartbeat(desc, **fields):
    return {'schema': 2, 'stage_id': desc['stage_id'], 'status': 'running', 'turn': 1, 'max_turns': 10, 'tokens': 5,
            'max_total_tokens': 100, 'elapsed_seconds': 1.5, 'timeout_seconds': 30, 'last_tool': 'read',
            'recent_tools': ['read'], 'timestamp': time.time(), 'usage': {'categories': {'input': {'reported': 3}}},
            'container_arch': 'arm64', **fields}


def nested(depth):
    return b'[' * depth + b']' * depth


def with_raw(desc, field, raw):
    """A heartbeat whose `field` holds the bytes `raw`."""
    return json.dumps(heartbeat(desc, **{field: '@@'})).encode().replace(b'"@@"', raw)


UNREADABLE = {
    'nested without an end': lambda desc: b'[' * 65536,
    'nested value of 900 levels': lambda desc: with_raw(desc, 'last_tool', nested(900)),
    'nested value of 20000 levels': lambda desc: with_raw(desc, 'last_tool', nested(20000)),
    'nested value in a field nobody reads': lambda desc: with_raw(desc, 'other', nested(20000)),
    'oversized': lambda desc: json.dumps(heartbeat(desc, last_tool='x' * 2_000_000)).encode(),
    'not UTF-8': lambda desc: with_raw(desc, 'last_tool', b'"\xff\xfe"'),
    'half written': lambda desc: json.dumps(heartbeat(desc)).encode()[:40],
    'empty': lambda desc: b'',
    'a list': lambda desc: b'[]',
    'of another stage': lambda desc: json.dumps(heartbeat(desc, stage_id='other')).encode(),
    'a name twice': lambda desc: json.dumps(heartbeat(desc)).encode()[:-1] + b',"status":"other"}',
    'infinite number': lambda desc: with_raw(desc, 'elapsed_seconds', b'1e999'),
    'NaN': lambda desc: with_raw(desc, 'other', b'NaN'),
    'number of 4000 digits': lambda desc: with_raw(desc, 'turn', b'9' * 4000),
    'number of 5000 digits': lambda desc: with_raw(desc, 'turn', b'9' * 5000),
    'time of 4000 digits': lambda desc: with_raw(desc, 'timestamp', b'9' * 4000),
    **{f'{field} is {value!r}': lambda desc, field=field, value=value: json.dumps(heartbeat(desc, **{field: value})).encode()
       for field, value in (('usage', ['x']), ('usage', 'x'), ('usage', {'categories': ['x']}),
                            ('usage', {'categories': {'input': 'x'}}), ('usage', {'categories': {'input': {'reported': 'x'}}}),
                            ('recent_tools', 5), ('recent_tools', {'a': 1}), ('recent_tools', 'read'), ('recent_tools', [1]),
                            ('turn', {'a': 1}), ('turn', None), ('turn', True), ('status', ['running']), ('last_tool', 3),
                            ('container_arch', {}))},
}


def linked(path, target):
    path.symlink_to(target)


def socket_at(path):
    # The address of a socket is short: a link shortens the way to its folder.
    with tempfile.TemporaryDirectory(dir='/tmp') as short, socket.socket(socket.AF_UNIX) as made:
        (Path(short) / 'd').symlink_to(path.parent)
        made.bind(f'{short}/d/{path.name}')


def sparse(path):
    with path.open('wb') as made:
        made.truncate(50 * 1024 ** 3)


OBJECTS = {
    'FIFO': os.mkfifo, 'folder': Path.mkdir, 'socket': socket_at, 'sparse file': sparse,
    'link to nothing': lambda path: linked(path, '/nonexistent'), 'link to itself': lambda path: linked(path, path.name),
    'link to an endless device': lambda path: linked(path, '/dev/zero'),
    'link to a file of the host': lambda path: linked(path, path.parents[4] / 'elsewhere.json'),
}
if os.getuid():  # root reads a file without permissions
    OBJECTS['file without permissions'] = lambda path: path.touch(0)


class Limited(unittest.TestCase):
    """A reader that blocks fails its test."""

    def limit(self, seconds=60):
        def late(*unused):
            raise AssertionError(f'still reading after {seconds} s')
        previous = signal.signal(signal.SIGALRM, late)
        signal.alarm(seconds)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        self.addCleanup(signal.alarm, 0)

    def command(self, *words):
        """One command of the runner in this process, with the strict UTF-8 output of a terminal."""
        out, err = (io.TextIOWrapper(io.BytesIO(), encoding='utf-8') for _ in range(2))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.cli(list(map(str, words)))
        shown = []
        for stream in (out, err):
            stream.flush()
            shown.append(stream.buffer.getvalue().decode())
        self.assertEqual(controls_in(''.join(shown)), [])
        return code, *shown


class Heartbeat(Limited):
    """The commands that show a run, over every kind of file in place of the heartbeat of its stage."""

    @classmethod
    def setUpClass(cls):
        class Finished(Runner):
            def runTest(self):
                """Only its set-up is used."""
        cls.fixture = Finished()
        cls.addClassCleanup(cls.fixture.doCleanups)
        cls.fixture.setUp()
        cls.results = cls.fixture.root / 'results'
        done = cls.fixture.line(cls.fixture.words('run', cls.results))
        assert done.returncode == 0, done.stdout + done.stderr
        cls.run_root = Path(os.readlink(cls.results / 'latest'))
        cls.desc, state = controls.resolve(cls.run_root, 'agent-1-dev')
        cls.log = Path(state['logs']) / 'stderr.log'
        cls.path = Path(cls.desc['outbox']) / 'heartbeat.json'
        cls.path.parents[3].joinpath('elsewhere.json').write_text(json.dumps(heartbeat(cls.desc)))

    def setUp(self):
        self.limit(240)
        environment = {key: value for key, value in os.environ.items() if not key.startswith(('PI_', 'XDG_', 'DOCKER_'))}
        patched = mock.patch.dict(os.environ, {**environment, **self.fixture.environment, 'HOME': str(self.fixture.home)}, clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    @contextlib.contextmanager
    def placed(self, put):
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        put(self.path)
        try:
            yield
        finally:
            self.path.rmdir() if self.path.is_dir() and not self.path.is_symlink() else self.path.unlink()

    def shown(self):
        where = ('--run', self.run_root, '--stage', 'agent-1-dev')
        code, text, _ = self.command('status', *where)
        self.assertEqual(code, 0)
        code, document, _ = self.command('status', *where, '--format', 'json')
        self.assertEqual(code, 0)
        for words in (('runs', 'show', self.run_root), ('runs', 'show', self.run_root, '--format', 'json'),
                      ('report', '--run', self.run_root)):
            code, out, err = self.command(*words)
            self.assertEqual((code, bool(out)), (0, True), err)
        return text, strict(document)['telemetry']

    def unreadable(self, put):
        with self.placed(put):
            text, telemetry = self.shown()
        self.assertIn('Heartbeat Status: unreadable\n', text)
        self.assertEqual(telemetry['status'], 'unreadable')

    def test_a_heartbeat_that_is_no_heartbeat_is_shown_as_unreadable(self):
        for name, content in UNREADABLE.items():
            with self.subTest(heartbeat=name):
                self.unreadable(lambda path: path.write_bytes(content(self.desc)))

    def test_what_is_no_regular_file_is_shown_as_unreadable(self):
        for name, put in OBJECTS.items():
            with self.subTest(object=name):
                self.unreadable(put)

    def test_a_sound_heartbeat_is_shown_with_its_values(self):
        with self.placed(lambda path: path.write_text(json.dumps(heartbeat(self.desc)))):
            text, telemetry = self.shown()
        self.assertIn('Heartbeat Status: running\n', text)
        self.assertEqual((telemetry['status'], telemetry['turns'], telemetry['last_tool']), ('running', 1, 'read'))

    def test_control_characters_of_a_heartbeat_are_written_out(self):
        fields = {'last_tool': ESCAPES, 'status': 'a\nVerdict: pass', 'recent_tools': [ESCAPES, 'größe 漢字'], 'container_arch': ESCAPES}
        with self.placed(lambda path: path.write_text(json.dumps(heartbeat(self.desc, **fields)))):
            text, telemetry = self.shown()
        self.assertIn('a\\x0aVerdict: pass', text)
        self.assertIn('größe 漢字', text)
        self.assertEqual((telemetry['last_tool'], telemetry['status']), (ESCAPES, 'a\nVerdict: pass'))

    def test_a_remedy_is_a_line_of_text_and_a_name_is_not(self):
        path = self.run_root / 'summary.json'
        before = path.read_bytes()
        self.addCleanup(path.write_bytes, before)
        remedy = f'{LANGUAGES}\t\x1b[2J'
        path.write_text(json.dumps({**json.loads(before), 'reason': 'docker-error', 'remedy': remedy,
                                    'image': {'reference': 'image\xa0a'}}))
        with self.placed(lambda path: path.write_text(json.dumps(heartbeat(self.desc, last_tool='tool\xa0a')))):
            text, _ = self.shown()
        self.assertIn(f'\nRemedy: {LANGUAGES}    \\x1b[2J\n', text)
        self.assertIn('\nImage: image\\xa0a\n', text)
        self.assertIn('\nLast Tool: tool\\xa0a\n', text)

    def test_every_name_of_a_heartbeat_is_written_strictly(self):
        fields = {'status': 'one\xa0a', 'recent_tools': ['read', 'two\xa0a'], 'container_arch': 'three\xa0a',
                  'usage': {'categories': {'four\xa0a': {'reported': 3}}}}
        with self.placed(lambda path: path.write_text(json.dumps(heartbeat(self.desc, **fields)))):
            text, _ = self.shown()
        for line in ('Heartbeat Status: one\\xa0a', 'Recent Tools: read, two\\xa0a', 'Container Architecture: three\\xa0a',
                     'Reported usage: four\\xa0a=3'):
            with self.subTest(line=line):
                self.assertIn(f'\n{line}\n', text)

    def test_half_of_a_character_is_shown_as_an_escape(self):
        with self.placed(lambda path: path.write_bytes(with_raw(self.desc, 'last_tool', b'"\\ud800"'))):
            text, telemetry = self.shown()
        self.assertIn('\\ud800', text)
        self.assertEqual(telemetry['last_tool'], '\ud800')

    def test_a_stage_without_a_heartbeat_shows_none(self):
        self.path.unlink(missing_ok=True)
        text, telemetry = self.shown()
        self.assertNotIn('Heartbeat Status', text)
        self.assertFalse(telemetry)

    def test_the_tail_of_the_log_of_a_stage_is_written_out(self):
        self.assertTrue(self.log.exists())
        self.addCleanup(self.log.write_bytes, self.log.read_bytes())
        self.log.write_bytes(b'\xff\xfe' + b'x' * 3_000_000 + b'\n' + ESCAPES.encode() + b'last\n' + f'1\t{LANGUAGES}\n'.encode())
        text, _ = self.shown()
        self.assertIn('\\x1b[2J', text)
        self.assertIn('\n1    ' + LANGUAGES + '\n', text)

    def test_only_the_end_of_the_log_of_a_stage_is_read(self):
        self.addCleanup(self.log.write_bytes, self.log.read_bytes())
        self.log.write_bytes(b'start' + b'x' * lab.STDERR_TAIL_BYTES + b'\nlast\n')
        text, _ = self.shown()
        self.assertIn('xxx\nlast\n', text)
        self.assertNotIn('startx', text)


class Acknowledgement(Limited):
    """A file in place of an acknowledgement never ends the loop that reads it while the agent runs."""

    def accepted(self, top):
        run, desc = prepare(top)
        with contextlib.redirect_stdout(io.StringIO()):
            lab.cmd_steer(args(run=str(run), stage=desc['stage_id'], message='one', interrupt=False))
        return run, desc, next(event for event in controls.history(run) if event['status'] == 'accepted')

    def observed(self, put, name='acks'):
        with tempfile.TemporaryDirectory() as td:
            run, desc, accepted = self.accepted(Path(td))
            outbox = Path(desc['outbox'])
            (outbox / 'acks').mkdir()
            put(outbox / 'acks' / (accepted['id'] + '.json') if name == 'acks' else outbox / name, accepted)
            controls.capture_observations(run, desc)
            return [event for event in controls.history(run) if event['status'] == 'observed']

    def test_what_is_no_acknowledgement_adds_nothing(self):
        self.limit()
        def raw(field, value):
            return lambda accepted: json.dumps({**accepted, 'status': 'active', field: '@@'}).encode().replace(b'"@@"', value)
        contents = {'nested without an end': lambda accepted: b'[' * 65536, 'nested value': raw('status', nested(30000)),
                    'half written': lambda accepted: json.dumps(accepted).encode()[:30], 'not UTF-8': raw('status', b'"\xff"'),
                    'oversized': raw('status', b'"' + b'x' * 2_000_000 + b'"'), 'a list as id': raw('id', b'[1]'),
                    'infinite revision': raw('budget_revision', b'1e999')}
        for place in ('acks', 'limits_ack.json'):
            for name, content in contents.items():
                with self.subTest(place=place, content=name):
                    self.assertEqual(self.observed(lambda path, accepted: path.write_bytes(content(accepted)), place), [])
            for name, put in OBJECTS.items():
                with self.subTest(place=place, object=name):
                    self.assertEqual(self.observed(lambda path, accepted: put(path), place), [])

    def test_a_sound_acknowledgement_is_recorded_with_a_known_status_only(self):
        for status, recorded in (('active', 'active'), (ESCAPES, 'unknown'), ({}, 'unknown'), (None, 'unknown')):
            with self.subTest(status=status):
                found = self.observed(lambda path, accepted: path.write_text(json.dumps({**accepted, 'status': status})))
                self.assertEqual([(event['child_status'], event['trusted']) for event in found], [(recorded, False)])


class Reader(unittest.TestCase):
    def test_the_limit_of_nesting_is_the_same_on_every_python(self):
        for depth in (untrusted.DEPTH, untrusted.EVENT_DEPTH):
            untrusted.loads(nested(depth), depth)
            for body in (nested(depth + 1), b'{"a":' * (depth + 1) + b'1' + b'}' * (depth + 1), nested(200_000), b'[' * 1_000_000):
                with self.assertRaises(ValueError):
                    untrusted.loads(body, depth)
        self.assertEqual(untrusted.loads('{"a": "' + '[' * 1000 + '\\"["}'), {'a': '[' * 1000 + '"['})

    def test_brackets_in_strings_with_escapes_are_text(self):
        many = '[' * 1000
        for value in ({'a': '"' + many}, {'a': many + '"' + many, 'b': '"'}, {'a': '\\', 'b': many}, {'a': '\\"' + many},
                      {'a': '\\\\', 'b': many + '\\'}, {'a\\': '\\"\\', 'b"': many}):
            with self.subTest(value=[text[:9] for text in value.values()]):
                self.assertEqual(untrusted.loads(json.dumps(value)), value)
                text = json.dumps(value)[:-1] + ', "c": ' + '[' * 100 + ']' * 100 + '}'
                with self.assertRaises(ValueError):
                    untrusted.loads(text)

    def test_the_limit_of_nesting_takes_no_more_memory_than_the_text(self):
        # In a process of its own: what the parser of the standard library needs is the measure.
        code = '''
import json, sys, tracemalloc
sys.path.insert(0, sys.argv[1])
import untrusted
def peak(read, text):
    tracemalloc.start()
    try: read(text)
    except ValueError: pass
    finally:
        most = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    return most
head, count = '{"a": [' + '[],' * 70 + '"', 250_000
for name, text in (('letters', head + 'QUJD' * count + '"]}'), ('quotes', head + '\\\\"' * count + '"]}'),
                   ('backslashes', head + '\\\\' * 2 * count + '"]}'), ('brackets', head + '[{]}' * count + '"]}'),
                   ('strings', '[' + '["]"],' * count + '1]'), ('no end', head + 'QU\\\\"' * count)):
    print(name, round((peak(untrusted.loads, text) - peak(json.loads, text)) / len(text), 1))
'''
        done = subprocess.run([sys.executable, '-c', code, str(ROOT / 'runtime')], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        extra = dict(line.rsplit(' ', 1) for line in done.stdout.splitlines())
        self.assertEqual(len(extra), 6)
        self.assertEqual({name: more for name, more in extra.items() if float(more) > 2.5}, {})

    def test_a_file_that_grows_is_read_to_the_limit_only(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'file.json'
            path.write_text('{"a": 1}' + ' ' * (untrusted.OBJECT_BYTES - 8))
            self.assertEqual(untrusted.read_object(path), {'a': 1})
            with path.open('a') as more:
                more.write(' ')
            with mock.patch.object(untrusted.os, 'fstat', return_value=mock.Mock(st_mode=0o100600, st_size=1)):
                with self.assertRaises(ValueError):
                    untrusted.read_object(path)

    def test_a_document_is_valid_json_with_its_data_and_without_control_characters(self):
        value = {'text': ESCAPES + 'größe 漢字 \ud800\u2028\u2066\n', 'numbers': [1.5, 10 ** 30]}
        for options in ({}, {'ensure_ascii': False}, {'ensure_ascii': False, 'indent': 2}):
            text = untrusted.json_text(value, **options)
            self.assertEqual(controls_in(text), [])
            self.assertEqual(strict(text), value)
        self.assertIn('größe 漢字', text)
        self.assertEqual(strict(untrusted.json_text({'a': [float('inf'), float('nan'), 2.5]})), {'a': [None, None, 2.5]})

    def test_a_line_of_text_keeps_other_languages(self):
        text = LANGUAGES + ' größe עברית العربية'
        self.assertEqual(untrusted.printable_line(text + '\n\x1b\x9b\u202e\ud800'), text + '\\x0a\\x1b\\x9b\\u202e\\ud800')
        self.assertEqual(untrusted.printable_line(''.join(map(chr, range(32)))).count('\\x'), 31)
        self.assertEqual(untrusted.printable_lines(f'a\tb\n{text}\x07'), f'a    b\n{text}\\x07')
        self.assertIn(text, untrusted.json_text([text], ensure_ascii=False))

    def test_names_that_differ_stay_different(self):
        names = ['a b', 'a\xa0b', 'a\u3000b', 'a\u200cb', 'a\u200db', 'a\tb', 'a\nb', 'ab']
        shown = [untrusted.printable(name) for name in names]
        self.assertEqual(shown, ['a b', 'a\\xa0b', 'a\\u3000b', 'a\\u200cb', 'a\\u200db', 'a\\x09b', 'a\\x0ab', 'ab'])

    def test_a_model_that_is_no_longer_listed_is_named_in_full(self):
        endpoint = {'base_url': 'http://127.0.0.1:9/v1', 'model': 'model\xa0a\x1b[2J', 'api_key_env': 'PI_API_KEY'}
        with mock.patch.object(lab.lab_env, 'http_json', return_value={'data': [{'id': 'model a'}]}), \
                mock.patch.dict(os.environ, {'PI_API_KEY': 'fixture-key-' + 'x' * 24}), \
                self.assertRaises(lab.lab_env.EnvError) as caught:
            lab.lab_env.health_check(endpoint)
        self.assertIn('Model model\\xa0a\\x1b[2J is no longer listed', str(caught.exception))

    def test_notes_and_failures_are_lines_of_text(self):
        def printed(call, *values):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                call(*values)
            self.assertEqual(controls_in(err.getvalue()), [])
            return err.getvalue()
        self.assertEqual(printed(lab.note, f'{LANGUAGES}\n\x1b[2J'), f'{LANGUAGES}\n\\x1b[2J\n')
        text = printed(lab.emit_failure, lab.LabError(f'{LANGUAGES}\nand\x1b[2J', 'invalid-arguments', f'Say {LANGUAGES}\nand\x9b'))
        self.assertIn(f'{LANGUAGES} and\\x1b[2J\n', text)
        self.assertIn(f'Remedy: Say {LANGUAGES} and\\x9b\n', text)


if __name__ == '__main__':
    unittest.main()
