"""`report`: a Markdown account of a sealed run, checked against the sealed records.

Runs are real sealed records of the suite with a synthetic agent stage (tests/test_run_changes.py). Some are
changed afterwards to carry hostile text in every place a report could show. No Docker, model or network; every
test runs with an environment of its own: HOME, the XDG directories and the secret store in a temporary place, and no
XDG_ or PI_LAB_ variable of the caller."""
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
from run_report import span

SECRET = 'SECRETPASS'
KEY = 'sk-LEAKKEY123456789'
ADDRESS = '10.9.8.7'
HOST = 'modelserver.lan'
IPV6 = 'fd00::1'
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


def sections(markdown):
    """The text under each level-two heading, with fenced blocks kept whole."""
    found, title, fence = {}, None, None
    for line in markdown.split('\n'):
        match = FENCE.match(line)
        if fence is None and match:
            fence = match.group(1)
        elif fence is not None and line.strip() == fence:
            fence = None
        elif fence is None and line.startswith('## '):
            title = line[3:]
            found[title] = []
            continue
        if title is not None:
            found[title].append(line)
    return {key: '\n'.join(lines) for key, lines in found.items()}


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
        self.environment = {**{key: value for key, value in os.environ.items() if not key.startswith(('XDG_', 'PI_LAB_'))},
                            'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.home / 'config'),
                            'XDG_STATE_HOME': str(self.home / 'state'), 'XDG_CACHE_HOME': str(self.home / 'cache'),
                            'PI_LAB_SECRETS_DIR': str(self.home / 'secrets'), 'PYTHONDONTWRITEBYTECODE': '1'}
        patcher = mock.patch.dict(os.environ, self.environment, clear=True)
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
        self.assertEqual({bare(row[0]): bare(row[1]) for row in path_rows},
                         {'edit.txt': 'modified', 'gone.txt': 'deleted', 'new/added.txt': 'added', 'tool.sh': 'mode only'})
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

    def hostile_run(self):
        """A sealed run with hostile values in every place a report could show them: the endpoint (user information, a
        host name, an IPv6 literal), agent, check and file names, image, verdict, scope, and the agent's text."""
        self.make()
        url = f'http://user:{SECRET}@{HOST}:8443/v1'
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['endpoint']['model'] = f'/srv/gpuuser/models/model-{KEY}-@someone.gguf'
        result['endpoint']['routes']['base_url']['url'] = url
        result['endpoint']['routes']['host_base_url']['url'] = f'http://[{IPV6}]:8000/v1'
        result['agents'][0]['name'] = f'dev [link](https://{ADDRESS}/x) @{HOST}'
        result['checks'][0]['name'] = f'oracle|`<img src=x onerror=1>`\x1b[31m {IPV6}'
        result['image']['reference'] = f'registry.example:5000/team/img:1.2@sha256:abc'
        result['verdict']['reason'] = 'completed\u202e <b>x</b>'
        result['scope'] = f'Only checks; key {KEY}; under {self.home}/x and {self.top}/y; {ADDRESS}:8000'
        result['host'] = {'native_platform': 'linux/arm64 <b>', 'selected_platform': 'linux/arm64'}
        result_path.write_text(json.dumps(result))
        changes_path = self.run_dir / 'changes.json'
        changes = json.loads(changes_path.read_text())
        renames = {'edit.txt': 'x|pipe`tick<img src=x>@someone.txt', 'gone.txt': f'{HOST.upper()}-[{IPV6}]:8000.txt',
                   'new/added.txt': 'new/[link](evil.example)@someone.md', 'tool.sh': 'n' * 3000 + '.sh'}
        changes_path.write_text(json.dumps({renames.get(name, name): value for name, value in changes.items()}))
        agent_text = [f'Reviewer note: see {url} and https://user:{SECRET}@host.example/x',
                      f'Authorization: Bearer {KEY}', f'password={SECRET}', f'{self.home}/private/notes.txt',
                      f'{self.top}/elsewhere/file', '/srv/archive/private/file', '/workspace/src/app.py',
                      '/workspace', '/workspace-old/x', '/opt/pi-control/segments/x.json', '/tmp/leftover',
                      f'connect {HOST}:8443, {ADDRESS}:8000, [{IPV6}]:8000, {HOST.upper()}, 10.1.2.3 and 127.0.0.1:9000',
                      'colour \x1b[31mred\x07 bell', '\u202eright to left', '`ticks` and | pipes', '<img src="x">',
                      '[link](evil.example)', '@someone', 'x' * 5000]
        agent_text += [f'row {number}' for number in range(260)]
        agent_text[250] = f'line 250 holds {KEY}'
        (self.run_dir / result['agents'][0]['logs'] / 'final.txt').write_text('\n'.join(agent_text))
        return result

    FORBIDDEN = ('/srv/gpuuser', SECRET, KEY, ADDRESS, '10.1.2.3', IPV6, HOST, 'user:', 'https://', 'http://', 'registry.example',
                 '\x1b', '\x07', '\u202e', 'n' * 301)

    def test_the_default_report_holds_no_credential_host_or_home_path_and_none_of_the_agents_text(self):
        # Which fields of the records hold text that an agent wrote? The final text of each stage, and the names of the
        # files it changed (changes.json). Nothing else is chosen by the agent: stage and check names come from the
        # plan, everything else is written by the runner. The final text is not read at all without --agent-text.
        self.hostile_run()
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        self.assertEqual(self.err, '')
        self.assert_structure(markdown)
        lowered = markdown.lower()
        for forbidden in (*self.FORBIDDEN, str(self.home), str(self.top), 'row 1', 'line 250', 'Reviewer note', 'private/notes',
                          '/srv/archive', '/opt/pi-control', '/tmp/leftover'):
            self.assertNotIn(forbidden.lower(), lowered, f'{forbidden!r} is in the default report')
        self.assertIn('team/img:1.2@sha256:abc', markdown)  # the image without its registry host
        self.assertIn('x|pipe', markdown.replace('\\|', '|'))
        self.assertIn('The text of the agents is left out of this report; `--agent-text` adds it. It is in `agent-1-dev/final.txt`.',
                      markdown)

    def test_with_agent_text_the_filtered_text_comes_with_a_warning_on_stdout_and_on_stderr(self):
        self.hostile_run()
        code, markdown = self.render('--agent-text')
        self.assertEqual(code, 0, self.err)
        self.assertEqual(self.err.strip(), run_report.FILTER_SENTENCE)
        agents = sections(markdown)['What the agents wrote']
        self.assertTrue(agents.lstrip().startswith(run_report.FILTER_SENTENCE), agents[:200])
        self.assert_structure(markdown)
        lowered = markdown.lower()
        for forbidden in (*self.FORBIDDEN, str(self.home), str(self.top), 'row 259', 'line 250', '/srv/archive',
                          '/opt/pi-control', '/tmp/leftover'):
            self.assertNotIn(forbidden.lower(), lowered, f'{forbidden!r} leaked into the report')
        # Loopback and the host alias of the containers may stay; a path under /workspace is shown relative.
        self.assertNotIn('/workspace', agents)
        self.assertIn('127.0.0.1:9000', markdown)
        self.assertIn('src/app.py', markdown)
        self.assertIn('row 100', markdown)
        self.assertNotIn('row 200', markdown)
        target = self.top / 'out.md'
        code, out = self.render('--agent-text', '--output', str(target))
        self.assertEqual((code, self.err.strip()), (0, run_report.FILTER_SENTENCE))

    def test_names_are_shown_whole_and_distinct_and_only_keys_and_places_go_from_them(self):
        self.make()
        changes_path = self.run_dir / 'changes.json'
        entry = next(iter(json.loads(changes_path.read_text()).values()))
        names = ['app/[id]/page.tsx', 'app/[id]/layout.tsx', 'app/(auth)/login/page.tsx', 'app/@modal/(.)photo/[id]/page.tsx',
                 'a b&c$d@e#f%g.txt', 'and/or 1/2.txt', 'src/auth.py', 'long/' + 'n' * 400 + 'a', 'long/' + 'n' * 400 + 'b',
                 f'API_KEY={SECRET}.txt', 'ghp_' + 'A' * 36 + '.txt', f'{HOST}.txt', 'p\u200bq.txt', 'p\u200cq.txt']
        changes_path.write_text(json.dumps({name: entry for name in names}))
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['endpoint']['routes']['base_url']['url'] = f'http://{HOST}:8443/v1'
        result['changes'].update(added=len(names), modified=0, deleted=0, mode_only=0, type_changed=0)
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        rows = [bare(row[0]) for row in next(rows for rows in tables(markdown) if rows[0][0] == 'Path')[1:]]
        self.assertEqual(len(rows), len(names))
        self.assertEqual(len(set(rows)), len(names), 'two names became the same row')
        for name in names[:7]:
            self.assertIn(name, rows)
        self.assertEqual([row for row in rows if 'API_KEY' in row], ['API_KEY=<credential removed>'])
        self.assertNotIn(SECRET, markdown)
        self.assertNotIn('ghp_' + 'A' * 36, markdown)
        self.assertNotIn(HOST, markdown)
        self.assertIn('p\\u200bq.txt', markdown)  # an invisible character is written out, not dropped

    def changed_names(self, names, endpoint=f'http://{HOST}:8443/v1'):
        """A sealed run whose changes.json holds these names and whose endpoint is `endpoint`; the rows of its path table."""
        self.make()
        changes_path = self.run_dir / 'changes.json'
        entry = next(iter(json.loads(changes_path.read_text()).values()))
        changes_path.write_text(json.dumps({name: entry for name in names}))
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['endpoint']['routes']['base_url']['url'] = endpoint
        result['changes'].update(added=len(names), modified=0, deleted=0, mode_only=0, type_changed=0)
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        return [bare(row[0]) for row in next(rows for rows in tables(markdown) if rows[0][0] == 'Path')[1:]], markdown

    def test_a_key_or_an_address_behind_an_underscore_goes_from_a_name_and_a_host_of_one_word_goes_only_as_an_address(self):
        token = 'ghp_' + 'B' * 36
        names = [f'dump_{token}.txt', f'backup_sk-ant-{"c" * 20}.txt', 'x_AKIA' + 'D' * 16 + '.txt', 'user_192.168.1.5_x.txt',
                 'src/ollama_client.py', 'src/ollama_server.py', 'src/[token=uuid]/+page.svelte', 'src/[token=uuid2]/+layout.svelte']
        rows, markdown = self.changed_names(names, 'http://ollama:11434/v1')
        self.assertEqual(sorted(rows), sorted(['dump_<credential removed>.txt', 'backup_<credential removed>.txt', 'x_<credential removed>.txt',
                                               'user_<address removed>_x.txt', 'src/ollama_client.py', 'src/ollama_server.py',
                                               'src/[token=<credential removed>]/+page.svelte', 'src/[token=<credential removed>]/+layout.svelte']))
        self.assertNotIn(token, markdown)
        self.assertNotIn('192.168.1.5', markdown)

    def test_two_names_that_would_become_the_same_row_get_a_number(self):
        rows, _ = self.changed_names(['a/API_KEY=one.txt', 'a/API_KEY=two.txt', 'a/API_KEY=three.txt', 'b.txt'])
        self.assertEqual(sorted(rows), sorted(['a/API_KEY=<credential removed>', 'a/API_KEY=<credential removed> #2',
                                               'a/API_KEY=<credential removed> #3', 'b.txt']))

    def test_invisible_characters_are_written_out_of_a_name_also_when_something_else_is_removed(self):
        rows, _ = self.changed_names(['p\u200bq API_KEY=abc.txt', 'p\u200cq API_KEY=abc.txt'])
        self.assertEqual(sorted(rows), ['p\\u200bq API_KEY=<credential removed>', 'p\\u200cq API_KEY=<credential removed>'])

    def test_the_model_id_that_is_a_path_shows_its_last_part_everywhere_and_the_field_says_so(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        original = result_path.read_text()
        for model, shown in (('/srv/gpuuser/models/Qwen3.gguf', 'Qwen3.gguf'), ('/opt/alice/lmstudio/models/x.gguf', 'x.gguf'),
                             ('~/models/y.gguf', 'y.gguf'), ('C:\\Users\\bob\\models\\z.gguf', 'z.gguf'),
                             ('file:///srv/u/m.gguf', 'm.gguf')):
            with self.subTest(model=model):
                result = json.loads(original)
                result['endpoint']['model'] = model
                result_path.write_text(json.dumps(result))
                code, markdown = self.render()
                self.assertEqual(code, 0, self.err)
                self.assertEqual(markdown.count(f'`{shown}` (file name only)'), 2, markdown)  # the stage table and the environment
                for left in ('/srv/', '/opt/', 'C:', 'models/', 'alice', 'gpuuser'):
                    self.assertNotIn(left, markdown)
                self.assertIn('(2 path)', markdown)  # the id is shown twice
        result = json.loads(original)
        result['endpoint']['model'] = 'org/model-7b'
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(markdown.count('`org/model-7b`'), 2)
        self.assertNotIn('file name only', markdown)

    def test_the_count_includes_the_registry_host_and_user_information_of_the_image_and_only_what_is_shown_of_the_text(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['image']['reference'] = f'bob:{SECRET}@registry.example:5000/team/img:1@sha256:abc'
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertIn('Removed from what this report shows: 2 passages (1 address, 1 credential).', markdown)
        self.assertIn('`team/img:1@sha256:abc`', markdown)
        (self.run_dir / result['agents'][0]['logs'] / 'final.txt').write_text(
            '\n'.join(f'password={SECRET}{number}' for number in range(500)) + '\n' + 'x' * 1990 + f' password={SECRET}9 and 10.1.2.3 ' + 'y' * 100)
        code, markdown = self.render('--agent-text')
        self.assertIn('Removed from what this report shows: 202 passages (1 address, 201 credential).', markdown)  # 200 lines, the image, a cut line

    def test_a_removal_behind_a_cut_line_is_not_counted_and_one_before_the_cut_is(self):
        self.make()
        logs = json.loads((self.run_dir / 'result.json').read_text())['agents'][0]['logs']
        (self.run_dir / logs / 'final.txt').write_text(f'password={SECRET}1 ' + 'x' * 2100 + f' password={SECRET}2 and 10.1.2.3')
        code, markdown = self.render('--agent-text')
        self.assertIn('Removed from what this report shows: 1 passage (1 credential).', markdown)
        self.assertIn('[line cut:', markdown)

    def test_a_secret_that_is_a_plain_file_name_is_said_to_stay_visible(self):
        self.make()
        code, markdown = self.render()
        self.assertIn('A secret used as a file name stays visible.', markdown)
        contract = (ROOT / 'references' / 'EVALUATION-CONTRACT.md').read_text()
        self.assertIn('a secret that is itself a file name', contract)

    def test_what_was_cut_says_how_much_was_left_out(self):
        self.make()
        logs = json.loads((self.run_dir / 'result.json').read_text())['agents'][0]['logs']
        final = self.run_dir / logs / 'final.txt'
        # 260 lines: the first 200 are quoted, the rest is named by its path; a line of 5000 characters is cut at 2000.
        final.write_text('\n'.join(['z' * 5000] + [f'row {number}' for number in range(259)]))
        code, markdown = self.render('--agent-text')
        self.assertEqual(code, 0, self.err)
        self.assertIn('Only the first 200 of the 260 lines read are quoted; the rest is in `agent-1-dev/final.txt`.', markdown)
        self.assertIn('z' * 2000 + ' [line cut: 3000 more characters]', markdown)
        self.assertIn('row 198', markdown)
        self.assertNotIn('row 199', markdown)
        # More than the limit: the rest is counted, not read.
        with mock.patch.object(run_report, 'TEXT_LIMIT', 1000):
            final.write_text('a' * 1000 + 'b' * 234)
            code, markdown = self.render('--agent-text')
        self.assertIn('The text was cut at 1000 bytes: 234 bytes of it were not read.', markdown)
        self.assertNotIn('b' * 5, markdown)
        final.write_text('a' * (run_report.TEXT_LIMIT + 7))
        with mock.patch.object(run_report, 'TEXT_LIMIT', run_report.TEXT_LIMIT):
            self.assertEqual(run_report.size_text(run_report.TEXT_LIMIT), '16 MiB')

    def test_the_last_section_of_the_default_report_is_short_and_says_nothing_of_the_filter(self):
        self.make()
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        section = sections(markdown)['What this report leaves out']
        bullets = [line for line in section.split('\n') if line.startswith('- ')]
        self.assertLessEqual(len(bullets), 5)
        self.assertEqual([line for line in bullets if len(line) > 215], [])
        self.assertIn('The whole description is in `EVALUATION-CONTRACT.md`.', section)
        for word in ('filtered', 'pattern', 'Not recognised', 'password', 'curl', 'second pass', 'netrc'):
            self.assertNotIn(word, section, word)
        code, with_text = self.render('--agent-text')
        long_section = sections(with_text)['What this report leaves out']
        for text in ('filtered by patterns', 'Not recognised in that text', 'second pass', 'The whole description is in'):
            self.assertIn(text, long_section)

    def test_the_notes_count_what_was_removed_also_when_nothing_was(self):
        self.make()
        code, markdown = self.render()
        self.assertIn('Removed from what this report shows: 0 passages.', markdown)
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['scope'] = f'key {KEY} at {ADDRESS}'
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertIn('Removed from what this report shows: 2 passages (1 address, 1 credential).', markdown)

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

    def test_stages_and_checks_show_termination_and_stage_access(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['agents'][0]['process']['termination_reason'] = 'completed'
        result['checks'][0]['process']['termination_reason'] = 'cleanup_error'
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        stage = next(rows for rows in tables(markdown) if rows[0][0] == 'Stage')
        self.assertEqual(stage[0][9], 'Termination')
        self.assertEqual(bare(stage[1][9]), 'completed')
        self.assertEqual(bare(stage[0][3]), 'Access')
        self.assertEqual(bare(stage[1][3]), 'rw')
        check = next(rows for rows in tables(markdown) if rows[0][0] == 'Check')
        self.assertEqual(check[0][4], 'Termination')
        self.assertEqual(bare(check[1][4]), 'cleanup_error')
        self.assertNotIn('none per stage', markdown)

    def test_reviewer_sentence_heads_every_agent_text_and_no_reviewer_section_is_left(self):
        self.make()
        code, markdown = self.render('--agent-text')
        self.assertEqual(code, 0, self.err)
        found = sections(markdown)
        self.assertNotIn('Reviewer findings', found)
        agents = found['What the agents wrote']
        self.assertIn("Reviewer findings are the reviewer agent's text; they are not parsed into approval. "
                      "The sealed record does not mark a reviewer; the access of each stage is shown.", agents)
        self.assertIn('synthetic', agents)

    def test_access_is_unknown_when_the_plan_does_not_match_the_sealed_result(self):
        self.make()
        plan_path = self.run_dir / 'plan.json'
        plan = json.loads(plan_path.read_text())
        plan['agents'][0]['access'] = 'ro'
        plan_path.write_text(json.dumps(plan))
        code, markdown = self.render('--agent-text')
        self.assertEqual(code, 0, self.err)
        stage = next(rows for rows in tables(markdown) if rows[0][0] == 'Stage')
        self.assertEqual(stage[1][3], 'unknown')
        self.assertIn('Access in the sealed plan: unknown.', sections(markdown)['What the agents wrote'])

    def test_a_run_without_a_change_summary_shows_its_files_and_unknown_counts(self):
        # The shape of a run that has changes.json but no `changes`, verdict, usage, host or network in result.json.
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        for key in ('changes', 'verdict', 'usage_summary', 'host', 'network'):
            result.pop(key)
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        self.assertNotIn('No change was recorded', markdown)
        changed = next(rows for rows in tables(markdown) if rows[0][0] == 'Path')
        self.assertEqual(sorted(bare(row[0]) for row in changed[1:]),
                         sorted(json.loads((self.run_dir / 'changes.json').read_text())))
        self.assertIn('Recorded counts: unknown', markdown)
        self.assertIn('Omitted paths: unknown', markdown)
        outcome = next(rows for rows in tables(markdown) if rows[0][0] == 'Field')
        self.assertEqual([row[1] for row in outcome if row[0] == 'Verdict'], ['unknown'])
        self.assertEqual([row[1] for row in outcome if row[0] == 'Workspace'], [span('isolated-copy')])

    def test_stdout_that_is_not_utf8_does_not_fail(self):
        self.make()
        changes_path = self.run_dir / 'changes.json'
        changes = json.loads(changes_path.read_text())
        changes['résumé 日本.txt'] = changes.pop('edit.txt')
        changes_path.write_text(json.dumps(changes))
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'ascii'}
        done = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), 'report', '--run', str(self.run_dir)],
                              env=env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('résumé 日本.txt'.encode('utf-8'), done.stdout)
        self.assertEqual(done.stderr, b'')

    def test_a_fence_longer_than_any_backtick_run_in_the_text_keeps_the_text_inside(self):
        self.make()
        agent = self.run_dir / 'agent-1-dev' / 'final.txt'
        agent.write_text('before\n```python\ncode\n````\n`````\nafter')
        code, markdown = self.render('--agent-text')
        self.assertEqual(code, 0, self.err)
        self.assertIn('\n``````\nbefore\n```python\ncode\n````\n`````\nafter\n``````\n', markdown)
        self.assertIn('## What this report leaves out', markdown)

    def test_the_home_directory_is_shown_as_tilde_and_its_files_stay_readable(self):
        self.make()
        agent = self.run_dir / 'agent-1-dev' / 'final.txt'
        agent.write_text(f'notes in {self.home}/notes/x.txt and {self.home}')
        code, markdown = self.render('--agent-text')
        self.assertEqual(code, 0, self.err)
        self.assertIn('~/notes/x.txt', markdown)
        self.assertNotIn(str(self.home), markdown)

    def test_an_assisted_run_shows_its_assistance_in_the_outcome(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['status'] = 'RECOVERED'
        result['assistance'] = {'status': 'assisted', 'intervention_ids': ['intervention-1']}
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        outcome = next(rows for rows in tables(markdown) if rows[0][0] == 'Field')
        self.assertEqual([row[1] for row in outcome if row[0] == 'Assistance'], [span('assisted')])
        self.assertEqual([row[1] for row in outcome if row[0] == 'Interventions'], [span('1')])

    def test_stage_lists_that_are_not_lists_are_refused_with_nothing_written(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        original = result_path.read_text()
        for key, value in (('agents', 5), ('checks', {'name': 'x'}), ('agents', ['not a record'])):
            with self.subTest(key=key, value=value):
                result = json.loads(original)
                result[key] = value
                result_path.write_text(json.dumps(result))
                code, out = self.render()
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(self.err.startswith('BLOCKED [change-record-invalid]'), self.err)

    def test_a_name_or_a_log_that_is_no_text_is_refused_and_damaged_routes_do_not_end_in_an_internal_error(self):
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

    def test_a_stage_that_only_the_usage_summary_names_is_a_row_too(self):
        self.make()
        result_path = self.run_dir / 'result.json'
        result = json.loads(result_path.read_text())
        result['usage_summary']['stages'].append({'stage': 'setup-1-deps', 'kind': 'setup', 'turns': 0})
        result_path.write_text(json.dumps(result))
        code, markdown = self.render()
        self.assertEqual(code, 0, self.err)
        rows = next(rows for rows in tables(markdown) if rows[0][0] == 'Stage')[1:]
        self.assertEqual([bare(row[0]) for row in rows], ['dev', 'setup-1-deps'])
        self.assertEqual([row[2] for row in rows][1], 'not applicable')

    def test_escaping_keeps_markup_and_pipes_inside_the_cell(self):
        for text in ('plain', 'a|b', 'tick`s', '`', '<img src=x>', '[link](x)', '@someone', 'trail\\', ''):
            cell = run_report.span(text)
            self.assertEqual(len(split_row(f'| {cell} |')), 1, cell)
            self.assertEqual(bare(cell).replace('\\|', '|'), text or '(empty)', cell)


if __name__ == '__main__':
    unittest.main()
