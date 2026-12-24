"""The automation page names what a program calls and reads, and says what to do for each value the code can produce.

The closed lists of references/AUTOMATION.md (verdict outcomes, attributions, phases, exit codes, stop reasons, document
types and their schema numbers) are compared with the code; every option of a command line on the page must be an
option of that command, and every reason code the page names must exist with the attribution the page states. Stop
reasons have no list in the code, so they are collected from the places that assign them: a stop reason that is
assigned in another form than these, and not listed on the page, is not caught. Offline: the command line is only
parsed, and nothing starts Docker, a model or the network.

The rules of the page are read by their words for an action (go on, stop, retry, change), for a negation and for an
order, not by their sentences. So a rule that says the opposite in other words ("abandon" for "stop", or a condition
turned around by "unless") is not caught, and a rewording without any of these words has to be added here.
What the runner does after a killed supervisor is in test_automation_fields.py, which reads step 3 from the page.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

REPOSITORY = Path(__file__).resolve().parents[1]
ROOT = REPOSITORY / 'skill'
PAGE_PATH = ROOT / 'references' / 'AUTOMATION.md'
for _path in (ROOT / 'scripts', ROOT / 'runtime'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import lab_env  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import resources  # noqa: E402

# Where the code assigns a stop reason (termination.reason) of a run, in the forms the runner uses.
REASON_FORMS = (
    r"termination_reason'\]\s*=\s*'([a-z_]+)'",
    r"termination_reason'\s*:\s*'([a-z_]+)'",
    r"termination_reason\s*=\s*'([a-z_]+)'",
    r"termination_reason'\s*,\s*'([a-z_]+)'",
    r"'termination'\s*:\s*\{\s*'reason'\s*:\s*'([a-z_]+)'",
    r"termination\.update\(\s*reason\s*=\s*'([a-z_]+)'",
    r"\.cause\(\s*'([a-z_]+)'",
)
# segments.py sets the three limit reasons with a plain `reason=` assignment.
FILE_REASON_FORMS = {'segments.py': (r"\breason='([a-z_]+)'",)}
# A trigger is the reason that was in place before a cleanup error or a cancellation, or controller_lost.
TRIGGER_FORM = r"trigger\s*=\s*'([a-z_]+)'"
TRIGGER_ONLY = {'controller_lost'}
# Stop reasons that the code sets through a variable or a conditional: only the literal check sees them.
LITERAL_ONLY = {'process_error', 'timeout', 'log_limit', 'oom', 'interrupted'}
# The reason codes that the page names, with the attribution the page states for each.
NAMED_REASONS = {
    'host-admission-busy': 'infrastructure', 'image-contract-violated': 'configuration',
    'network-mode-refused': 'configuration', 'run-not-passed': 'configuration',
    'confirmation-required': 'configuration', 'invalid-arguments': 'configuration',
    'egress-not-contained': 'infrastructure', 'endpoint-unreachable': 'endpoint',
    'unclassified': 'infrastructure',
}
# Personal paths, addresses and URLs that must not be on a public page.
FORBIDDEN = re.compile(r'/Users/|/home/|https?://|127\.0\.0\.1|localhost')


def read(path):
    return Path(path).read_text(encoding='utf-8')


def clean(cell):
    return cell.replace('`', '').strip()


def ticks(cell):
    return re.findall(r'`([^`]+)`', cell)


def tables(text):
    """Every table of the page as (header cells, body rows); separator rows are dropped."""
    found, block = [], []
    for line in text.splitlines() + ['']:
        if line.strip().startswith('|'):
            block.append(line.strip())
            continue
        if block:
            rows = [[cell.strip() for cell in row.strip('|').split('|')] for row in block]
            rows = [row for row in rows if not all(re.fullmatch(r':?-+:?', cell) for cell in row)]
            found.append((rows[0], rows[1:]))
            block = []
    return found


def table(text, first_header):
    """The body rows of the one table whose first header cell is `first_header`."""
    matches = [rows for header, rows in tables(text) if clean(header[0]) == first_header]
    assert len(matches) == 1, (first_header, len(matches))
    return matches[0]


def actions(cell):
    """What a cell tells a program to do: go on, stop, retry or change. What it says not to do does not count."""
    told = re.sub(r"\b(?:do not|don't|never)\b[^.;]*", ' ', cell.lower())
    words = {'go': r'\b(?:go on|continue)\b', 'stop': r'\bstop\b', 'retry': r'\b(?:retry|repeat|try again)\b',
             'change': r'\bchange\b'}
    return {name for name, pattern in words.items() if re.search(pattern, told)}


def clauses(text, ends='.;:'):
    """The text of a page without its line breaks, cut after each of `ends`."""
    return [part for part in re.split(f'(?<=[{ends}])\\s+', ' '.join(text.split())) if part]


def section(text, heading):
    """The text of one second-level section of the page."""
    return text.split(f'\n## {heading}\n', 1)[1].split('\n## ', 1)[0]


def command_options():
    """Each command of pi_lab.py as a tuple of words, with the option strings that its --help lists."""
    found = {}

    def walk(parser, words):
        found[words] = {option for action in parser._actions if action.help != argparse.SUPPRESS
                        for option in action.option_strings}
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    walk(child, (*words, name))

    walk(lab.parser(), ())
    return found


def command_of(words, commands):
    """The longest command that these words start with."""
    end = 0
    while end < len(words) and tuple(words[:end + 1]) in commands:
        end += 1
    return tuple(words[:end])


def command_lines(text):
    """Every line of a bash block of the page that calls pi_lab.py."""
    return [line for block in re.findall(r'```bash\n(.*?)```', text, re.DOTALL)
            for line in block.splitlines() if 'pi_lab.py' in line]


def command_words(line):
    """The words that follow pi_lab.py on a line, quotes removed as a shell would."""
    tokens = shlex.split(line)
    index = next(i for i, token in enumerate(tokens) if token.endswith('pi_lab.py'))
    return tokens[index + 1:]


def field(document, path):
    """The value at a dotted path of a document, None when the document has no such field."""
    value = document
    for part in path.split('.'):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def code_stop_reasons(scripts):
    """The stop reasons and the triggers that the scripts assign, by the forms above, and the file each came from."""
    reasons_found, triggers = {}, {}
    for path in sorted(scripts.glob('*.py')):
        text = read(path)
        for form in REASON_FORMS + FILE_REASON_FORMS.get(path.name, ()):
            for match in re.finditer(form, text):
                reasons_found.setdefault(match.group(1), path.name)
        for match in re.finditer(TRIGGER_FORM, text):
            triggers.setdefault(match.group(1), path.name)
    return reasons_found, triggers


class AutomationPage(unittest.TestCase):
    def setUp(self):
        self.text = read(PAGE_PATH)

    def test_every_table_has_as_many_cells_in_each_row_as_its_header(self):
        for header, rows in tables(self.text):
            for row in rows:
                self.assertEqual(len(row), len(header), row)

    def test_every_command_line_of_a_command_that_takes_an_image_passes_one(self):
        commands = command_options()
        checked = []
        for line in command_lines(self.text):
            words = command_words(line)
            if '--image' in commands[command_of(words, commands)]:
                checked.append(words[0])
                with self.subTest(line=line):
                    self.assertIn('--image', words)
        self.assertEqual(set(checked), set(lab.DOCUMENT_TYPES))

    def test_the_five_commands_name_the_document_and_schema_the_code_prints(self):
        rows = table(self.text, 'Command')
        self.assertEqual({clean(row[0]) for row in rows}, set(lab.DOCUMENT_TYPES))
        for row in rows:
            command = clean(row[0])
            document, schema = clean(row[1]), clean(row[2])
            self.assertEqual(document, lab.DOCUMENT_TYPES[command], command)
            expected = str(outcomes.initial()['schema']) if document == 'run_result' else '1'
            self.assertEqual(schema, expected, command)

    def test_the_verdict_outcomes_are_the_closed_list_with_their_attribution(self):
        rows = table(self.text, 'outcome')
        listed, attribution = set(), {}
        for row in rows:
            for name in ticks(row[0]):
                listed.add(name)
                attribution[name] = ticks(row[1])
        self.assertEqual(listed, set(outcomes.VERDICT_OUTCOMES))
        for name, shown in attribution.items():
            if name == 'blocked':
                self.assertTrue({'configuration', 'infrastructure'} <= set(shown), shown)
            else:
                self.assertEqual(shown, [outcomes.OUTCOME_ATTRIBUTION[name]], name)

    def test_the_decision_table_names_every_outcome_once_and_every_attribution(self):
        rows = table(self.text, 'Verdict outcome')
        named = [name for row in rows for name in ticks(row[0])]
        self.assertEqual(set(named), set(outcomes.VERDICT_OUTCOMES))
        repeated = sorted({name for name in named if named.count(name) > 1})
        self.assertEqual(repeated, [])
        for row in rows:
            self.assertTrue(clean(row[1]), row)

    def test_every_infrastructure_reason_is_in_exactly_one_of_the_two_lists(self):
        infrastructure = {reason.code for reason in reasons.TABLE if reason.attribution == reasons.INFRASTRUCTURE}
        passing = [name for row in table(self.text, 'Reasons that pass by themselves') for name in ticks(row[0])]
        person = [name for row in table(self.text, 'Group of reasons a person must fix') for name in ticks(row[1])]
        self.assertEqual(len(passing) + len(person), len(infrastructure))
        self.assertEqual(sorted(passing + person), sorted(infrastructure))
        for name in passing:
            self.assertIn(name, {'host-admission-busy', 'experiment-busy', 'project-busy', 'run-busy'})

    def test_the_preflight_reasons_are_the_codes_a_preflight_can_read_from_its_container(self):
        listed = [name for row in table(self.text, 'reason') for name in ticks(row[0])]
        self.assertEqual(sorted(listed), sorted(lab.PREFLIGHT_REASONS))
        # The row for any other reason tells what to do by attribution, and has nothing for `endpoint`.
        self.assertLessEqual({reason.code for reason in reasons.TABLE if reason.attribution == reasons.ENDPOINT}, set(listed))

    def test_a_stopped_agent_is_said_to_have_the_outcome_the_code_gives(self):
        record = outcomes.initial()  # stopped by an interrupt, and no session to continue it from
        record['infrastructure'].update(status='ready', phase='agents')
        record['invocation'].update(status='invalid', attempted_stages=1)
        record['termination'].update(reason='interrupted', process_exit_code=1)
        record['agents'] = [{'name': 'dev', 'logs': 'agent-1-dev', 'process': {
            'exit_code': 1, 'started': True, 'cleanup_confirmed': True, 'termination_reason': 'interrupted',
            'interrupts_applied': ['command'], 'recovery_error': 'ControlError', 'evidence': {'completion_verified': False}}}]
        record['status'], record['exit_code'] = outcomes.status(record)
        outcome = outcomes.verdict(record)['outcome']
        named = [part for part in clauses(self.text, '.') if 'stopped the agent' in part and 'continuation' in part]
        self.assertTrue(named)
        for part in named:
            self.assertIn(f'`{outcome}`', part)
            self.assertNotIn('infrastructure_fault', part)

    def test_the_rule_for_json_names_the_commands_of_a_run_that_take_the_format_option(self):
        rule = next(part for part in self.text.split('\n- ') if '`--format json`' in part)
        options = command_options()
        for command in ('diff', 'apply', 'report'):
            with self.subTest(command=command):
                self.assertEqual(f'`{command}`' in rule, '--format' in options[(command,)])

    def test_the_verdict_fields_list_the_attributions_phases_and_schema_of_the_code(self):
        fields = {clean(row[0]): row[1] for row in table(self.text, 'Field')}
        self.assertEqual(clean(fields['schema']), '1')
        self.assertEqual({name for name in ticks(fields['attribution'])}, set(outcomes.VERDICT_ATTRIBUTIONS))
        self.assertEqual(set(ticks(fields['phase'])) - {'null'}, set(outcomes.VERDICT_PHASES))

    def test_the_exit_codes_are_the_codes_the_help_of_the_runner_lists(self):
        listed = {int(clean(row[0])) for row in table(self.text, 'Code')}
        self.assertEqual(listed, {int(number) for number in re.findall(r'\d+', lab.EXIT_CODES_HELP)})
        self.assertEqual(lab.EXIT_NEEDS_SECRET, 3)
        self.assertLessEqual(set(lab_env.EXIT_CODES.values()), listed)

    def test_the_stop_reasons_are_the_ones_the_code_assigns(self):
        scripts = ROOT / 'scripts'
        listed = {name for row in table(self.text, 'termination.reason') for name in ticks(row[0])}
        assigned, triggers = code_stop_reasons(scripts)
        self.assertEqual(set(assigned) - listed, set(), 'assigned in the code, not on the page')
        self.assertEqual(listed - set(assigned) - LITERAL_ONLY, set(), 'on the page, not assigned in a known form')
        self.assertLessEqual(set(triggers) - listed, TRIGGER_ONLY, 'triggers assigned in the code, not named')
        for name in TRIGGER_ONLY:
            self.assertIn('`' + name + '`', self.text)

    def test_every_stop_reason_on_the_page_is_a_literal_of_the_code(self):
        source = '\n'.join(read(path) for path in (ROOT / 'scripts').glob('*.py'))
        for name in (name for row in table(self.text, 'termination.reason') for name in ticks(row[0])):
            with self.subTest(reason=name):
                self.assertRegex(source, r"['\"]" + re.escape(name) + r"['\"]")

    def test_every_command_line_of_the_page_is_parsed_by_the_real_parser(self):
        commands = command_options()
        parser = lab.parser()
        checked = 0
        for line in command_lines(self.text):
            words = command_words(line)
            with self.subTest(line=line):
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        parser.parse_args(words)
                except SystemExit as exc:
                    self.fail('the parser refuses the line: ' + str(exc))
                command = command_of(words, commands)
                self.assertTrue(command, line)
                for word in words[len(command):]:
                    if word.startswith('--'):
                        checked += 1
                        self.assertIn(word.split('=')[0], commands[command], line)
        self.assertGreater(checked, 20)

    def test_every_inline_command_of_the_page_is_parsed_by_the_real_parser_too(self):
        names = {name for words in command_options() if len(words) == 1 for name in words}
        parser = lab.parser()
        checked = []
        for code in re.findall(r'`([^`\n]+)`', self.text):
            words = code.split()
            # A bare command name or a help call is prose; a command with an option is a command line.
            if (not words or words[0] not in names or not any(word.startswith('--') and word != '--help' for word in words)):
                continue
            checked.append(code)
            with self.subTest(command=code):
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        parser.parse_args(words)
                except SystemExit:
                    self.fail('the parser refuses: ' + code)
        self.assertGreater(len(checked), 5)

    def test_every_option_the_page_names_exists_on_some_command(self):
        named = set(re.findall(r'(?<![\w-])(--[a-z][a-z0-9-]*)', self.text))
        known = set().union(*command_options().values())
        self.assertEqual(named - known, set())

    def test_every_reason_code_the_page_names_exists_with_the_attribution_the_page_states(self):
        for name, attribution in NAMED_REASONS.items():
            with self.subTest(reason=name):
                self.assertIn('`' + name + '`', self.text)
                self.assertIsNotNone(reasons.lookup(name))
                self.assertEqual(reasons.attribution(name), attribution)

    def test_a_program_goes_on_only_after_a_success_and_stops_where_the_code_gives_no_way_on(self):
        for row in table(self.text, 'Code'):
            code = int(clean(row[0]))
            if code not in (1, 2):  # there the document decides
                with self.subTest(exit_code=code):
                    self.assertEqual(actions(row[2]), {'go'} if code == 0 else {'stop'}, row[2])
        ends = {'DRY_RUN': {'retry'}, 'CLEANED': {'go'}, 'BLOCKED': {'retry', 'stop'}}
        rows = table(self.text, 'Exit code and document')
        statuses = [name for row in rows for name in re.findall(r'`([A-Z_]+)`', row[0])]
        self.assertEqual(sorted(statuses), sorted([*ends, 'INCOMPLETE', 'INTERRUPTED']))
        for row in rows:
            status = next(iter(re.findall(r'`([A-Z_]+)`', row[0])), None)
            with self.subTest(cleanup=status or clean(row[0])):
                self.assertEqual(actions(row[1]), ends.get(status, {'stop'}), row[1])

    def test_the_page_and_the_evaluation_contract_say_the_same_about_what_to_retry(self):
        contract = section(read(ROOT / 'references' / 'EVALUATION-CONTRACT.md'), 'Verdict for callers')
        said = next(rows for header, rows in tables(contract) if header == ['Attribution', 'Action'])
        said = {name: row[1] for row in said for name in ticks(row[0])}
        self.assertEqual(set(said), set(outcomes.VERDICT_ATTRIBUTIONS) - {'none'})
        for row in table(self.text, 'Verdict outcome'):
            for outcome in ticks(row[0]):
                attributions = ([outcomes.OUTCOME_ATTRIBUTION[outcome]] if outcome != 'blocked'
                                else ['configuration', 'infrastructure'])
                expected = set()
                for attribution in attributions:
                    if attribution == 'none':
                        expected.add('go')
                        continue
                    parts = clauses(said[attribution], ';')
                    general = [part for part in parts if not set(ticks(part)) & set(outcomes.VERDICT_OUTCOMES)]
                    own = [part for part in parts if outcome in ticks(part)]
                    expected |= actions(';'.join(own)) or actions(';'.join(general))
                with self.subTest(outcome=outcome):
                    self.assertEqual(actions(row[1]), expected, row[1])

    def test_every_range_of_an_option_is_the_one_the_code_enforces(self):
        def budget(name):
            return lambda value: lab.budget_overrides(argparse.Namespace(**{name: value}))

        def lease(value):
            with tempfile.TemporaryDirectory() as folder, resources.admission_lock(Path(folder) / 'lease', value):
                pass

        accepts = {'--max-turns': budget('max_turns'), '--max-total-tokens': budget('max_total_tokens'),
                   '--agent-timeout-seconds': budget('agent_timeout_seconds'), '--lock-wait-seconds': lease}
        ranges = re.findall(r'`(--[a-z-]+)[^`]*`[^`()|]*\((\d+) to (\d+)', ' '.join(self.text.split()))
        self.assertEqual({option for option, _, _ in ranges}, set(accepts))
        for option, low, high in ranges:
            for value, allowed in ((int(low), True), (int(high), True), (int(low) - 1, False), (int(high) + 1, False)):
                with self.subTest(option=option, value=value):
                    try:
                        accepts[option](value)
                        taken = True
                    except (lab.LabError, resources.AdmissionError):
                        taken = False
                    self.assertEqual(taken, allowed)

    def test_the_result_of_a_lost_run_is_read_before_any_cleanup_removes(self):
        steps = re.findall(r'(?ms)^\d\. (.*?)(?=^\d\. |^$)', section(self.text, 'After a killed supervisor'))
        reading = [step for step in steps if 'result.json' in step]
        self.assertTrue(reading)
        order = [part for part in clauses(reading[0]) if '`--yes`' in part]
        self.assertTrue(order, reading[0])
        for part in order:
            self.assertRegex(part.lower(), r'\b(?:before|first|until)\b')
            self.assertNotRegex(part.lower(), r'\bafter\b')

    def test_the_admission_of_cleanup_is_said_to_remove_what_dead_runs_left(self):
        named = [part for part in clauses(section(self.text, 'After a killed supervisor'))
                 if re.search(r'\b(?:dead|killed|lost|earlier|other) runs\b', part) and 'lease' in part
                 and re.search(r'\b(?:remov|clean)', part)]
        self.assertTrue(named)

    def test_the_verdict_that_cleanup_writes_is_not_to_be_acted_on(self):
        named = [part for part in clauses(section(self.text, 'After a killed supervisor'))
                 if '`verdict`' in part and '`cleanup`' in part]
        self.assertTrue(named)
        for part in named:
            self.assertRegex(part.lower(), r"\b(?:do not|don't|never|not|ignore|disregard)\b")

    def test_the_page_is_linked_from_the_reference_lists_of_the_skill_and_the_readme(self):
        for path in (ROOT / 'SKILL.md', REPOSITORY / 'README.md'):
            with self.subTest(path=path.name):
                self.assertIn('references/AUTOMATION.md', read(path))

    def test_the_page_names_no_host_address_or_personal_path(self):
        self.assertEqual(FORBIDDEN.findall(self.text), [])


ENDPOINT = {'base_url': 'http://model.invalid:8000/v1', 'model': 'test-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'TEST_AUTOMATION_API_KEY'}
PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
# The reason that a command without Docker reports, and the reason of a run that a missing run directory gives.
NO_DOCKER = 'docker-cli-missing'
DOCUMENT_KINDS = {'image_receipt', 'preflight_report', 'run_result', 'doctor_report', 'run_cleanup', 'run_leftovers'}


class FailingCommands(unittest.TestCase):
    """The commands of the page fail without Docker and no model, and name their reasons where the page says.

    The fixture has an empty PATH (so there is no docker), a temporary HOME and temporary results, and a made-up
    key that only the environment of the child carries. No model endpoint is contacted: doctor skips its probe."""

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name).resolve()
        for name in ('bin', 'home', 'results', 'project'):
            (cls.root / name).mkdir()
        (cls.root / 'project' / 'SPEC.md').write_text('specification')
        cls.files = {'endpoint': cls.root / 'endpoint.json', 'environment': cls.root / 'environment.json',
                     'plan': cls.root / 'plan.json'}
        cls.files['endpoint'].write_text(json.dumps(ENDPOINT))
        cls.files['environment'].write_text(json.dumps({'schema': 1, 'required_commands': [], 'probes': []}))
        cls.files['plan'].write_text(json.dumps(PLAN))
        cls.common = ['--endpoint', str(cls.files['endpoint']), '--environment', str(cls.files['environment']),
                      '--lock-file', str(cls.root / 'lease')]

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def cli(self, *arguments):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(('PI_', 'XDG_')) and key not in ('PATH', 'HOME', 'TMPDIR')}
        environment.update(PATH=str(self.root / 'bin'), HOME=str(self.root / 'home'), TMPDIR=str(self.root),
                           TEST_AUTOMATION_API_KEY='made-up-key-123456', PYTHONDONTWRITEBYTECODE='1')
        return subprocess.run([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), *arguments], env=environment,
                              cwd=self.root, capture_output=True, text=True, timeout=120)

    def document(self, *arguments, json_flag=False):
        """The command with JSON output, and its one document on stdout."""
        result = self.cli(*arguments) if json_flag else self.cli(*arguments, '--format', 'json')
        self.assertTrue(result.stdout.strip(), result.stderr)
        return result, json.loads(result.stdout)

    def test_the_documents_name_the_reason_in_the_field_the_page_names(self):
        results = self.root / 'results'
        runs = {
            'ensure-image': ('image_receipt', ['ensure-image', '--image', 'pi-agent-tests:core-1.11.0',
                                              '--pi-version', '1.11.0']),
            'preflight': ('preflight_report', ['preflight', *self.common, '--results-dir', str(results)]),
            'run': ('run_result', ['run', '--project', str(self.root / 'project'), '--plan', str(self.files['plan']),
                                   '--results-dir', str(results), *self.common]),
            'smoke': ('run_result', ['smoke', '--results-dir', str(results), *self.common]),
            'cleanup': ('run_cleanup', ['cleanup', '--run', 'no-such-run', '--results-dir', str(results),
                                        '--lock-file', str(self.root / 'lease'), '--json']),
            'leftovers': ('run_leftovers', ['leftovers', '--results-dir', str(results), '--json',
                                            '--lock-file', str(self.root / 'lease')]),
        }
        documents = {}
        for name, (kind, arguments) in runs.items():
            with self.subTest(command=name):
                result, document = self.document(*arguments, json_flag=name in ('cleanup', 'leftovers'))
                self.assertEqual(document['document_type'], kind)
                self.assertEqual(result.returncode, 2)
                documents[kind] = document
        self.text = read(PAGE_PATH)
        rows = table(self.text, 'Document')
        named = {}
        for row in rows:
            kinds = [name for name in ticks(row[0]) if name in DOCUMENT_KINDS]
            reason_path = re.match(r'[\w.]+', clean(row[1]))
            for kind in kinds:
                named[kind] = reason_path.group(0) if reason_path and not clean(row[1]).startswith('none') else None
        self.assertEqual(set(named), {'image_receipt', 'preflight_report', 'run_result', 'doctor_report',
                                      'run_cleanup', 'run_leftovers'})
        expected = {'image_receipt': NO_DOCKER, 'preflight_report': NO_DOCKER, 'run_result': NO_DOCKER,
                    'run_cleanup': 'run-not-found', 'run_leftovers': 'docker-error'}
        for kind, path in named.items():
            if kind == 'doctor_report':
                continue
            with self.subTest(document=kind):
                self.assertEqual(field(documents[kind], path), expected[kind], path)
        for row in rows:
            for kind in [name for name in ticks(row[0]) if name in DOCUMENT_KINDS]:
                if kind == 'doctor_report':
                    continue
                remedy = re.match(r'[\w.]+', clean(row[2])).group(0)
                with self.subTest(document=kind, remedy=remedy):
                    self.assertTrue(field(documents[kind], remedy), remedy)

    def test_the_doctor_report_has_no_top_level_reason_and_names_its_reasons_in_the_checks(self):
        result, document = self.document('doctor', '--skip-network', *self.common)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, '')
        self.assertNotIn('exit_code', document)
        # The page says for doctor_report that its reason is not at the top level; the test follows the page.
        doctor_row = next(row for row in table(read(PAGE_PATH), 'Document') if 'doctor_report' in ticks(row[0]))
        self.assertEqual(clean(doctor_row[1]).startswith('none'), 'reason' not in document)
        failing = [check for check in document['checks'] if check['status'] == 'fail']
        self.assertIn(NO_DOCKER, [check.get('reason') for check in failing])
        self.assertTrue(document['next_steps'])
        self.assertIn('`next_steps`', read(PAGE_PATH))

    def test_a_refused_command_line_prints_no_document_in_text_and_the_reason_in_json(self):
        text = self.cli('run', '--nope')
        self.assertEqual(text.stdout, '')
        self.assertIn('unrecognized arguments', text.stderr)
        result, document = self.document('run', '--nope')
        self.assertEqual(field(document, 'infrastructure.reason'), 'invalid-arguments')
        self.assertIsNone(field(document, 'infrastructure.remedy'))
        self.assertIn('remedy', json.loads(result.stderr))

    def test_each_of_the_five_commands_prints_its_document_for_a_refused_command_line_in_json(self):
        for command, kind in lab.DOCUMENT_TYPES.items():
            with self.subTest(command=command):
                result, document = self.document(command, '--nope')
                self.assertEqual((result.returncode, document['document_type'], document['status']), (2, kind, 'BLOCKED'))
                self.assertEqual(json.loads(result.stderr)['reason'], 'invalid-arguments')
                if kind == 'run_result':
                    self.assertEqual(field(document, 'infrastructure.reason'), 'invalid-arguments')
                    self.assertNotIn('verdict', document)
                else:
                    self.assertEqual(document['reason'], 'invalid-arguments')
                    self.assertTrue(document['remedy'])


if __name__ == '__main__':
    unittest.main()
