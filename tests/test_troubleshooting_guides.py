"""The troubleshooting, glossary and cleanup pages: the generated table, the glossary entries, the locations and the commands."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / 'skill'
sys.path.insert(0, str(SKILL / 'scripts'))
import reasons  # noqa: E402

_spec = importlib.util.spec_from_file_location('render_reasons', REPO / 'tools/render_reasons.py')
render_reasons = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render_reasons)

PAGES = ('TROUBLESHOOTING.md', 'GLOSSARY.md', 'CLEANUP.md')
GROUPS = {'env', 'secrets', 'runs', 'defaults'}
COMMAND = re.compile(r'pi_lab\.py"?\s+([^`\n|]*)')


def read(name):
    return (SKILL / 'references' / name).read_text(encoding='utf-8')


def top_level_commands():
    """The command names the parser lists under its positional arguments, as `pi_lab.py --help` prints them."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    text = subprocess.run([sys.executable, '-B', str(SKILL / 'scripts/pi_lab.py'), '--help'],
                          env=env, capture_output=True, text=True, timeout=60).stdout
    section = text.split('positional arguments:', 1)[1].split('options:', 1)[0]
    return set(re.findall(r'^    ([a-z][a-z-]*)\s', section, re.M)) | GROUPS


def commands_of(text, known):
    """Each command of a page as (path, options). Written as `pi_lab.py ...` or as a bare command name at the start of
    an inline code span or fenced line; the segment ends at the first shell operator."""
    found = []
    segments = [m.group(1) for m in COMMAND.finditer(text)]
    segments += re.findall(r'`([^`\n]+)`', text)
    for segment in segments:
        segment = re.split(r'&&|;|\)|\s#', segment)[0]
        tokens = [t.strip('.,') for t in segment.split()]
        if not tokens or tokens[0] not in known:
            continue
        path = [tokens[0]]
        if tokens[0] in GROUPS and len(tokens) > 1 and re.fullmatch(r'[a-z][a-z-]*', tokens[1]):
            path.append(tokens[1])
        options = {t for t in tokens if re.fullmatch(r'--[a-z][a-z-]*', t)}
        found.append((tuple(path), options))
    return found


class GeneratedTableTests(unittest.TestCase):
    page = read('TROUBLESHOOTING.md')

    def test_every_reason_code_is_in_the_page_with_its_meaning_and_remedy(self):
        block = re.search(r'<!-- BEGIN GENERATED: reason-codes -->\n(.*?)<!-- END GENERATED: reason-codes -->', self.page, re.S)
        self.assertIsNotNone(block)
        rows = re.findall(r'^\| `([^`]+)` \| (\w+) \| (.*) \| (.*) \|$', block.group(1), re.M)
        self.assertEqual(sorted(code for code, *_ in rows), sorted(reasons.CODES))
        for code, kind, meaning, remedy in rows:
            self.assertEqual(kind, reasons.attribution(code))
            self.assertTrue(meaning and remedy, code)

    def test_the_generator_reproduces_the_page_exactly(self):
        self.assertEqual(render_reasons.render(self.page), self.page,
                         'run python3 tools/render_reasons.py and commit the page')

    def test_a_stale_table_is_detected_by_the_generator(self):
        stale = self.page.replace('| `apply-failed` |', '| `apply-failed-old` |', 1)
        self.assertNotEqual(render_reasons.render(stale), stale)
        self.assertEqual(render_reasons.render(stale), self.page)

    def test_a_page_without_its_markers_is_refused(self):
        with self.assertRaises(ValueError):
            render_reasons.render(self.page.replace('<!-- END GENERATED: reason-codes -->', ''))

    def test_the_generator_check_exits_zero_on_the_committed_page(self):
        self.assertEqual(render_reasons.main(['--check']), 0)


class GlossaryTests(unittest.TestCase):
    page = read('GLOSSARY.md')
    TERMS = ('admission', 'cell', 'cohort', 'environment', 'lease', 'native', 'oracle', 'profile',
             'qualification', 'receipt', 'segment', 'snapshot')

    def entries(self):
        """Each top-level entry as (term, text), its continuation lines included, its sub-bullets left out."""
        found = re.findall(r'^- \*\*([a-z ]+)\*\*: (.*?)(?=\n- |\n\n|\Z)', self.page, re.M | re.S)
        return [(term, re.split(r'\n  - ', body)[0]) for term, body in found]

    def test_each_listed_term_is_defined_exactly_once(self):
        names = [name for name, _ in self.entries()]
        for term in self.TERMS:
            self.assertEqual(names.count(term), 1, term)

    def test_each_entry_is_at_most_two_sentences(self):
        for name, body in self.entries():
            first_line_text = body
            sentences = [s for s in re.split(r'(?<=[.])\s+(?=[A-Z*])', first_line_text) if s.strip()]
            self.assertLessEqual(len(sentences), 2, name)

    def test_the_overloaded_words_give_each_meaning(self):
        for term, count in (('environment', 3), ('native', 3), ('profile', 3)):
            block = re.search(r'^- \*\*%s\*\*: .*?(?=^- \*\*|\Z)' % term, self.page, re.S | re.M)
            self.assertIsNotNone(block, term)
            meanings = re.findall(r'^  - \*([^*]+)\*', block.group(0), re.M)
            self.assertEqual(len(meanings), count, term)


class CleanupPageTests(unittest.TestCase):
    page = read('CLEANUP.md')

    def test_every_location_the_tool_creates_has_its_own_table_row(self):
        rows = [line for line in self.page.splitlines() if line.startswith('| `') or line.startswith('| Docker')
                or line.startswith('| Skill') or line.startswith('| Command')]
        for name in ('runs/', 'sessions/', 'operation.lock', 'operation.lock.registry', 'gateway/',
                     'environment/', 'secrets/', 'inference-catalog/', 'pi-agent-tests:core-1.5.2',
                     '~/.claude/skills/pi-agent-test-env', '.claude/commands/pi-agent-test-env.md'):
            self.assertTrue(any(name in row for row in rows), name)


class PageCommandTests(unittest.TestCase):
    """Every pi_lab.py command of the three pages exists and takes each option its page gives it (checked with --help)."""

    def test_every_command_exists_with_its_options(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home, XDG_STATE_HOME=os.path.join(home, 's'),
                       XDG_CONFIG_HOME=os.path.join(home, 'c'), XDG_CACHE_HOME=os.path.join(home, 'k'),
                       PYTHONDONTWRITEBYTECODE='1')
            for var in ('PI_LAB_STATE_DIR', 'PI_LAB_CONFIG_DIR', 'PI_LAB_CATALOG_DIR', 'PI_LAB_SECRETS_DIR',
                        'PI_LAB_SESSION', 'PI_LAB_CONFIG', 'PI_LAB_RESULTS_DIR', 'PI_LAB_LOCK_FILE'):
                env.pop(var, None)
            known = top_level_commands()
            wanted = {}
            for page in PAGES:
                for path, options in commands_of(read(page), known):
                    wanted.setdefault(path, set()).update(options)
            self.assertTrue(wanted)
            for path, options in sorted(wanted.items()):
                result = subprocess.run([sys.executable, '-B', str(SKILL / 'scripts/pi_lab.py'), *path, '--help'],
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, ' '.join(path) + ': ' + result.stderr[-300:])
                for option in options:
                    self.assertIn(option, result.stdout, ' '.join(path) + ' ' + option)


class IntegrationTests(unittest.TestCase):
    def test_the_skill_points_to_the_three_pages(self):
        skill = (SKILL / 'SKILL.md').read_text(encoding='utf-8')
        for page in PAGES:
            self.assertIn('references/' + page, skill, page)


if __name__ == '__main__':
    unittest.main()
