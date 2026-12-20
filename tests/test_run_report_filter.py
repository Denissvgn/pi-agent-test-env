"""`report`: the order of the filter's steps, the three rules a mutation test showed unguarded, `--no-agent-text`, and the
damaged records that the command refuses.

One test for each rule that no other table row owns: a private-key block, user information in front of host names and
addresses (also without a scheme), every subdomain of the endpoint host, a second pass over the filter's own output,
the list of invisible characters against unicodedata, the end of an unquoted value, and the option that leaves out
what the agents wrote. Every test sets HOME, XDG and the secret store to a temporary place. No Docker, model or
network."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab
import run_report
from test_run_changes import Base

R = '<credential removed>'
A = '<address removed>'


class FilterTests(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix='report-filter-home-')).resolve()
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

    def run_with(self, agent_text, urls=('http://modelserver.lan:8443/v1', 'http://[::ffff:10.9.8.7]:8000/v1')):
        """A sealed run whose model server is `urls` and whose agent wrote `agent_text`; the Markdown of its report."""
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['endpoint']['routes']['base_url']['url'], result['endpoint']['routes']['host_base_url']['url'] = urls
        result_path.write_text(json.dumps(result))
        (self.run_dir / result['agents'][0]['logs'] / 'final.txt').write_text(agent_text)
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        return markdown

    def report(self):
        self.make()
        result = json.loads((self.run_dir / 'result.json').read_text())
        result['endpoint']['routes']['base_url']['url'] = 'http://modelserver.lan:8443/v1'
        result['endpoint']['routes']['host_base_url']['url'] = 'http://[::ffff:10.9.8.7]:8000/v1'
        return run_report.Report(lab, self.run_dir, result, None, None)

    def test_a_private_key_block_is_removed_whole_whatever_stands_in_it(self):
        text = '\n'.join(['before', '-----BEGIN OPENSSH PRIVATE KEY-----', 'b3BlbnNzaC1rZXktdjEAAAAA', 'PASSWORD=insidepem99',
                          'zzbody99', '-----END OPENSSH PRIVATE KEY-----', 'after',
                          '-----BEGIN PGP PRIVATE KEY BLOCK-----', 'pgpbody77'])
        markdown = self.run_with(text)
        for left in ('b3BlbnNzaC1rZXktdjEAAAAA', 'insidepem99', 'zzbody99', 'pgpbody77', 'BEGIN OPENSSH', 'END OPENSSH'):
            self.assertNotIn(left, markdown)
        self.assertIn('\nbefore\n', markdown)
        self.assertIn('\nafter\n', markdown)

    def test_user_information_goes_before_hosts_and_addresses_are_replaced(self):
        # With no scheme, and with the endpoint's own host or a private address behind the @, the secret must still go:
        # the host rules run after this one and would hide where the user information ends.
        forms = {'bob:hunterX9@modelserver.lan': f'{R}@{A}', 'bob:hunterX9@10.9.8.7': f'{R}@{A}',
                 'bob:hunterX9@10.1.1.1:8000': f'{R}@{A}:8000', 'bob:hunterX9@[fd00::1]:8000': f'{R}@[{A}]:8000',
                 'redis://:hunterX9@cache.example:6379': f'redis://{R}@cache.example:6379',
                 'bob:p@hunterX9@host.example': f'{R}@host.example', 'bob:hunterX9@public.example': f'{R}@public.example'}
        markdown = self.run_with('\n'.join(forms))
        for text, expected in forms.items():
            self.assertIn(f'\n{expected}\n', markdown, text)
        self.assertNotIn('hunterX9', markdown)

    def test_every_subdomain_of_the_endpoint_host_goes_with_any_number_of_labels(self):
        # The whole name goes, every label in front of it and the word characters glued to it; nothing of it is left.
        forms = {'modelserver.lan': A, 'build.modelserver.lan': A, 'a.b.c.d.e.f.g.modelserver.lan': A,
                 'xmodelserver.lan': A, 'MODELSERVER.LAN:8443': A + ':8443', 'api-1.eu_west.Modelserver.Lan/v1': A + '<path removed>',
                 'modelserver.lanX': A, 'x.modelserver.lan.': A + '.'}
        markdown = self.run_with('\n'.join(f'connect {form} now' for form in forms))
        for form, expected in forms.items():
            self.assertIn(f'\nconnect {expected} now\n', markdown, form)

    def test_the_filter_applied_to_its_own_output_changes_nothing(self):
        report = self.report()
        text = '\n'.join([
            'Error: password=hunter2 and token: abcdefgh1 and API_KEY="a b" tail', 'Authorization: Bearer abc123def456',
            'bob:hunterX9@modelserver.lan:8000 and https://u:p@x.example/a?b=c', 'ssh bob@10.1.1.1 -p 22',
            '-----BEGIN PRIVATE KEY-----\nbody\n-----END PRIVATE KEY-----', '/srv/private/file and ~bob/.ssh/id_rsa',
            f'{self.home}/notes.txt and /workspace/src/app.py', '<credential removed> <path removed> <address removed>',
            'password=<credential removed>', 'password: |\n  hunter2', '<b>Password:</b> hunter2', 'passwd hunter2',
            'sk-abcdefghijk and ghp_' + 'A' * 36, 'x == y, a => b, 1/2 and/or </div>', 'fd00::1: refused. 10.9.8.7.',
            '\x1b[31mred\x1b[0m pass\u200bword=hunter2 \uff50assword\uff1ahunter2',
            '::/srv/xsecret;\u200b"tok1zz9\\value@PASS\r\nPASSWORD'])
        once = report.scrub(text)
        self.assertEqual(report.scrub(once), once)
        self.assertNotIn('hunter', once)
        # A reader's own placeholders are only text; they are kept, not read as a name or a value.
        self.assertIn('<credential removed> <path removed> <address removed>', once)

    def test_the_invisible_list_covers_every_format_and_control_character(self):
        if unicodedata.unidata_version > '16.0.0':
            self.skipTest('the list was written for Unicode 16: add the new format characters of this interpreter')
        missed = []
        for code in range(0x110000):
            char = chr(code)
            if unicodedata.category(char) in ('Cf', 'Cc') and char not in '\t\n':
                if run_report.normalise(f'a{char}b') not in ('ab', 'a\nb', 'a b'):
                    missed.append(f'U+{code:04X}')
        self.assertEqual(missed, [])

    def test_the_end_of_an_unquoted_value(self):
        report = self.report()
        rows = {
            'password=ab;cd1': f'password={R}', 'password=ab,cd1 tail': f'password={R} tail',
            'password=ab&x=1': f'password={R}&x=1', 'password=ab;x=1': f'password={R};x=1',
            'password=ab|cd1': f'password={R}', '(password=ab12)': f'(password={R})', '[password=ab12].': f'[password={R}].',
            '{password: ab12}': f'{{password: {R}}}', 'password=ab12</td>': f'password={R}</td>',
            'password="a b" tail': f'password={R} tail', "password='a \\' b' tail": f'password={R} tail',
            'password="open end': f'password={R}', 'password=(a, "b c")': f'password={R}', 'password=a\\ b tail': f'password={R} tail',
            'password=ab\nnext line': f'password={R}\nnext line', 'password=;': 'password=;', 'password=': 'password=',
        }
        for text, expected in rows.items():
            self.assertEqual(report.scrub(text), expected, text)

    def test_reading_one_value_or_one_line_does_not_read_the_rest_of_the_text(self):
        # A quarter of a mebibyte of a repeated form: linear work takes a fraction of a second; a rule that scans the rest of
        # the text for every value (or the whole line for every name) takes minutes, so the bound is loose.
        import time
        report = self.report()
        for filler in ('password=a;', 'password ', 'key=\'', 'a=', 'passwd 1 ', 'is '):
            with self.subTest(filler=filler):
                text = (filler * (262144 // len(filler) + 1))[:262144]
                started = time.monotonic()
                report.scrub(text)
                self.assertLess(time.monotonic() - started, 4, filler)

    def test_an_option_that_leaves_out_what_the_agents_wrote(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        (self.run_dir / result['agents'][0]['logs'] / 'final.txt').write_text('agent said hunter-sentinel-77 password=hunter2')
        changes_path = self.run_dir / 'changes.json'
        changes = json.loads(changes_path.read_text())
        changes['secret=hunter2.txt'] = changes.pop('edit.txt')
        changes_path.write_text(json.dumps(changes))
        code, full = self.render()
        self.assertEqual(code, 0, self.err)
        self.assertIn('hunter-sentinel-77', full)
        code, markdown = self.render('--no-agent-text')
        self.assertEqual(code, 0, self.err)
        self.assertNotIn('hunter-sentinel-77', markdown)
        self.assertNotIn('hunter2', markdown)
        self.assertIn('The text of the agents is left out of this report (--no-agent-text).', markdown)
        self.assertNotIn('The text below is filtered by patterns', markdown)
        self.assertIn('--no-agent-text: nothing the agents wrote', markdown)
        self.assertIn(f'secret={R}', markdown)  # a file name still goes through the filter
        target = self.top / 'out.md'
        code, out = self.render('--no-agent-text', '--output', str(target))
        self.assertEqual(code, 0, self.err)
        self.assertNotIn('hunter-sentinel-77', target.read_text())

    def test_a_name_or_a_log_that_is_no_text_is_refused_like_a_damaged_record(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        original = result_path.read_text()
        for key, field, value in (('agents', 'name', ['x']), ('agents', 'logs', {'a': 1}), ('checks', 'name', 5),
                                  ('checks', 'logs', ['x']), ('agents', 'name', None)):
            with self.subTest(key=key, field=field, value=value):
                result = json.loads(original)
                result[key][0][field] = value
                result_path.write_text(json.dumps(result))
                code, out = self.render()
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(self.err.startswith('BLOCKED [change-record-invalid]'), self.err)

    def test_damaged_endpoint_routes_and_usage_rows_do_not_end_in_an_internal_error(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        original = result_path.read_text()
        for path, value in ((('endpoint', 'routes'), 5), (('usage_summary', 'stages', 0, 'stage'), ['x']),
                            (('usage_summary', 'stages', 0, 'limits', 'effective'), None)):
            with self.subTest(path=path):
                result = json.loads(original)
                target = result
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                result_path.write_text(json.dumps(result))
                code, out = self.render()
                self.assertIn(code, (0, 2), self.err)
                self.assertNotIn('INTERNAL', self.err)


if __name__ == '__main__':
    unittest.main()
