"""`report`: the rules for credentials, known token shapes and curl users, as one table with the expected text written by hand.

Each row is an input line of agent text and the line that the report must print for it. The expected lines are written
from the rules alone, not copied from the output. Each row also names the values that must not appear anywhere in the
report, which are checked again with the same text placed in a check name, so that a split at 300 characters is
covered. One report is rendered through the real command; no Docker, model or network."""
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
import pi_lab as lab
from test_run_changes import Base

R = '<credential removed>'
# (input line, expected line, values that must not appear)
RULES = (
    ('password: hunter2', f'password: {R}', ['hunter2']),
    ('Password: hunter2', f'Password: {R}', ['hunter2']),
    ('password=12345678', f'password={R}', ['12345678']),
    ('API key: abc', f'API key: {R}', ['abc']),
    ('api_key=abc', f'api_key={R}', ['abc']),
    ('DB_PASS=abc', f'DB_PASS={R}', ['abc']),
    ('DB_PASS: 12', 'DB_PASS: 12', []),
    ('PASS: test_x', 'PASS: test_x', []),
    ('pass: 12', 'pass: 12', []),
    ('token: 12', 'token: 12', []),
    ('max_tokens: 4096', 'max_tokens: 4096', []),
    ('the key: value pairs', 'the key: value pairs', []),
    ('token: abcdefgh1', f'token: {R}', ['abcdefgh1']),
    ('token: somevalue', 'token: somevalue', []),
    ('token: abcdefghijklmnopqrstu', f'token: {R}', ['abcdefghijklmnopqrstu']),
    ('password is "hunter2"', f'password is {R}', ['hunter2']),
    ('password is hunter', 'password is hunter', []),
    ('password is hunter2', f'password is {R}', ['hunter2']),  # a digit: the value goes
    ('the password was 12x', f'the password was {R}', ['12x']),
    ('the token count is 12', 'the token count is 12', []),
    ('TOKEN=abc def', f'TOKEN={R} def', ['abc']),
    ('export API_KEY="a \\"b\\" c" tail', f'export API_KEY={R} tail', ['a \\"b\\" c']),
    ('export UNSLOTH_API_KEY="very secret" tail', f'export UNSLOTH_API_KEY={R} tail', ['very secret']),
    ('Authorization: Basic dXNlcjpwYXNz', f'Authorization: {R}', ['dXNlcjpwYXNz']),
    ('Authorization: Token abc tail words', f'Authorization: {R}', ['abc', 'tail words']),
    ('Set-Cookie: sid=abc; path=/ zqtailzq', f'Set-Cookie: {R}', ['sid=abc', 'zqtailzq']),
    ('cookie: a=b; c=d', f'cookie: {R}', ['a=b', 'c=d']),
    ('curl -u bob:secret123 host', f'curl -u {R} host', ['bob:secret123', 'secret123']),
    ('curl --user alice:pw9 host', f'curl --user {R} host', ['alice:pw9']),
    ('use -u to update', 'use -u to update', []),
    ('push with ghp_' + 'A' * 36, f'push with {R}', ['ghp_' + 'A' * 36]),
    ('key AKIAIOSFODNN7EXAMPLE', f'key {R}', ['AKIAIOSFODNN7EXAMPLE']),
    ('AIza' + 'a' * 35, R, ['AIza' + 'a' * 35]),
    ('hf_' + 'b' * 20, R, ['hf_' + 'b' * 20]),
    ('npm_' + 'c' * 36, R, ['npm_' + 'c' * 36]),
    ('sk_live_' + 'd' * 12, R, ['sk_live_' + 'd' * 12]),
    ('sk-' + 'e' * 12, R, ['sk-' + 'e' * 12]),
    ('eyJhbGciOi.eyJzdWIiOi.sigpart1', R, ['eyJhbGciOi.eyJzdWIiOi.sigpart1']),
    ('github_pat_' + 'f' * 22, R, ['github_pat_' + 'f' * 22]),
    ('glpat-' + 'g' * 20, R, ['glpat-' + 'g' * 20]),
    ('xoxb-' + '1' * 12, R, ['xoxb-' + '1' * 12]),
    ('(ghp_' + 'h' * 36 + ')', f'({R})', ['ghp_' + 'h' * 36]),
    ('gho_' + 'i' * 36, R, ['gho_' + 'i' * 36]),
    ('ghs_' + 'j' * 36, R, ['ghs_' + 'j' * 36]),
    ('ASIA' + 'K' * 16, R, ['ASIA' + 'K' * 16]),
    ('sk_test_' + 'L' * 12, R, ['sk_test_' + 'L' * 12]),
    ('Note: nothing here', 'Note: nothing here', []),
    ('api key: "x y" more', f'api key: {R} more', ['x y']),
    ('Password policy: minimum 12 characters.', f'Password policy: {R} 12 characters.', ['minimum']),
    ('**Password:** hunter2', '**Password:** <credential removed>', ['hunter2']),
    ('`password`: `hunter2`', '`password`: `<credential removed>`', ['hunter2']),
    ('| password | hunter2 |', '| password | <credential removed> |', ['hunter2']),
    ('os.environ["API_KEY"] = "hunter2"', 'os.environ["API_KEY"] = <credential removed>', ['hunter2']),
    ('password \u2192 hunter2', 'password \u2192 <credential removed>', ['hunter2']),
    ('password => hunter2', 'password => <credential removed>', ['hunter2']),
    ('curl -ubob:hunter2', 'curl -u<credential removed>', ['bob:hunter2', 'hunter2']),
    ('**PASSWORD:** HUNTER2', '**PASSWORD:** <credential removed>', ['HUNTER2']),
    ('| PASSWORD | HUNTER2 |', '| PASSWORD | <credential removed> |', ['HUNTER2']),
    ('| Key | Value |', '| Key | Value |', []),
    ('| PASS | 12 |', '| PASS | 12 |', []),
    ('**PASS:** 12', '**PASS:** 12', []),
    ('`max_tokens`: `4096`', '`max_tokens`: `4096`', []),
    ('the `token` count is 12', 'the `token` count is 12', []),
    ('| KEY | ORANGE |', '| KEY | ORANGE |', []),
    # A name that is no credential must not hide the credential behind it; a log label before a variable is the commonest form.
    ('Error: password=hunter2', f'Error: password={R}', ['hunter2']),
    ('Found: API_KEY=hunter2', f'Found: API_KEY={R}', ['hunter2']),
    ('note: token=hunter2', f'note: token={R}', ['hunter2']),
    ('env: API_KEY=hunter2 npm test', f'env: API_KEY={R} npm test', ['hunter2']),
    ('config: {password: hunter2}', f'config: {{password: {R}}}', ['hunter2']),
    ('env: {PASSWORD: hunter2}', f'env: {{PASSWORD: {R}}}', ['hunter2']),
    ('user=bob&password=hunter2', f'user=bob&password={R}', ['hunter2']),
    ('user=bob;password=hunter2', f'user=bob;password={R}', ['hunter2']),
    ('?user=bob&token=hunter2', f'?user=bob&token={R}', ['hunter2']),
    ('foo=password=hunter2', f'foo=password={R}', ['hunter2']),
    ('password=xq9;user=bob', f'password={R};user=bob', ['xq9']),
    ('password=ab;cd1', f'password={R}', ['cd1']),
    ('password=ab&cd1 tail', f'password={R} tail', ['cd1']),
    ('echo "password=hunter2"', f'echo "password={R}"', ['hunter2']),
    ('{"msg": "failed: password=hunter2"}', f'{{"msg": "failed: password={R}"}}', ['hunter2']),
    # The same through a name that starts with an underscore, in another script, with markup or a prompt.
    ('_password=hunter2', f'_password={R}', ['hunter2']),
    ('__password__ = hunter2', f'__password__ = {R}', ['hunter2']),
    ('password\uff1ahunter2', f'password:{R}', ['hunter2']),
    ('password\uff1dhunter2', f'password={R}', ['hunter2']),
    ('\x1b[1mpassword\x1b[0m=hunter2', f'password={R}', ['hunter2']),
    ('pass\u200bword=hunter2', f'password={R}', ['hunter2']),
    ('<b>Password:</b> hunter2', f'<b>Password:</b> {R}', ['hunter2']),
    ('<password>hunter2</password>', f'<password>{R}</password>', ['hunter2']),
    ('<td>password</td><td>hunter2</td>', f'<td>password</td><td>{R}</td>', ['hunter2']),
    ('[sudo] password for bob: hunter2', f'[sudo] password for bob: {R}', ['hunter2']),
    ('"name": "DB_PASSWORD", "value": "hunter2"', f'"name": "DB_PASSWORD", "value": {R}', ['hunter2']),
    ('SESSION_ID=hunter2', f'SESSION_ID={R}', ['hunter2']),
    ('JWT=hunter2', f'JWT={R}', ['hunter2']),
    ('BEARER: hunter2xyz', f'BEARER: {R}', ['hunter2xyz']),
    ('SECRETKEY=hunter2', f'SECRETKEY={R}', ['hunter2']),
    ('PRIVATEKEY=hunter2', f'PRIVATEKEY={R}', ['hunter2']),
    ('PASS=hunter2', f'PASS={R}', ['hunter2']),
    ('PASS=12/12', 'PASS=12/12', []),
    ('PASS=test_widget', 'PASS=test_widget', []),
    ('PASS=ok', 'PASS=ok', []),
    ('PASS: hunter2xyz', f'PASS: {R}', ['hunter2xyz']),
    ('sshpass -p hunter2 ssh host', f'sshpass -p {R} ssh host', ['hunter2']),
    ('docker login -u bob -p hunter2', f'docker login -u bob -p {R}', ['hunter2']),
    ('mysql -u root -phunter2 db', f'mysql -u root -p{R} db', ['hunter2']),
    ('passwd hunter2', f'passwd {R}', ['hunter2']),
    ('machine h login bob password hunter2', f'machine h login bob password {R}', ['hunter2']),
    ('set the password to hunter2', f'set the password to {R}', ['hunter2']),
    ('api_key = os.getenv("API_KEY", "hunter2")', f'api_key = {R}', ['hunter2']),
    ('Basic dXNlcjpwYXNz', f'Basic {R}', ['dXNlcjpwYXNz']),
    ('bob:hunter2@10.1.1.1', f'{R}@<address removed>', ['hunter2', '10.1.1.1']),
    ('bob:hunter2@host.example', f'{R}@host.example', ['hunter2']),
    ('Failed to reach 10.1.1.1.', 'Failed to reach <address removed>.', ['10.1.1.1']),
    ('Error: fd00::1: refused', 'Error: <address removed>: refused', ['fd00']),
    ('so, it is 12 and the key is 1', 'so, it is 12 and the key is 1', []),
    ('Time: 12:30:45 and ratio 1:2', 'Time: 12:30:45 and ratio 1:2', []),
    ('status=PASS', 'status=PASS', []),
    ('foo => bar', 'foo => bar', []),
    ('x == y', 'x == y', []),
    ('user: bob', 'user: bob', []),
)
# A strong name with nothing behind its colon: the next non-empty line goes (YAML).
YAML = ('password:', '  hunter2', 'after the value', ['hunter2'])


class RulesTests(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix='report-rules-home-')).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)
        environment = {'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.home / 'config'),
                       'XDG_STATE_HOME': str(self.home / 'state'), 'XDG_CACHE_HOME': str(self.home / 'cache'),
                       'PI_LAB_SECRETS_DIR': str(self.home / 'secrets')}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def render(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.cli(['report', '--run', str(self.run_dir)])
        self.err = err.getvalue()
        return code, out.getvalue()

    def test_every_rule_row_prints_its_expected_line_and_no_secret_value(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        inputs = [row[0] for row in RULES] + list(YAML[:2]) + [YAML[2]]
        secrets = [value for row in RULES for value in row[2]] + YAML[3]
        result['checks'] = []
        checks = []
        template = {'name': 'x', 'logs': 'check-1-oracle', 'process': {'exit_code': 0, 'cleanup_confirmed': True},
                    'scorer': {'status': 'completed', 'task_status': 'pass'}}
        for row in RULES:
            check = json.loads(json.dumps(template))
            check['name'] = 'y' * 280 + ' ' + row[0]
            checks.append(check)
        result['checks'] = checks
        result_path.write_text(json.dumps(result))
        agent = self.run_dir / 'agent-1-dev' / 'final.txt'
        agent.write_text('\n'.join(inputs + ['x' * 1985 + ' ' + row[0] for row in RULES]))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        lines = markdown.split('\n')
        for row in RULES:
            self.assertIn(row[1], lines, f'expected line for {row[0]!r}')
        self.assertIn(YAML[0], lines)
        self.assertIn(R, lines)
        self.assertIn(YAML[2], lines)
        lowered = markdown.lower()
        leaked = [value for value in secrets if value.lower() in lowered]
        self.assertEqual(leaked, [], 'values left in the report')
        for row in RULES:
            if row[1] != row[0]:
                self.assertNotIn(row[0], lines, f'the input line itself is still printed: {row[0]!r}')


if __name__ == '__main__':
    unittest.main()
