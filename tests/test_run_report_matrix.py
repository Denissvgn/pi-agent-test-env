"""`report`: every credential form behind, in front of and inside every kind of neighbour, and what stays.

Each form (a credential written one way) is put into each context (a log label, braces, a query string, a table cell,
a code fence, a file name, behind or in front of another credential, in upper case, ...) and the filter is applied to
the result. The value that the form carries must not be left in what comes out. A second list holds ordinary
sentences, which must come out word for word in the contexts that do not change them. The lists are written here in
plain sight; the product of the two is generated. No Docker, model or network."""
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
import pi_lab as lab
import run_report
from test_run_changes import Base

NAMES = ('password', 'PASSWORD', 'Password', 'DB_PASS', 'api_key', 'API_KEY', 'apiKey', 'x-api-key', 'token', 'MY_TOKEN',
         'secret', 'SECRET', 'AWS_SECRET_ACCESS_KEY', 'UNSLOTH_API_KEY', 'session_token', 'SESSION_ID', 'JWT', 'BEARER',
         'SECRETKEY', 'PRIVATEKEY', '_password', '__password__', 'passwd', 'pwd', 'passphrase', 'client_secret',
         'auth_token', 'PRIVATE_KEY', 'api key', 'session', 'PASS')
# {N} is a name, {v} a fresh value. A value with `tail` carries a second word that must go with it.
ASSIGN = ('{N}={v}', '{N}: {v}', '{N} = {v}', '{N}:{v}', '"{N}": "{v}"', "'{N}': '{v}'", '{N}="{v} tailword"',
          'export {N}="{v}"', '--{N} {v}', '--{N}={v}', '{N}\uff1a{v}', '{N}\uff1d{v}', '{N} := {v}', '"{N}": "{v}",',
          '{N}=ab;{v}', '{N}=ab,{v}', '{N}=ab&{v}', '{N}=ab)cd{v}', '{N}=ab|{v}', '{N}=ab]{v}', '{N}=ab}}{v}')
OTHER = (
    'Authorization: Bearer {v}', 'Authorization: Basic {v}', 'Authorization: Token {v} tailword',
    'authorization = Digest {v} tailword', 'Bearer {v}', 'Basic {v}',
    'curl -u bob:{v} host', 'curl -ubob:{v}', 'curl --user bob:{v} host', 'curl --user=bob:{v}',
    'sshpass -p {v} ssh host', 'docker login -u bob -p {v}', 'docker login -p {v} registry.example', 'mysql -p{v}',
    'redis-cli -a {v}', 'passwd {v}', 'machine h.example login bob password {v}', 'login bob password {v}',
    '<password>{v}</password>', '<PASSWORD>{v}</PASSWORD>', '<add key="password" value="{v}"/>',
    '- name: DB_PASSWORD\n  value: {v}', '{{"name": "DB_PASSWORD", "value": "{v}"}}',
    'bob:{v}@host.example', 'bob:{v}@modelserver.lan', 'bob:{v}@10.9.8.7', 'bob:{v}@10.009.008.007:8000',
    'bob:{v}@modelserver.lan:8443', 'bob:{v}@[fd00::1]:8000', 'bob:p@{v}@host.example', 'https://bob:{v}@host.example/x',
    'postgres://bob:{v}@db.example/x', 'postgres://bob:{v}@modelserver.lan/x',
    '-----BEGIN PRIVATE KEY-----\n{v}\n-----END PRIVATE KEY-----',
    '-----BEGIN RSA PRIVATE KEY-----\n{v}', 'Cookie: sid={v}; other=1', 'Set-Cookie: sid={v}; Path=/',
    'ghp_{v}{v}{v}', 'AKIA{V16}', 'sk-{v}', 'eyJ{v}.eyJ{v}.{v}',
    'password: {v}', 'password:\n  {v}',
    # forms of everyday logs, configuration files and commands
    'APIKEY={v}', 'api key: {v}', 'API KEY = {v}', '"Authorization": "Token {v}"', '{{"Authorization":"Bearer {v}"}}',
    "-H 'Authorization: token {v}'", 'redis://:{v}@cache:6379', 'postgres://app:{v}@db/prod',
    'mongodb+srv://u:{v}@c.example.net/db', 'mysql --password {v}', 'sessionid: {v}', 'PGPASSWORD={v} psql', 'pwd={v}',
    'github_token: {v}', 'GITHUB_TOKEN={v}', 'HF_TOKEN={v}', 'OPENAI_API_KEY={v}', 'api-key: {v}', 'x-api-key:{v}',
    'apikey={v}', 'CLIENT_SECRET: {v}', 'The password is {v}.', 'my password was "{v}"', 'token = "{v}"', 'key={v}',
    'KEY: {v}', 'private_key = {v}', 'ssh_key={v}', 'access_token={v}', 'refresh_token":"{v}"', 'auth={v}', 'auth: {v}',
    'pat={v}', 'PASS={v}', 'env: {{PASSWORD: {v}}}', 'password={v}&user=x', 'password={v},other', '{{password: "{v}"}}',
    'Password: **{v}**', 'password = `{v}`', 'wget --http-password={v}', '--http-password {v}',
    '//registry.npmjs.org/:_authToken={v}', '_auth={v}', 'aws_secret_access_key = {v}', 'AWS_SESSION_TOKEN={v}',
    'bearer {v}', 'ssh://git:{v}@host/r', 'password={v}\u200b', 'pass\u200bword={v}', '-e API_KEY={v}',
    '-e "API_KEY={v}"', '--env API_KEY={v}', '--build-arg TOKEN={v}', '  - name: x\n    password: {v}',
    '[db]\npassword = {v}', '<apiKey>{v}</apiKey>', 'password": "{v}"', '"password" : "{v}"', "'password' : '{v}'",
    '{{"user":"bob","password":"{v}"}}', '{{"pw":"{v}"}}', 'login: bob / pass: {v}', 'username=bob password={v}',
    'Password:\t{v}', 'password\u00a0=\u00a0{v}', 'PASSWORD ={v}', 'credentials: bob:{v}', 'creds=bob:{v}',
    'password=\x1b[0m{v}', '\x1b[1mpassword\x1b[0m={v}', 'pass\x08word={v}', 'password:\r\n {v}',
    '\\"password\\":\\"{v}\\"', '\u201cpassword\u201d: \u201c{v}\u201d', 'password=\\"{v}\\"', 'password="{v}',
    'user bob password {v}', 'password2={v}', 'db.password={v}', 'spring.datasource.password={v}', 'PW={v}',
    'secret_key_base: {v}', 'SECRET_KEY_BASE={v}', 'sessionKey={v}', 'password => {v}', 'password -> {v}',
    'password\u2192{v}', '| password | {v} |', '| API_KEY | {v} | notes |',
    'password: |\n  {v}', 'password: >-\n  {v}', 'requests.get(u, auth=("bob", "{v}"))', 'password=[a, "{v}"]',
    '<b>Password:</b> {v}', '<td>password</td><td>{v}</td>', '<dt>secret</dt>\n<dd>{v}</dd>', 'set the password to {v}',
    "set password to '{v}'", '[sudo] password for bob: {v}', 'Password for bob@host.example: {v}',
    'aws configure set aws_secret_access_key {v}', 'npm config set //reg.example/:_authToken {v}',
    'heroku config:set API_KEY={v}', 'git config user.password {v}', 'password=a\\ {v}', 'token:\n  {v}',
    'auth: {{user: bob, pass: {v}}}', 'api_key = os.getenv("API_KEY", "{v}")', 'The key is {v}',
    'I used the token {v} to log in', 'unzip -P {v} a.zip', '7z a -p{v} x.7z', 'smbclient -U bob%{v} //h/s',
    'password!="{v}"', 'ENV PASSWORD {v}', 'ARG TOKEN={v}', 'openssl enc -pass pass:{v}', 'mysql -u root -p{v} db',
    'gpg --passphrase {v}', 'secret {v}', 'client = Client(api_key="{v}")', 'Client(token="{v}", user="x")',
)
# Names and paths that must not remain: the text is a form, the markers are what must be gone.
ADDRESS_FORMS = ('connect build.modelserver.lan now', 'a.b.c.d.e.f.modelserver.lan', 'MODELSERVER.LAN:8443',
                 'modelserver.lan.corp', '10.9.8.7:8000', '010.009.008.007:8000', '[fd00::1]:8000', '::ffff:10.9.8.7',
                 '[::FFFF:0A09:0807]:8000', 'user@10.9.8.7', 'x.modelserver.lan:443/path')
PATH_FORMS = ('>/srv/pa-1/x.txt', '</srv/pa-2/x.txt', '=/srv/pa-3/x.txt', '(/srv/pa-4/x.txt)', '"/srv/pa-5/x.txt"',
              '`/srv/pa-6/x.txt`', ':/srv/pa-7/x.txt', ' /srv/pa-8/x.txt', '/srv/my pa-9 dir/x.txt', '~pa10/.ssh/id_rsa',
              '[/srv/pa-11/x.txt]', '/srv/pa-12')
CONTEXTS = (
    '{s}', 'Error: {s}', 'note: {s}', 'Found: {s}', 'Output: {s}', 'env: {s} npm test', '{{{s}}}', 'config: {{{s}}}',
    'env: {{{s}}}', '({s})', '[{s}]', 'user=bob&{s}', 'user=bob;{s}', '?user=bob&{s}', 'foo={s}', 'a=1, {s}',
    '{s}&user=bob', '{s};user=bob', '{s}, user=bob', 'echo "{s}"', "bash -c '{s}'", '| {s} |', '| a | {s} | b |',
    '```\n{s}\n```', '`{s}`', '**{s}**', '{s}.txt', 'password=zzzz1 {s}', 'token: abcdefg12 {s}', '{s} password=zzzz2',
    '- {s}', '> {s}', 'x\t{s}', 'Error:{s}', 'see https://x.example/a {s}', 'in /srv/x {s}', 'UPPER:{s}',
    'KEY=1 {s}', 'user=bob\n{s}', '{s}\nuser=bob', '{s}.', '({s}).', '"{s}"', "'{s}'", 'cmd: {s} --flag', '{s} # comment',
    '  {s}', '# {s}', '$ {s}', 'x {s} y', '{s}\n{s}', 'api_key=short {s}', 'msg: "failed: {s}"', 'a:b {s}', '1 {s}',
)
# Contexts that keep ordinary sentences as they are.
SAFE_CONTEXTS = ('{s}', 'Error: {s}', '- {s}', '> {s}', '```\n{s}\n```', 'note: {s}')
PROSE = (
    'max_tokens: 4096', 'the token count is 12', 'key: value pairs are listed below', 'tokenizer=x and model=y',
    'The file lists one key per line.', 'Set the timeout to 900 seconds.', 'max_total_tokens: 500000',
    'maximum tokens: 4096', 'keys: 3 items', 'See and/or and 1/2 for details.', 'The ratio is 3/4 of the total.',
    'HTML tags such as </div> and <br/> stay.', '| Key | Value |', '| PASS | 12 |', '**PASS:** 12',
    '`max_tokens`: `4096`', 'the `token` count is 12', 'Use --verbose to print more.',
    'The api_key_env field names a variable.', 'counts: tokens=12', 'Run the check again after the fix.',
    'Lines 10 to 20 changed.', 'Output went to stdout and stderr.', 'The secretary is in room 4.',
    'PASS: test_widget passed', 'status=PASS', 'result: PASS', 'tests: 12 PASS, 0 FAIL', 'PASS=12',
    'a pass through the file', 'we pass the arguments on', 'Error: the file was not found',
    'A session of 3 turns ended.', 'session: 3', 'The bearer of the news left.', 'passwords are not shown',
    'Reset by the secret service.', 'Keys: 1, 2, 3', 'time=12:30 token_count=40', 'n_keys: 4', 'tokens: 1200',
    'Token usage: input 1200 output 30', 'keys=3', 'PASS: 12 tests', 'PASS', 'author: bob', 'monkey=banana',
    'sort key: name', 'the secret is that it works', 'secret sauce', 'password reset flow', 'hash key',
    'private key rotation docs', 'Set the passwd file', 'The pwd command prints the directory.', 'Bearer of news',
    'Wrote 3 files to out/', 'Done: 4 passed, 0 failed',
    'Time: 12:30:45', 'ratio 1:2', 'The a:b pair', 'e.g. this', 'version 1.2.3', 'x = 5', 'a == b', 'foo => bar',
    'name: value', 'id: 7', 'user: bob', 'login: bob',
)


ANY_CASE = set()  # the forms whose name may be written in any case; the others are case sensitive (a flag, a shape)


def forms():
    """(text, markers): one credential form and the lower-case texts that must not be left behind."""
    items, number = [], 0

    def fresh():
        nonlocal number
        number += 1
        return f'tok{number:03d}zz9'
    for name in NAMES:
        for template in ASSIGN:
            if template.startswith('--') and ' ' in name:
                continue  # a flag has no space in its name
            value = fresh()
            text = template.format(N=name, v=value)
            ANY_CASE.add(text)
            items.append((text, [value] + (['tailword'] if 'tailword' in text else [])))
    for template in OTHER:
        value = fresh()
        text = template.replace('{V16}', 'ABCDEFGH' + value.upper()[:8]).format(v=value)
        marker = [value]
        if 'V16' in template:
            marker = ['abcdefgh' + value.upper()[:8].lower()]
        items.append((text, marker + (['tailword'] if 'tailword' in text else [])))
    return items


def other_forms():
    """Addresses and paths: (text, markers)."""
    items = []
    for text in ADDRESS_FORMS:
        items.append((text, ['modelserver.lan', '10.9.8.7', '010.009.008.007', 'fd00::1', 'build.']))
    for text in PATH_FORMS:
        marker = next(part for part in ('pa-10', 'pa10', 'pa-11', 'pa-12', 'pa-9', 'pa-8', 'pa-7', 'pa-6', 'pa-5', 'pa-4',
                                        'pa-3', 'pa-2', 'pa-1') if part in text)
        items.append((text, [marker] + (['id_rsa'] if 'id_rsa' in text else [])))
    return items


def combinations(items, contexts=CONTEXTS):
    for text, markers in items:
        for context in contexts:
            if context == 'UPPER:{s}':
                if text in ANY_CASE:
                    yield context, text, markers, ('UPPER:' + text).upper()
            else:
                yield context, text, markers, context.format(s=text)


def leaks(report, items=None):
    """(total, the combinations that left a marker behind) for the forms; the report's filter does the work."""
    found, total = [], 0
    for context, text, markers, combined in combinations(items if items is not None else forms() + other_forms()):
        total += 1
        out = report.scrub(combined).lower()
        if any(marker.lower() in out for marker in markers):
            found.append((context, text, out))
    return total, found


def changed_prose(report):
    """(total, the sentences in a context that do not come out word for word)."""
    found, total = [], 0
    for sentence in PROSE:
        for context in SAFE_CONTEXTS:
            total += 1
            combined = context.format(s=sentence)
            out = report.scrub(combined)
            if out != combined:
                found.append((context, sentence, out))
    return total, found


def pairs(items, contexts=CONTEXTS):
    """Every context inside every other context, for the forms given."""
    for text, markers in items:
        for outer in contexts:
            for inner in contexts:
                if 'UPPER' in outer or 'UPPER' in inner:
                    continue
                yield outer, inner, text, markers, outer.format(s=inner.format(s=text))


class MatrixTests(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix='report-matrix-home-')).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)
        environment = {'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.home / 'config'),
                       'XDG_STATE_HOME': str(self.home / 'state'), 'XDG_CACHE_HOME': str(self.home / 'cache'),
                       'PI_LAB_SECRETS_DIR': str(self.home / 'secrets')}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def report(self):
        self.make()
        result = json.loads((self.run_dir / 'result.json').read_text())
        result['endpoint']['routes']['base_url']['url'] = 'http://modelserver.lan:8443/v1'
        result['endpoint']['routes']['host_base_url']['url'] = 'http://[::ffff:10.9.8.7]:8000/v1'
        return run_report.Report(lab, self.run_dir, result, None, None)

    def test_no_form_leaves_its_value_in_any_neighbour(self):
        report = self.report()
        total, found = leaks(report)
        self.assertGreater(total, 10000)
        self.assertEqual([(context, text) for context, text, _ in found][:20], [],
                         f'{len(found)} of {total} combinations leave a value behind')

    def test_no_form_leaves_its_value_in_two_neighbours_at_once(self):
        report = self.report()
        # A path with spaces next to another path is cut at the spaces (documented), so it is left out here.
        sample = forms()[::9] + [item for item in other_forms() if not item[0].startswith('/srv/my ')]
        found, total = [], 0
        for outer, inner, text, markers, combined in pairs(sample):
            total += 1
            out = report.scrub(combined).lower()
            if any(marker.lower() in out for marker in markers):
                found.append((outer, inner, text))
        self.assertGreater(total, 100000)
        self.assertEqual(found[:20], [], f'{len(found)} of {total} combinations leave a value behind')

    def test_ordinary_sentences_come_out_word_for_word(self):
        report = self.report()
        total, found = changed_prose(report)
        self.assertEqual([(context, sentence, out) for context, sentence, out in found][:20], [],
                         f'{len(found)} of {total} sentences were changed')

    def test_a_second_pass_changes_nothing(self):
        # The filter's own output is text that the filter may meet again (a report pasted into agent text).
        report = self.report()
        again = []
        for context, text, markers, combined in combinations(forms() + other_forms()):
            once = report.scrub(combined)
            if report.scrub(once) != once:
                again.append((context, text, once))
        self.assertEqual(again[:20], [], f'{len(again)} combinations change on a second pass')


if __name__ == '__main__':
    unittest.main()
