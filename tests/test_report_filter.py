"""The filter of `report` (skill/scripts/report_filter.py): best effort, so the tests say what it does and does not do.

Four parts: a table of rows (input, the line that must come out, the values that must be gone) with ordinary prose that
must stay; a generator that puts every credential form behind, in front of and inside every kind of neighbour and counts
what stays; the rules that need their own test (key blocks, user information before hosts, subdomains, the marks, the
list of invisible characters, linear time by the ratio of two sizes); and the forms that the report's notes say are not
recognised. Pure functions: no Docker, model, network, home or environment."""
from pathlib import Path
import sys
import time
import unicodedata
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skill' / 'scripts'))
import report_filter as rf

R, A, P = '<credential removed>', '<address removed>', '<path removed>'


def make_filter():
    return rf.Filter(['modelserver.lan'], ['8.8.4.4'], [('/run/dir', '.'), ('/srv/user-home', '~')])


# (input line, the line that comes out, values that must be gone). Written from the rules, not copied from the output.
ROWS = (
    ('password: hunter2', f'password: {R}', ['hunter2']), ('PASSWORD=12345678', f'PASSWORD={R}', ['12345678']),
    ('API key: abc', f'API key: {R}', ['abc']), ('DB_PASS=abc', f'DB_PASS={R}', ['abc']),
    ('token: abcdefgh1', f'token: {R}', ['abcdefgh1']), ('token: somevalue', 'token: somevalue', []),
    ('max_tokens: 4096', 'max_tokens: 4096', []), ('the key: value pairs', 'the key: value pairs', []),
    ('TOKEN=abc def', f'TOKEN={R} def', ['abc']), ('export API_KEY="a \\"b\\" c" tail', f'export API_KEY={R} tail', ['a \\"b']),
    ('Authorization: Basic dXNlcjpwYXNz', f'Authorization: {R}', ['dXNlcjpwYXNz']),
    ('Set-Cookie: sid=abc; path=/ zq', f'Set-Cookie: {R}', ['sid=abc', 'zq']),
    ('curl -u bob:secret123 host', f'curl -u {R} host', ['secret123']), ('curl -ubob:hunter2', f'curl -u{R}', ['hunter2']),
    ('sshpass -p hunter2 ssh host', f'sshpass -p {R} ssh host', ['hunter2']),
    ('docker login -u bob -p hunter2', f'docker login -u bob -p {R}', ['hunter2']),
    ('mysql -u root -phunter2 db', f'mysql -u root -p{R} db', ['hunter2']), ('Basic dXNlcjpwYXNz', f'Basic {R}', ['dXNlcjpwYXNz']),
    ('push with ghp_' + 'A' * 36, f'push with {R}', ['ghp_' + 'A' * 36]), ('key AKIAIOSFODNN7EXAMPLE', f'key {R}', ['AKIAIOSFODNN7EXAMPLE']),
    ('sk-' + 'e' * 12, R, ['sk-' + 'e' * 12]), ('eyJhbGciOi.eyJzdWIiOi.sigpart1', R, ['sigpart1']),
    ('**Password:** hunter2', f'**Password:** {R}', ['hunter2']), ('`password`: `hunter2`', f'`password`: `{R}`', ['hunter2']),
    ('| password | hunter2 |', f'| password | {R} |', ['hunter2']), ('password => hunter2', f'password => {R}', ['hunter2']),
    ('| Key | Value |', '| Key | Value |', []), ('| PASS | 12 |', '| PASS | 12 |', []),
    ('os.environ["API_KEY"] = "hunter2"', f'os.environ["API_KEY"] = {R}', ['hunter2']),
    # A name that is no credential never hides the credential behind it.
    ('Error: password=hunter2', f'Error: password={R}', ['hunter2']), ('note: token=hunter2', f'note: token={R}', ['hunter2']),
    ('env: API_KEY=hunter2 npm test', f'env: API_KEY={R} npm test', ['hunter2']),
    ('config: {password: hunter2}', f'config: {{password: {R}}}', ['hunter2']),
    ('monkey=password=hunter2', f'monkey=password={R}', ['hunter2']), ('tokenizer: password=hunter2', f'tokenizer: password={R}', ['hunter2']),
    ('user=bob&password=hunter2', f'user=bob&password={R}', ['hunter2']), ('foo=password=hunter2', f'foo=password={R}', ['hunter2']),
    ('password=xq9;user=bob', f'password={R};user=bob', ['xq9']), ('password=ab;cd1', f'password={R}', ['cd1']),
    ('echo "password=hunter2"', f'echo "password={R}"', ['hunter2']),
    ('_password=hunter2', f'_password={R}', ['hunter2']), ('__password__ = hunter2', f'__password__ = {R}', ['hunter2']),
    ('password\uff1ahunter2', f'password:{R}', ['hunter2']), ('\x1b[1mpassword\x1b[0m=hunter2', f'password={R}', ['hunter2']),
    ('pass\u200bword=hunter2', f'password={R}', ['hunter2']),
    ('SESSION_ID=hunter2', f'SESSION_ID={R}', ['hunter2']), ('JWT=hunter2', f'JWT={R}', ['hunter2']),
    ('PASS=hunter2', f'PASS={R}', ['hunter2']), ('PASS=12/12', 'PASS=12/12', []), ('PASS=test_widget', 'PASS=test_widget', []),
    ('bob:hunter2@10.1.1.1', f'{R}@{A}', ['hunter2', '10.1.1.1']), ('Failed to reach 10.1.1.1.', f'Failed to reach {A}.', ['10.1.1.1']),
    ('Error: fd00::1: refused', f'Error: {A}: refused', ['fd00']),
    # Names behind a dash (a removed diff line, a Java option), typed code, glued names.
    ('-DB_PASSWORD=hunter2', f'-DB_PASSWORD={R}', ['hunter2']), ('java -Dpassword=hunter2 -jar x', f'java -Dpassword={R} -jar x', ['hunter2']),
    ('vault login -token=hunter2', f'vault login -token={R}', ['hunter2']),
    ('api_key: str = "hunter2"', f'api_key: {R} = {R}', ['hunter2']),
    ('const apiKey: string = "hunter2"', f'const apiKey: {R} = {R}', ['hunter2']),
    ('SECRET_KEY: Final = "hunter2"', f'SECRET_KEY: {R} = {R}', ['hunter2']),
    ('password === "hunter2"', f'password === {R}', ['hunter2']), ('SECRET_KEY = """hunter2"""', f'SECRET_KEY = {R}', ['hunter2']),
    ('process.env.API_KEY || "hunter2"', f'process.env.API_KEY || {R}', ['hunter2']),
    ('The generated password is:\n```\nhunter2\n```', 'The generated password is:\n```\nhunter2\n```', []),
    ('DBPASS=hunter2', f'DBPASS={R}', ['hunter2']), ('csrftoken: hunter2xyz', f'csrftoken: {R}', ['hunter2xyz']),
    ('APIToken=hunter2', f'APIToken={R}', ['hunter2']), ('X-CSRFToken: hunter2xyz', f'X-CSRFToken: {R}', ['hunter2xyz']),
    ('passwords=hunter2', f'passwords={R}', ['hunter2']),
    # An empty NAME= takes no line; a value that starts with a mark is read to its end; a file name before a colon is a label.
    ('API_KEY=\nDEBUG=true', 'API_KEY=\nDEBUG=true', []), ('api_key=sk-abcdefghij.REST', f'api_key={R}', ['REST']),
    ('password:\n  hunter2', f'password:\n{R}', ['hunter2']), ('password: |\n  hunter2', f'password: |\n{R}', ['hunter2']),
    ('session.py: no findings', 'session.py: no findings', []), ('FAILED tests/auth/session.py::test_x', 'FAILED tests/auth/session.py::test_x', []),
    ('src/auth.py:45:10: error', 'src/auth.py:45:10: error', []), ('Reviewed auth/session.py: no findings', 'Reviewed auth/session.py: no findings', []),
    # The position of a name: after a dot, a bracket or a call.
    ('settings[0].password = "hunter2"', f'settings[0].password = {R}', ['hunter2']), ('get().api_key = "hunter2"', f'get().api_key = {R}', ['hunter2']),
    ('.password = "hunter2"', f'.password = {R}', ['hunter2']),
    # A key block quoted in a sentence takes only itself, and no line of prose behind it; a key in a diff, a quote or a numbered
    # listing goes with its body.
    ('quoted -----BEGIN RSA PRIVATE KEY-----\nBLOCKER: the migration deletes data\nRecommendation: rotate',
     f'quoted {R}\nBLOCKER: the migration deletes data\nRecommendation: rotate', []),
    ('quoted -----BEGIN PRIVATE KEY-----\nRecommendation: rotate the keys', f'quoted {R}\nRecommendation: rotate the keys', []),
    ('- -----BEGIN PRIVATE KEY-----\n- MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n- AQAB\n- -----END PRIVATE KEY-----\nafter',
     f'- {R}\nafter', ['MIIEv', 'AQAB']),
    ('> -----BEGIN PRIVATE KEY-----\n> MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n> -----END PRIVATE KEY-----\n> note', f'> {R}\n> note', ['MIIEv']),
    ('12: -----BEGIN PRIVATE KEY-----\n13: MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n14: -----END PRIVATE KEY-----\n15: text',
     f'12: {R}\n15: text', ['MIIEv']),
    ('     1\t-----BEGIN PRIVATE KEY-----\n     2\tMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n     3\t-----END PRIVATE KEY-----\nafter', f'     1\t{R}\nafter', ['MIIEv']),
    ('11:-----BEGIN PRIVATE KEY-----\n12-MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n13-AQAB9\n14-----END PRIVATE KEY-----', f'11:{R}', ['MIIEv', 'AQAB9']),
    ('5 -----BEGIN PRIVATE KEY-----\n6 MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nx', f'5 {R}\nx', ['MIIEv']),
    ('| -----BEGIN PRIVATE KEY-----\n| MIIEvQIBADANBgkqhkiG9w0BAQEFAASC | trailing\nnext', f'| {R} | trailing\nnext', ['MIIEv']),
    ('-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----\nnext1234abcd line',
     f'{R}\nnext1234abcd line', ['MIIEv']),
    # A key block quoted in a sentence takes only itself.
    ('I searched -----BEGIN RSA PRIVATE KEY----- and found none.\nBLOCKER next line',
     f'I searched {R} and found none.\nBLOCKER next line', []),
    ('unfinished \x1b]0;title\nnext line stays', 'unfinished \nnext line stays', []),
)
PROSE = (
    'max_tokens: 4096', 'the token count is 12', 'key: value pairs are listed below', 'tokenizer=x and model=y',
    'The file lists one key per line.', 'maximum tokens: 4096', 'keys: 3 items', 'See and/or and 1/2 for details.',
    'HTML tags such as </div> and <br/> stay.', '`max_tokens`: `4096`', 'Use --verbose to print more.', 'counts: tokens=12',
    'Lines 10 to 20 changed.', 'The secretary is in room 4.', 'PASS: test_widget passed', 'status=PASS', 'tests: 12 PASS, 0 FAIL',
    'A session of 3 turns ended.', 'session: 3', 'The bearer of the news left.', 'secret sauce', 'Set the passwd file',
    'Time: 12:30:45', 'x == y, a => b', 'name: value', 'user: bob', 'monkey=banana', 'sort key: name', 'ratio 1:2',
)

NAMES = ('password', 'PASSWORD', 'DB_PASS', 'api_key', 'API_KEY', 'apiKey', 'x-api-key', 'token', 'MY_TOKEN', 'secret',
         'AWS_SECRET_ACCESS_KEY', 'session_token', 'SESSION_ID', 'JWT', 'SECRETKEY', '_password', '__password__', 'passwd',
         'client_secret', 'api key', 'DBPASS', 'csrftoken', 'APIToken', 'passwords')
TEMPLATES = ('{N}={v}', '{N}: {v}', '{N} = {v}', '"{N}": "{v}"', "'{N}': '{v}'", '{N}="{v} tailword"', 'export {N}="{v}"',
             '--{N} {v}', '--{N}={v}', '-D{N}={v}', '-{N}={v}', '{N}\uff1a{v}', '{N}: str = "{v}"', 'const {N}: string = "{v}"',
             '{N}=ab;{v}', '{N}=ab&{v}')
OTHER = (
    'Authorization: Bearer {v}', 'Authorization: Basic {v}', '"Authorization": "Token {v}"', 'Bearer {v}', 'curl -u bob:{v} host',
    'curl --user=bob:{v}', 'sshpass -p {v} ssh host', 'docker login -p {v} registry.example', 'mysql -p{v}',
    'bob:{v}@host.example', 'bob:{v}@modelserver.lan', 'bob:{v}@10.9.8.7', 'bob:{v}@[fd00::1]:8000', 'https://bob:{v}@host/x',
    'postgres://bob:{v}@db.example/x', 'redis://:{v}@cache:6379', '-----BEGIN PRIVATE KEY-----\n{v}\n-----END PRIVATE KEY-----',
    '-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n\n{v}', '-----BEGIN PRIVATE KEY-----\\n{v}\\n-----END PRIVATE KEY-----',
    'Cookie: sid={v}; other=1', 'ghp_{v}{v}{v}', 'AKIA{V16}', 'sk-{v}', 'eyJ{v}.eyJ{v}.{v}', 'password:\n  {v}',
    'password: |\n  {v}', 'env: {{PASSWORD: {v}}}', 'password={v}&user=x', '{{"user":"bob","password":"{v}"}}',
    '     1\t-----BEGIN PRIVATE KEY-----\n     2\t{v}\n     3\t-----END PRIVATE KEY-----', '11:-----BEGIN PRIVATE KEY-----\n12-{v}',
    '- -----BEGIN PRIVATE KEY-----\n- {v}\n- -----END PRIVATE KEY-----', '> -----BEGIN PRIVATE KEY-----\n> {v}', '12: -----BEGIN PRIVATE KEY-----\n13: {v}',
    'settings[0].password = "{v}"', 'get().api_key = "{v}"', '[db]\npassword = {v}', 'PGPASSWORD={v} psql', '| API_KEY | {v} | notes |',
)
PLACES = ('connect build.modelserver.lan now', 'a.b.c.d.e.f.modelserver.lan', '10.9.8.7:8000', '010.009.008.007', '[fd00::1]:8000',
          '::ffff:10.9.8.7', '>/srv/pa-1/x', '=/srv/pa-3/x', '(/srv/pa-4/x)', '"/srv/pa-5/x"', ':/srv/pa-8/x', '~pa10/.ssh/id_rsa')
CONTEXTS = (
    '{s}', 'Error: {s}', 'note: {s}', 'env: {s} npm test', '{{{s}}}', 'config: {{{s}}}', 'user=bob&{s}', 'user=bob;{s}',
    '{s}&user=bob', 'echo "{s}"', '| {s} |', '```\n{s}\n```', '`{s}`', '**{s}**', 'password=zzzz1 {s}', '{s} password=zzzz2',
    '- {s}', '> {s}', '-{s}', '+{s}', 'x\t{s}', '({s}).', "'{s}'", 'a:b {s}', 'see ./x {s}',
)


def forms():
    """(text, markers): one form and the lower-case texts that must not be left behind."""
    items, number = [], 0

    def fresh():
        nonlocal number
        number += 1
        return f'tok{number:03d}zz9'
    for name in NAMES:
        for template in TEMPLATES:
            if (template.startswith('--') and ' ' in name) or (template.startswith('-D') and name in ('SESSION_ID', 'JWT')):
                continue
            value = fresh()
            items.append((template.format(N=name, v=value), [value] + (['tailword'] if 'tailword' in template else [])))
    for template in OTHER:
        value = fresh()
        text = template.replace('{V16}', 'ABCDEFGH' + value.upper()[:8]).format(v=value)
        items.append((text, [value.lower() if 'V16' not in template else 'abcdefgh' + value.lower()[:8]]))
    for text in PLACES:
        items.append((text, ['modelserver.lan', 'build.', '10.9.8.7', '010.009.008.007', 'fd00::1', 'pa-', 'pa10', 'id_rsa']))
    return items


class TableTests(unittest.TestCase):
    def test_every_row_comes_out_as_written_and_leaves_no_value(self):
        rule = make_filter()
        wrong = [(text, rule.text(text)) for text, expected, _ in ROWS if rule.text(text) != expected]
        self.assertEqual(wrong, [])
        leaked = [text for text, _, values in ROWS if any(value in rule.text(text) for value in values)]
        self.assertEqual(leaked, [])

    def test_ordinary_sentences_stay_word_for_word_in_the_neighbours_that_do_not_change_them(self):
        rule = make_filter()
        changed = [(context, sentence) for sentence in PROSE for context in ('{s}', 'Error: {s}', '- {s}', '```\n{s}\n```')
                   if rule.text(context.format(s=sentence)) != context.format(s=sentence)]
        self.assertEqual(changed, [])

    def test_no_form_leaves_its_value_in_any_neighbour_and_a_second_pass_changes_nothing(self):
        rule, found, unstable, total = make_filter(), [], [], 0
        for text, markers in forms():
            for context in CONTEXTS:
                if context == '-{s}' and text.startswith('-'):
                    continue
                combined = context.format(s=text)
                once = rule.text(combined)
                total += 1
                if any(marker in once.lower() for marker in markers):
                    found.append((context, text))
                if rule.text(once) != once:
                    unstable.append((context, text))
        self.assertGreater(total, 8000)
        self.assertEqual(found[:15], [], f'{len(found)} of {total} combinations leave a value behind')
        self.assertEqual(unstable[:15], [], f'{len(unstable)} of {total} change on a second pass')


class RuleTests(unittest.TestCase):
    def test_a_key_block_goes_whole_and_a_quoted_header_takes_only_itself(self):
        rule = make_filter()
        whole = '\n'.join(['before', '-----BEGIN OPENSSH PRIVATE KEY-----', 'b3BlbnNzaC1rZXktdjEAAAAA', 'zzbody99',
                           '-----END OPENSSH PRIVATE KEY-----', 'after', '-----BEGIN PGP PRIVATE KEY BLOCK-----', 'pgpbody77'])
        self.assertEqual(rule.text(whole), f'before\n{R}\nafter\n{R}')
        self.assertEqual(rule.text('x -----BEGIN PRIVATE KEY----- y\nline two'), f'x {R} y\nline two')

    def test_user_information_goes_before_host_names_and_addresses_are_replaced(self):
        rule = make_filter()
        forms = {'bob:hunterX9@modelserver.lan': f'{R}@{A}', 'bob:hunterX9@10.9.8.7': f'{R}@{A}',
                 'bob:hunterX9@10.1.1.1:8000': f'{R}@{A}:8000', 'bob:hunterX9@[fd00::1]:8000': f'{R}@[{A}]:8000',
                 'redis://:hunterX9@cache.example:6379': f'redis://{R}@cache.example:6379',
                 'bob:p@hunterX9@host.example': f'{R}@host.example'}
        self.assertEqual({text: rule.text(text) for text in forms}, forms)

    def test_every_subdomain_of_the_endpoint_host_goes_with_any_number_of_labels(self):
        rule = make_filter()
        forms = {'modelserver.lan': A, 'build.modelserver.lan': A, 'a.b.c.d.e.f.g.modelserver.lan': A, 'xmodelserver.lan': A,
                 'MODELSERVER.LAN:8443': A + ':8443', 'modelserver.lanX': A, 'x.modelserver.lan.': A + '.'}
        self.assertEqual({text: rule.text(text) for text in forms}, forms)

    def test_names_keep_their_brackets_and_lose_only_keys_and_places(self):
        rule = make_filter()
        for name in ('app/[id]/page.tsx', 'app/(auth)/login/page.tsx', 'app/@modal/(.)photo/[id]/page.tsx', 'a b&c$d@e#f%g.txt',
                     'and/or 1/2.txt', 'gcc -I/srv/private/include', 'image@sha256:abc'):
            self.assertEqual(rule.name(name), name)
        self.assertEqual(rule.name('API_KEY=hunter2.txt'), f'API_KEY={R}')
        self.assertEqual(rule.name('x.modelserver.lan 10.9.8.7 /srv/user-home/a'), f'{A} {A} ~/a')
        self.assertEqual(rule.name('p\u200bq API_KEY=abc.txt'), f'p\\u200bq API_KEY={R}')  # written out, not dropped, also when a key goes
        self.assertEqual(rule.name('dump_ghp_' + 'A' * 36 + '.txt'), f'dump_{R}.txt')
        self.assertEqual(rule.name('user_192.168.1.5_x.txt'), f'user_{A}_x.txt')
        self.assertEqual(rule.name('src/[token=uuid]/+page.svelte'), f'src/[token={R}]/+page.svelte')
        # An address behind a dot goes (dump.10.0.0.5.log), a version does not (v1.2.3.4.5).
        self.assertEqual([rule.name(text) for text in ('dump.10.0.0.5.log', 'access.192.168.1.5.txt', 'v1.2.3.4.5', 'pkg-1.2.3.4.5')],
                         [f'dump.{A}.log', f'access.{A}.txt', 'v1.2.3.4.5', 'pkg-1.2.3.4.5'])
        # A name is not cut together with the server name: no word characters are taken with it.
        self.assertEqual([rule.name(text) for text in ('xmodelserver.lan', 'modelserver.lanX.txt')], [f'x{A}', f'{A}X.txt'])
        hosts = rf.Filter(['ollama', 'modelserver.lan'])
        self.assertEqual([hosts.name(text) for text in ('src/ollama_client.py', 'ollama:11434', 'a@ollama', 'build.modelserver.lan.txt')],
                         ['src/ollama_client.py', f'{A}:11434', f'a@{A}', f'{A}.txt'])

    def test_marks_are_counted_and_the_words_of_a_mark_are_never_read_as_a_name(self):
        rule = make_filter()
        rule.text('password=hunter2 from 10.9.8.7 in /srv/x')
        self.assertEqual(dict(rule.removed), {'credential': 1, 'address': 1, 'path': 1})
        self.assertEqual(rule.text('api_key=<credential removed>REST and credential removed>'), f'api_key={R} and credential removed>')
        self.assertEqual(rule.text(f'api_key={R}'), f'api_key={R}')
        text = '::/srv/xsecret;"tok1zz9\\value@PASS'  # a mark is a delimiter like < in the next pass
        self.assertEqual(rule.text(rule.text(text)), rule.text(text))

    def test_the_invisible_list_covers_every_format_and_control_character(self):
        if unicodedata.unidata_version > '16.0.0':
            self.skipTest('the list was written for Unicode 16: add the new format characters of this interpreter')
        missed = [f'U+{code:04X}' for code in range(0x110000) if unicodedata.category(chr(code)) in ('Cf', 'Cc')
                  and chr(code) not in '\t\n' and rf.normalise(f'a{chr(code)}b') not in ('ab', 'a\nb', 'a b')]
        self.assertEqual(missed, [])


class TimeTests(unittest.TestCase):
    def measure(self, text):
        rule, best = make_filter(), None
        for _ in range(3):
            started = time.process_time()  # processor time: waiting for a processor is not the filter's time
            rule.text(text)
            best = min(best or 1e9, time.process_time() - started)
        return best

    def test_four_times_the_text_takes_far_less_than_sixteen_times_as_long(self):
        # Measured by the ratio of two sizes, not by seconds: a rule that reads the rest of the text for every value (or the
        # whole line for every name) is quadratic and takes about sixteen times as long.
        fillers = {'password=a;': lambda n: 'password=a;' * (n // 11), 'password ': lambda n: 'password ' * (n // 9),
                   'a=': lambda n: 'a=' * (n // 2), ' ': lambda n: ' ' * n, '/': lambda n: '/' * n, ':@': lambda n: ':@' * (n // 2),
                   'underscores': lambda n: 'password: **' + '_' * n + 'x', 'PASS=test': lambda n: 'PASS=' + 'test' * (n // 4) + '!',
                   'key block': lambda n: '-----BEGIN PRIVATE KEY-----' * (n // 27), '1.2.3.4 ': lambda n: '1.2.3.4 ' * (n // 8),
                   'a.': lambda n: 'a.' * (n // 2), '1.2.3.4_': lambda n: '1.2.3.4_' * (n // 8), 'key block lines': lambda n: '- -----BEGIN PRIVATE KEY-----\n' * (n // 30),
                   'key header then spaces': lambda n: '-----BEGIN PRIVATE KEY-----\n' + ' ' * n}
        for name, build in fillers.items():
            with self.subTest(filler=name):
                small, large = self.measure(build(60000)), self.measure(build(240000))
                self.assertLess(large / max(small, 0.01), 9, f'{name!r}: {small:.3f} s then {large:.3f} s')
                self.assertLess(large, 1.5, f'{name!r}: {large:.3f} s for 240000 characters')  # a large constant is a defect too


class NotRecognisedTests(unittest.TestCase):
    def test_what_the_notes_say_is_not_recognised_is_not_recognised(self):
        # If one of these is ever recognised, take it off the list in NOTES and in the contract.
        rule = make_filter()
        for text in ('pin=4821', 'token: somevalue', 'password hunter', 'password=correct horse battery staple'.split('=')[1],
                     'uses hunter2 as the password', 'define("DB_PASSWORD", "hunter2")', '<password>hunter2</password>',
                     'echo hunter2 | docker login --password-stdin', 'htpasswd -b f bob hunter2', 'curl -su bob:hunter2 host', 'api_key = os.environ.get("K") or "hunter2"', 'let password: &str = "hunter2"',
                     'apiKey?: string = "hunter2"',
                     '"api_keys": [\n  "hunter2"\n]'.split('\n')[1], 'password=;hunter2', 'Basic abc',
                     'C:\\Users\\bob\\x', 'mail bob@example.com', 'gcc -I/srv/private/include'):
            self.assertIn('hunter2', rule.text(text)) if 'hunter2' in text else self.assertEqual(rule.text(text), text, text)


if __name__ == '__main__':
    unittest.main()
