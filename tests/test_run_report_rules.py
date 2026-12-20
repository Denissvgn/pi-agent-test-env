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
