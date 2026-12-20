"""`report`: a Markdown account of a sealed run, checked against the sealed records.

Runs are real sealed records of the suite with a synthetic agent stage (tests/test_run_changes.py). Some are
changed afterwards to carry hostile text in every place a report could show. No Docker, model or network; every
test sets HOME, the XDG directories and the secret store to a temporary place."""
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
import run_report
from test_run_changes import Base

SECRET = 'SECRETPASS'
KEY = 'sk-LEAKKEY123456789'
ADDRESS = '10.9.8.7'
FENCE = re.compile(r'^(`{3,})')


def split_row(line):
    """The cells of one Markdown table row. A pipe is a separator unless a backslash escapes it."""
    body = line.strip()
    if not (body.startswith('|') and body.endswith('|')):
        raise AssertionError(f'not a table row: {line!r}')
    cells, current, index, body = [], [], 0, body[1:-1]
    while index < len(body):
        char = body[index]
        if char == '\\' and index + 1 < len(body):
            current.append(body[index:index + 2])
            index += 2
            continue
        if char == '|':
            cells.append(''.join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    cells.append(''.join(current).strip())
    return cells


def prose_and_tables(markdown):
    """Split the report into fenced blocks and the lines outside them, as (kind, lines) pairs."""
    blocks, lines, fence = [], [], None
    for line in markdown.split('\n'):
        match = FENCE.match(line)
        if fence is None and match:
            blocks.append(('prose', lines))
            lines, fence = [], match.group(1)
            continue
        if fence is not None:
            if line.strip() == fence:
                blocks.append(('fence', lines))
                lines, fence = [], None
            else:
                lines.append(line)
            continue
        lines.append(line)
    if fence is not None:
        raise AssertionError('a fenced block is not closed')
    blocks.append(('prose', lines))
    return blocks


def tables(markdown):
    """Every table of the prose, as its rows of cells (the separator line is left out)."""
    found = []
    for kind, lines in prose_and_tables(markdown):
        if kind != 'prose':
            continue
        rows = []
        for line in lines + ['']:
            if line.startswith('|'):
                if not re.fullmatch(r'\|(\s*:?-+:?\s*\|)+', line):
                    rows.append(split_row(line))
            elif rows:
                found.append(rows)
                rows = []
    return found


def bare(cell):
    """A cell's text without its code-span delimiters."""
    match = re.fullmatch(r'(`+) (.*) \1|(`+)(.*)\3', cell)
    if match is None:
        return cell
    return match.group(2) if match.group(1) else match.group(4)


class ReportTests(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix='report-home-')).resolve()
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

    def stages_and_checks(self):
        result = json.loads((self.run_dir / 'result.json').read_text())
        changes = json.loads((self.run_dir / 'changes.json').read_text())
        return result, changes

    def assert_structure(self, markdown):
        for block in tables(markdown):
            width = len(block[0])
            for row in block:
                self.assertEqual(len(row), width, row)
        for kind, lines in prose_and_tables(markdown):
            if kind != 'prose':
                continue
            for line in lines:
                prose = re.sub(r'(`+).*?\1', '', line)
                for mark in ('<', '>', '@', '[', ']', '`'):
                    self.assertNotIn(mark, prose, f'{mark!r} outside code in {line!r}')

    def test_passing_and_failing_reports_list_every_stage_check_and_path(self):
        # Every stage and check of result.json, and every path of changes.json, is one row of the report.
        self.make()
        result, changes = self.stages_and_checks()
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        self.assertTrue(markdown.startswith(f'# Run report: `{result["status"]}`, exit code `{result["exit_code"]}`\n'),
                        markdown[:200])
        self.assert_structure(markdown)
        found = tables(markdown)
        stage_rows = next(rows for rows in found if rows[0][0] == 'Stage')[1:]
        check_rows = next(rows for rows in found if rows[0][0] == 'Check')[1:]
        path_rows = next(rows for rows in found if rows[0][0] == 'Path')[1:]
        self.assertEqual([bare(row[0]) for row in stage_rows], [agent['name'] for agent in result['agents']])
        self.assertEqual([bare(row[0]) for row in check_rows], [check['name'] for check in result['checks']])
        self.assertEqual(sorted(bare(row[0]) for row in path_rows), sorted(changes))
        self.assertEqual(len(path_rows), result['changes']['added'] + result['changes']['modified']
                         + result['changes']['deleted'] + result['changes']['mode_only'])
        self.assertIn(result['endpoint']['model'], markdown)

    def test_failing_run_is_reported_with_its_status_and_failed_check(self):
        self.make(check_exit=1)
        result, _ = self.stages_and_checks()
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        self.assertNotEqual(result['status'], 'PASS')
        self.assertTrue(markdown.startswith(f'# Run report: `{result["status"]}`'), markdown[:200])
        self.assert_structure(markdown)
        check_rows = next(rows for rows in tables(markdown) if rows[0][0] == 'Check')[1:]
        self.assertEqual([bare(row[0]) for row in check_rows], ['oracle'])
        self.assertIn('fail', check_rows[0][1])

    def test_no_credential_path_or_address_in_a_hostile_fixture(self):
        # Hostile values in every place a report could show them: endpoint, agent and check names, file names,
        # image, verdict, scope, the agent's text and the plan. None may reach the report.
        self.make()
        url = f'http://user:{SECRET}@{ADDRESS}:8000/v1'
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['endpoint']['model'] = f'model-{KEY}-@someone'
        for route in result['endpoint']['routes'].values():
            route['url'] = url
        result['agents'][0]['name'] = f'dev [link](https://{ADDRESS}/x) @someone'
        result['checks'][0]['name'] = f'oracle|`<img src=x onerror=1>`\x1b[31m'
        result['image']['reference'] = f'https://user:{SECRET}@registry.example/img'
        result['verdict']['reason'] = 'completed\u202e <b>x</b>'
        result['scope'] = f'Only checks; key {KEY}; under {self.home}/x and {self.top}/y'
        result['host'] = {'native_platform': 'linux/arm64 <b>', 'selected_platform': 'linux/arm64'}
        result_path.write_text(json.dumps(result))
        plan_path = self.run_dir / 'plan.json'
        plan = json.loads(plan_path.read_text())
        plan['checks'][0]['argv'] = ['sh', '-c', f'curl {url} --header "Authorization: Bearer {KEY}"']
        plan_path.write_text(json.dumps(plan))
        changes_path = self.run_dir / 'changes.json'
        changes = json.loads(changes_path.read_text())
        renames = {'edit.txt': 'x|pipe`tick<img src=x>@someone.txt', 'gone.txt': 'a\nnewline\x1b.txt',
                   'new/added.txt': 'new/[link](evil.example)@someone.md', 'tool.sh': 'n' * 3010 + '.sh'}
        changes_path.write_text(json.dumps({renames.get(name, name): value for name, value in changes.items()}))
        agent_text = [f'Reviewer note: see {url} and https://user:{SECRET}@host.example/x',
                      f'Authorization: Bearer {KEY}', f'password={SECRET}', f'{self.home}/private/notes.txt',
                      f'{self.top}/elsewhere/file', '/Users/example/private/file', 'colour \x1b[31mred\x07 bell',
                      '\u202eright to left', '`ticks` and | pipes', '<img src="x">', '[link](evil.example)', '@someone',
                      'x' * 5000]
        agent_text += [f'row {number}' for number in range(260)]
        agent_text[250] = f'line 250 holds {KEY}'
        (self.run_dir / result['agents'][0]['logs'] / 'final.txt').write_text('\n'.join(agent_text))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        self.assert_structure(markdown)
        # Markup from the agent may appear, but only inside code spans and fences; assert_structure checks that.
        for forbidden in (SECRET, KEY, ADDRESS, 'user:', 'https://', 'http://', str(self.home), str(self.top),
                          '/Users/example', '\x1b', '\x07', '\u202e', 'n' * 301, 'row 259', 'line 250',
                          'registry.example'):
            self.assertNotIn(forbidden, markdown, f'{forbidden!r} leaked into the report')
        self.assertIn('row 100', markdown)
        self.assertNotIn('row 200', markdown)
        self.assertIn('x|pipe', markdown.replace('\\|', '|'))

    def test_unsealed_or_damaged_runs_are_refused_and_write_nothing(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['sealed'] = False
        result_path.write_text(json.dumps(result))
        code, out = self.render()
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(self.err.startswith('BLOCKED [run-not-sealed]'), self.err)
        result['sealed'] = True
        result_path.write_text(json.dumps(result))
        (self.run_dir / 'changes.json').write_text('{not json')
        code, out = self.render()
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(self.err.startswith('BLOCKED [change-record-invalid]'), self.err)
        result_path.unlink()
        code, out = self.render()
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(self.err.startswith('BLOCKED [run-not-sealed]'), self.err)

    def test_output_is_a_new_file_and_never_overwritten(self):
        self.make()
        target = self.top / 'report.md'
        code, out = self.render('--output', str(target))
        self.assertEqual((code, out), (0, f'Wrote {target}\n'))
        written = target.read_text()
        self.assertTrue(written.startswith('# Run report'))
        target.write_text('keep me\n')
        code, out = self.render('--output', str(target))
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(self.err.startswith('BLOCKED [output-exists]'), self.err)
        self.assertEqual(target.read_text(), 'keep me\n')
        inside = self.run_dir / 'report.md'
        code, out = self.render('--output', str(inside))
        self.assertEqual(code, 2)
        self.assertTrue(self.err.startswith('BLOCKED [output-invalid]'), self.err)
        self.assertFalse(inside.exists())

    def test_command_line_prints_markdown_and_nothing_else_on_stdout(self):
        self.make()
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
        done = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), 'report', '--run', str(self.run_dir)],
                              env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith('# Run report'), done.stdout[:200])
        self.assertEqual(done.stderr, '')
        self.assertNotIn(str(self.top), done.stdout)

    def test_escaping_keeps_markup_and_pipes_inside_the_cell(self):
        for text in ('plain', 'a|b', 'tick`s', '`', '<img src=x>', '[link](x)', '@someone', 'trail\\', ''):
            cell = run_report.span(text)
            self.assertEqual(len(split_row(f'| {cell} |')), 1, cell)
            self.assertEqual(bare(cell).replace('\\|', '|'), text or '(empty)', cell)


if __name__ == '__main__':
    unittest.main()
