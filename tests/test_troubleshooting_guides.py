"""The troubleshooting, glossary and cleanup pages: the generated table, the glossary entries, the locations, the commands
and the full-removal steps run against a fixture state."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / 'skill'
PI_LAB = SKILL / 'scripts/pi_lab.py'
sys.path.insert(0, str(SKILL / 'scripts'))
sys.path.insert(0, str(REPO / 'tests'))
import reasons  # noqa: E402
import runs_fixture  # noqa: E402

_spec = importlib.util.spec_from_file_location('render_reasons', REPO / 'tools/render_reasons.py')
render_reasons = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render_reasons)

PAGES = ('TROUBLESHOOTING.md', 'GLOSSARY.md', 'CLEANUP.md')
GROUPS = {'env', 'secrets', 'runs', 'defaults'}
GENERATED = re.compile(r'<!-- BEGIN GENERATED: reason-codes -->\n(.*?)<!-- END GENERATED: reason-codes -->', re.S)
SPAN = re.compile(r'`([^`\n]+)`')
PI_LAB_MENTION = re.compile(r'pi_lab\.py"?\s+')
SEGMENT_END = re.compile(r'`|\||;|&&')
OPTION = re.compile(r'(?<![\w-])--[a-z][a-z-]*')


def read(name):
    return (SKILL / 'references' / name).read_text(encoding='utf-8')


def top_level_commands():
    """The command names the parser lists under its positional arguments, as `pi_lab.py --help` prints them."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    text = subprocess.run([sys.executable, '-B', str(PI_LAB), '--help'],
                          env=env, capture_output=True, text=True, timeout=60).stdout
    section = text.split('positional arguments:', 1)[1].split('options:', 1)[0]
    return set(re.findall(r'^    ([a-z][a-z-]*)\s', section, re.M)) | GROUPS


def units(text):
    """The units of a page, in order, as (generated, text). A fenced line, a heading or a table row is a unit of its
    own; a list item and the paragraph lines after it form one unit, so a span or a command that breaks over a line
    is read whole. The generated table is marked, because its remedies are read from reasons.py."""
    out, para, fenced, generated = [], [], False, False

    def flush():
        if para:
            out.append((generated, ' '.join(para)))
            para.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('<!-- BEGIN GENERATED'):
            flush()
            generated = True
        elif stripped.startswith('<!-- END GENERATED'):
            flush()
            generated = False
        elif stripped.startswith('```'):
            flush()
            fenced = not fenced
        elif fenced:
            out.append((generated, line))
        elif not stripped:
            flush()
        elif stripped.startswith(('#', '|')):
            flush()
            out.append((generated, stripped))
        elif stripped.startswith('- ') or re.match(r'\d+\. ', stripped):
            flush()
            para.append(stripped)
        else:
            para.append(stripped)
    flush()
    return out


def command(tokens, known):
    """(path, options) of a command written with these words, or (None, set()) when the first word is no command."""
    tokens = [t.strip('.,:;()"\'') for t in tokens]
    if not tokens or tokens[0] not in known:
        return None, set()
    path = (tokens[0],)
    if tokens[0] in GROUPS and len(tokens) > 1 and re.fullmatch(r'[a-z][a-z-]*', tokens[1]):
        path = (tokens[0], tokens[1])
    return path, {t for t in tokens if re.fullmatch(r'--[a-z][a-z-]*', t)}


def events(text, known):
    """Where the commands of one unit are: (start, end, path, options), in order. A command is `pi_lab.py ...` up to
    the next code-span end, pipe, semicolon or `&&`, or a code span whose first word is a command."""
    found = []
    for match in PI_LAB_MENTION.finditer(text):
        end = SEGMENT_END.search(text, match.end())
        end = end.start() if end else len(text)
        path, options = command(text[match.end():end].split(), known)
        found.append((match.start(), end, path, options))
    for match in SPAN.finditer(text):
        path, options = command(match.group(1).split(), known)
        found.append((match.start(), match.end(), path, options))
    return sorted(found, key=lambda event: event[0])


def scan(known):
    """Every command of the three pages, and every option named outside a command of its own, with the command that
    owns it: the nearest command of its paragraph before it, else the first one after it."""
    commands, standalone, problems = [], [], []
    for page in PAGES:
        for generated, text in units(read(page)):
            found = events(text, known)
            owned = [(start, end, path) for start, end, path, _ in found if path is not None]
            for _, _, path, options in found:
                if path is not None:
                    commands.append((path, options))
            if generated:
                continue  # its remedies are checked through reasons.py and the generator test
            for match in OPTION.finditer(text):
                if any(start <= match.start() < end for start, end, _ in owned):
                    continue  # already read as an option of its command
                before = [path for start, _, path in owned if start < match.start()]
                after = [path for start, _, path in owned if start > match.start()]
                owner = before[-1] if before else (after[0] if after else None)
                if owner is None:
                    problems.append(f'{page}: {match.group(0)} names no command in its paragraph: {text[:90]}')
                else:
                    standalone.append((owner, match.group(0), page))
    return commands, standalone, problems


class GeneratedTableTests(unittest.TestCase):
    page = read('TROUBLESHOOTING.md')

    def test_every_reason_code_is_in_the_page_with_its_meaning_and_remedy(self):
        block = GENERATED.search(self.page)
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
            sentences = [s for s in re.split(r'(?<=[.])\s+(?=[A-Z*])', body) if s.strip()]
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


def clean_environment(home):
    env = dict(os.environ, HOME=home, XDG_STATE_HOME=os.path.join(home, 's'),
               XDG_CONFIG_HOME=os.path.join(home, 'c'), XDG_CACHE_HOME=os.path.join(home, 'k'),
               PYTHONDONTWRITEBYTECODE='1')
    for var in ('PI_LAB_STATE_DIR', 'PI_LAB_CONFIG_DIR', 'PI_LAB_CATALOG_DIR', 'PI_LAB_SECRETS_DIR',
                'PI_LAB_SESSION', 'PI_LAB_CONFIG', 'PI_LAB_RESULTS_DIR', 'PI_LAB_LOCK_FILE'):
        env.pop(var, None)
    return env


class PageCommandTests(unittest.TestCase):
    """Every pi_lab.py command of the three pages exists and takes each option its page gives it, read from the page
    text (prose, spans, fenced lines and paragraphs broken over lines) and checked with --help."""

    def test_every_command_and_option_exists_where_the_page_names_it(self):
        with tempfile.TemporaryDirectory() as home:
            env = clean_environment(home)
            known = top_level_commands()
            commands, standalone, problems = scan(known)
            self.assertEqual(problems, [], 'an option is named where no command of its paragraph takes it')
            self.assertGreaterEqual(len({path for path, _ in commands}), 30)
            wanted = {}
            for path, options in commands:
                wanted.setdefault(path, set()).update(options)
            for owner, option, _ in standalone:
                wanted.setdefault(owner, set()).add(option)
            for path, options in sorted(wanted.items()):
                result = subprocess.run([sys.executable, '-B', str(PI_LAB), *path, '--help'],
                                        env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, ' '.join(path) + ': ' + result.stderr[-300:])
                for option in options:
                    self.assertIn(option, result.stdout, ' '.join(path) + ' ' + option)

    def test_the_scan_reads_a_command_broken_over_a_line_and_an_option_alone(self):
        known = top_level_commands()
        text = 'Run `runs prune --keep 0\n--yes` and then add `--lock-wait-seconds 300` to `run`.'
        ((generated, joined),) = units(text)
        self.assertFalse(generated)
        found = events(joined, known)
        self.assertEqual(found[0][2], ('runs', 'prune'))
        self.assertEqual(found[0][3], {'--keep', '--yes'})
        self.assertEqual(found[-1][2], ('run',))


class UninstallOrderTests(unittest.TestCase):
    """The full-removal steps of the cleanup page, run in order against a fixture state in a temporary HOME and XDG.
    Each command exits as the page says and removes what the page says. Docker steps (leftovers, cleanup and
    docker image rm) need a daemon and are not run here; the run fixture makes its runs without Docker or a model."""

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, '-B', str(PI_LAB), *args], env=self.env, input=stdin,
                              capture_output=True, text=True, timeout=180)

    def test_the_steps_run_in_order_and_remove_what_the_page_says(self):
        top = runs_fixture.isolate(self)
        self.env = clean_environment(str(top / 'home'))
        self.env.update(HOME=str(top / 'home'), XDG_CONFIG_HOME=str(top / 'home/config'))
        # the state directory follows HOME, not XDG_STATE_HOME; the configuration directory follows XDG_CONFIG_HOME
        state = top / 'home/.local/state/pi-agent-test-env'
        config = top / 'home/config/pi-agent-test-env'
        results = state / 'runs'
        store = runs_fixture.Store(top, results=str(results.relative_to(top)))
        store.lease = state / 'operation.lock'  # the default lease, as a first `run` creates it
        old = store.make(age_days=3)
        new = store.make(age_days=1)
        store.latest(new.name)
        self.assertTrue(old.is_dir() and new.is_dir())

        secret = config / 'secrets/PI_API_KEY'
        endpoint = config / 'environment/endpoint.json'
        meta = config / 'environment/environment.json'
        defaults = config / 'environment/defaults.json'
        session = state / 'sessions/uninstall-test.json'
        registry = state / 'operation.lock.registry'

        done = self.cli('secrets', 'set', 'PI_API_KEY', '--stdin', stdin='invented-test-key-0001\n')
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertTrue(secret.is_file())
        done = self.cli('env', 'save', '--base-url', 'http://host.docker.internal:9/v1', '--host-base-url', 'http://127.0.0.1:9/v1',
                        '--model', 'fixture-model',
                        '--context-window', '8192', '--max-tokens', '1024', '--no-verify')
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        done = self.cli('env', 'confirm', '--session', 'uninstall-test')
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertTrue(endpoint.is_file() and meta.is_file() and session.is_file())
        defaults.write_text('{"schema": 1, "image": "pi-agent-tests:core-1.5.2"}\n')

        # the rule is required: a bare prune is refused and removes nothing
        bare = self.cli('runs', 'prune')
        self.assertEqual(bare.returncode, 2, bare.stdout)
        self.assertTrue(old.is_dir())

        listed = self.cli('runs', 'list', '--format', 'json')
        self.assertEqual(listed.returncode, 0, listed.stderr + listed.stdout)
        listing = self.cli('runs', 'prune', '--keep', '0', '--format', 'json')
        self.assertEqual(listing.returncode, 0, listing.stderr + listing.stdout)
        selected = [row['id'] for row in json.loads(listing.stdout)['selected']]
        self.assertEqual(selected, [old.name])
        self.assertTrue(old.is_dir(), 'listing without --yes removes nothing')

        removed = self.cli('runs', 'prune', '--keep', '0', '--yes', '--format', 'json')
        self.assertEqual(removed.returncode, 0, removed.stderr + removed.stdout)
        self.assertFalse(old.exists())
        self.assertTrue(new.is_dir(), 'the run that latest names stays')

        cleared = self.cli('env', 'clear')
        self.assertEqual(cleared.returncode, 0, cleared.stderr + cleared.stdout)
        self.assertFalse(endpoint.exists() or meta.exists())
        self.assertTrue(defaults.is_file(), 'env clear leaves defaults.json')
        self.assertTrue(session.is_file(), 'env clear without --session leaves the session record')

        status = self.cli('secrets', 'status')
        self.assertEqual(status.returncode, 0, status.stderr + status.stdout)
        cleared = self.cli('secrets', 'clear', 'PI_API_KEY')
        self.assertEqual(cleared.returncode, 0, cleared.stderr + cleared.stdout)
        self.assertFalse(secret.exists())

        had_registry = registry.exists()
        dry = self.cli('registry-compact', '--dry-run')
        self.assertEqual(dry.returncode, 0, dry.stderr + dry.stdout)
        self.assertEqual(registry.exists(), had_registry, 'no step deletes the registry')

        os.remove(defaults)  # the page says: remove defaults.json by hand
        self.assertFalse(defaults.exists())


class IntegrationTests(unittest.TestCase):
    def test_the_skill_points_to_the_three_pages(self):
        skill = (SKILL / 'SKILL.md').read_text(encoding='utf-8')
        for page in PAGES:
            self.assertIn('references/' + page, skill, page)


if __name__ == '__main__':
    unittest.main()
