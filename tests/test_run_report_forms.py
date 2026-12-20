"""`report`: every form of a credential, an address and a path that agent text may carry, through the real command.

Each form is written into a sealed fixture run in five places: a line of the agent text, the same line in upper case,
a line whose form is split by the cut at 2000 characters, a check name whose form is split by the cut at 300
characters, and a file name where the form has no slash. One report is rendered; every value must be absent from it
and every text that the rule must keep must be present, word for word. No Docker, model or network."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab
from test_run_changes import Base

NAMES = ('UNSLOTH_API_KEY', 'MY_TOKEN', 'AWS_SECRET_ACCESS_KEY', 'apiKey', 'x-api-key', '_password', '__password__',
         'SESSION_ID', 'JWT', 'BEARER', 'SECRETKEY', 'PRIVATEKEY', 'passwd')
# Each entry: (template, how many values it carries). {N} is a name, {v} a fresh value.
ASSIGN = ('{N}={v}', '{N}: {v}', '"{N}": "{v} tailword"', "'{N}': '{v} tailword'", '--{N} {v}', '--{N}={v}',
          'export {N}="{v} tailword"', '{N} = {v}', 'Error: {N}={v}', 'note: {N}: {v}', 'user=bob&{N}={v}',
          'user=bob;{N}={v}', 'env: {{{N}: {v}}}', '{N}\uff1a{v}', '{N}\uff1d{v}')
AUTH = ('Authorization: Basic {v}', 'Authorization: Token {v} tailword', 'Authorization: Bearer {v}',
        'authorization = Digest {v} tailword', 'Basic {v}', 'Bearer {v}')
HOSTS = ('build.modelserver.lan', 'MODELSERVER.LAN:8443', 'modelserver.lan.corp', 'api.build.modelserver.lan:9000',
         '10.9.8.7:8000', '010.009.008.007:8000', '10.009.008.007', '[fd00::1]:8000', 'fd00::1', 'FD00:0::1',
         '::ffff:10.9.8.7', '::ffff:a09:807', '[::ffff:10.9.8.7]:8000', '::FFFF:0A09:0807',
         '8.8.4.4:8000', '::ffff:8.8.4.4', '[::FFFF:0808:0404]:8000', 'a.b.c.d.e.f.modelserver.lan', 'x.modelserver.lan:443',
         '1.2.3.4.5.modelserver.lan', 'xmodelserver.lan', 'bob:{v}@modelserver.lan', 'bob:{v}@10.9.8.7:8000')
PATHS = ('>/srv/pa-1/x.txt', '</srv/pa-2/x.txt', '=/srv/pa-3/x.txt', '(/srv/pa-4/x.txt)', '"/srv/pa-5/x.txt"',
         "'/srv/pa-6/x.txt'", '`/srv/pa-7/x.txt`', ':/srv/pa-8/x.txt', ' /srv/pa-9/x.txt', '/srv/my pa-10 dir/x.txt',
         '~pa11/.ssh/id_rsa', '[/srv/pa-12/x.txt]')
# Text that must come out word for word.
STAYS = ('127.0.0.1:9000', '::1', 'host.docker.internal:8080', 'and/or', 'a/b', '1/2', '</div>', '<br/>',
         '~/mine/notes.txt')
# Sentences whose expected text differs from the input: a strong name (Password) followed by a colon takes the next
# word, as the rule says: when in doubt the value goes. A sentence that loses one word is accepted.
PROSE_CHANGED = {'Password policy: minimum 12 characters.': 'Password policy: <credential removed> 12 characters.'}
PROSE = (
    'max_tokens: 4096', 'the token count is 12', 'key: value pairs are listed below', 'tokenizer=x and model=y',
    'The file lists one key per line.', 'Set the timeout to 900 seconds.', 'max_total_tokens: 500000',
    'maximum tokens: 4096', 'keys: 3 items', 'See and/or and 1/2 for details.', 'The ratio is 3/4 of the total.',
    'HTML tags such as </div> and <br/> stay.', 'Password policy: minimum 12 characters.',
    '| Key | Value |', '| PASS | 12 |', '**PASS:** 12', '`max_tokens`: `4096`', 'the `token` count is 12',
    'Use --verbose to print more.', 'The api_key_env field names a variable.', 'counts: tokens=12',
    'Run the check again after the fix.', 'Lines 10 to 20 changed.', 'Output went to stdout and stderr.',
    'The secretary is in room 4.',
)


def forms():
    """(text, values): the text of one form and every value it must not leave in the report."""
    items, number = [], 0

    def fresh():
        nonlocal number
        number += 1
        return f'tok{number:03d}zz9'
    for name in NAMES:
        for template in ASSIGN:
            value = fresh()
            text = template.format(N=name, v=value)
            items.append((text, [value] + (['tailword'] if 'tailword' in text else [])))
    for template in AUTH:
        value = fresh()
        text = template.format(v=value)
        items.append((text, [value] + (['tailword'] if 'tailword' in text else [])))
    for host in HOSTS:
        # The endpoint's names and addresses, in any spelling, must leave no trace.
        value = fresh()
        items.append((f'connect {host.format(v=value)} now',
                      [host.lower().split('{')[0], '10.9.8.7', 'fd00::1', '8.8.4.4', 'modelserver.lan', value]
                      + [label for label in (host.format(v=value).lower().split('modelserver.lan')[0],) if len(label) >= 4]))
    for path in PATHS:
        marker = re.search(r'pa-?\d+', path).group(0)
        items.append((path, [marker] + (['id_rsa'] if 'id_rsa' in path else [])))
    return items


class FormTests(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix='report-forms-home-')).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)
        environment = {'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.home / 'config'),
                       'XDG_STATE_HOME': str(self.home / 'state'), 'XDG_CACHE_HOME': str(self.home / 'cache'),
                       'PI_LAB_SECRETS_DIR': str(self.home / 'secrets')}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def render(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.cli(['report', '--run', str(self.run_dir), *extra])
        self.err = err.getvalue()
        return code, out.getvalue()

    def fixture(self):
        """A sealed run whose agent text, check names and file names carry every form."""
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['endpoint']['routes']['base_url']['url'] = 'http://modelserver.lan:8443/v1'
        result['endpoint']['routes']['host_base_url']['url'] = 'http://[::ffff:8.8.4.4]:8000/v1'
        items = forms()
        values, lines = [], list(PROSE) + list(STAYS)
        for text, expected in items:
            values += expected
            lines += [text, text.upper(), 'x' * 1985 + ' ' + text]
        self.values = values
        template = result['checks'][0]
        checks = []
        for text, _ in items:
            check = json.loads(json.dumps(template))
            check['name'] = 'y' * 280 + ' ' + text
            checks.append(check)
        result['checks'] = checks
        names = [text for text, _ in items if '/' not in text]
        changes_path = self.run_dir / 'changes.json'
        changes = {f'{text}': {'before': None, 'after': '0644:' + '1' * 64} for text in names}
        changes_path.write_text(json.dumps(changes))
        result['changes'].update(added=len(changes), modified=0, deleted=0, mode_only=0, type_changed=0)
        result['changes']['omitted'] = []
        result_path.write_text(json.dumps(result))
        agent = self.run_dir / result['agents'][0]['logs'] / 'final.txt'
        agent.write_text('\n'.join(lines))

    def test_every_form_is_removed_and_every_kept_text_stays(self):
        self.fixture()
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        lowered = markdown.lower()
        leaked = [value for value in self.values if value.lower() in lowered]
        self.assertEqual(leaked, [], 'values left in the report')
        kept = [text for text in STAYS if text not in markdown]
        self.assertEqual(kept, [], 'text that must stay was changed')
        changed = [text for text in PROSE if PROSE_CHANGED.get(text, text) not in markdown]
        self.assertEqual(changed, [], 'ordinary prose was changed')
        self.assertIn('x' * 300, markdown)

    def test_sixteen_mebibytes_of_filler_is_cut_with_the_bytes_left_out_and_is_quick(self):
        # The timing of the worst filler is written down in the report of the task; the bound here is loose.
        import time
        import run_report
        self.make()
        logs = json.loads((self.run_dir / 'result.json').read_text())['agents'][0]['logs']
        for filler in ('a=', 'password ', ' ', ':@'):
            with self.subTest(filler=filler):
                size = run_report.TEXT_LIMIT + 1000
                (self.run_dir / logs / 'final.txt').write_text((filler * (size // len(filler) + 1))[:size])
                started = time.monotonic()
                code, markdown = self.render()
                elapsed = time.monotonic() - started
                self.assertEqual(code, 0, self.err)
                self.assertIn('The text was cut at 16 MiB: 1000 bytes of it were not read.', markdown)
                self.assertLess(elapsed, 60, f'{filler!r} took {elapsed:.1f} s')


if __name__ == '__main__':
    unittest.main()
