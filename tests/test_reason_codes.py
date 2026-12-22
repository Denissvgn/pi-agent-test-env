"""The table of reason codes: its shape, the codes published before it, its raise sites and its reference page."""
import ast
import contextlib
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import diagnostics  # noqa: E402
import lab_env  # noqa: E402
import outcomes  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import resources  # noqa: E402

# Every reason code of the v4.11.0 tag: the keys of its remedy, admission, indexed and network-mode tables, the
# reasons of its LabError and EnvError raise sites, its attribution sets and its verdict, doctor and runner reasons.
V4_11_0_CODES = """
admission-error admission-lock-insecure admission-lock-unavailable application-credentials browser-admission-failed
browser-policy-invalid browser-sandbox-blocked budget-override-invalid catalog-insecure catalog-invalid chat-failed
check_not_started confirmation-conflict confirmation-invalid context-too-small control_lock_busy controller_lost
credential-unavailable docker-cli-missing docker-context-invalid docker-daemon-unavailable docker-error
docker-permission-denied docker-remote egress-cleanup-unconfirmed egress-not-contained egress-proof-unavailable
egress-relay-exited egress-route-unsupported endpoint-auth-failed endpoint-error endpoint-unreachable
environment-broken environment-configuration-changed environment-corrupt environment-index-stale
environment-invalid-input environment-missing environment-needs-confirmation environment-needs-session
environment-no-environment environment-not-found environment-revoked environment-unconfirmed
evidence_destination_unavailable evidence_finalization_failed feature-conflict host-admission-busy
host-registry-capacity host-registry-unsafe image-missing in-place-inspection-error in-place-linked-entry
inference-authority-changed inference-configuration-secret inference-input-unsafe inference-quarantined
inference-queue-expired invalid-base-url invalid-endpoint invalid-project invalid-session invalid-stage-control
missing-secret missing-session model-not-found network-mode-refused resource-policy-invalid secret-store-insecure
selection-conflict tmp-not-writable transient-retries-unsupported unclassified unsafe-workspace-patch
unsupported-agent-profile unsupported-api-adapter unsupported-event-contract unsupported-pi-release
unsupported-pi-settings verdict_unavailable
""".split()

# What the v4.11.0 attribution sets said about a blocked run, minus the class names they also held.
V4_11_0_CONFIGURATION = """
application-credentials browser-policy-invalid browser-sandbox-blocked budget-override-invalid catalog-insecure
catalog-invalid confirmation-conflict confirmation-invalid context-too-small credential-unavailable
egress-route-unsupported environment-broken environment-configuration-changed environment-corrupt
environment-index-stale environment-invalid-input environment-missing environment-needs-confirmation
environment-needs-session environment-no-environment environment-not-found environment-revoked
environment-unconfirmed feature-conflict image-missing in-place-inspection-error in-place-linked-entry
inference-authority-changed inference-configuration-secret inference-input-unsafe invalid-base-url invalid-endpoint
invalid-project invalid-session missing-secret missing-session model-not-found network-mode-refused
resource-policy-invalid secret-store-insecure selection-conflict transient-retries-unsupported
unsupported-agent-profile unsupported-api-adapter unsupported-event-contract unsupported-pi-release
unsupported-pi-settings
""".split()
V4_11_0_INFRASTRUCTURE = """
admission-error admission-lock-insecure admission-lock-unavailable controller_lost docker-cli-missing
docker-context-invalid docker-daemon-unavailable docker-error docker-permission-denied docker-remote
egress-cleanup-unconfirmed egress-not-contained egress-proof-unavailable egress-relay-exited
evidence_destination_unavailable evidence_finalization_failed host-admission-busy host-registry-capacity
host-registry-unsafe inference-quarantined inference-queue-expired
""".split()

RAISE_SITES = {'LabError': 1, 'EnvError': 2, 'AdmissionError': 0, 'IndexedError': 0, '_blocker': 2, 'ControlError': 1, 'SecretError': 1}
# Raise sites whose code is computed, by the exact expression: another computed code in the same function is
# not covered. Each is checked at runtime by test_the_computed_reasons_are_listed_codes or validates the code itself.
COMPUTED = {('egress.py', '_blocker', 'reason'), ('lab_env.py', 'discover', 'reason'),
            ('delegate.py', 'not_ready', "report.get('reason', '')"), ('lab_env.py', '_must_be_ready', "report.get('reason', '')"), ('lab_env.py', 'health_check', 'reason'),
            ('lab_env.py', 'health_check', "'chat-failed' if reason == 'endpoint-unreachable' else reason"),
            ('parallel_dispatch.py', 'call', "reply['reason']"), ('pi_lab.py', 'docker_failure', 'reason'),
            ('pi_lab.py', 'read_input', 'code'), ('pi_lab.py', 'preflight_error', 'reason'),
            ('pi_lab.py', 'resolve_endpoint_path', "ENVIRONMENT_STATE_CODES.get(exc.state, 'environment-broken')"),
            ('pi_lab.py', 'validate_plan', 'exc.reason'), ('resources.py', 'admission_diagnostic', 'code'),
            ('resources.py', '_registry_admission', 'code')}


def raise_sites(path):
    """(line, constructor, enclosing function, reason argument or None) of every coded constructor in a module."""
    tree = ast.parse(path.read_text())
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
        if name not in RAISE_SITES:
            continue
        index = RAISE_SITES[name]
        argument = node.args[index] if len(node.args) > index else next((k.value for k in node.keywords if k.arg == 'reason'), None)
        scope, function = node, '-'
        while scope in parents:
            scope = parents[scope]
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = scope.name
                break
        yield node.lineno, name, function, argument


class TableTests(unittest.TestCase):
    def test_every_entry_is_complete_and_spelled_by_the_rule(self):
        self.assertEqual(len(reasons.TABLE), len(reasons.CODES))
        for row in reasons.TABLE:
            with self.subTest(code=row.code):
                self.assertIn(row.attribution, ('configuration', 'infrastructure', 'endpoint'))
                self.assertTrue(row.meaning.strip() and row.remedy.strip())
                self.assertNotIn('\n', row.meaning + row.remedy)
                if row.code in reasons.UNDERSCORE_CODES:
                    self.assertRegex(row.code, r'[a-z]+(?:_[a-z]+)+')
                else:
                    self.assertRegex(row.code, r'[a-z][a-z0-9]*(?:-[a-z0-9]+){0,3}')
        # No word is typed twice in a row ("the the") and no remedy holds a URL that the failure printer would hide.
        for row in reasons.TABLE:
            self.assertNotRegex(row.meaning + ' ' + row.remedy, r'(?i)(?<![-\w])(\w+) \1(?![-\w])', row.code)
            self.assertNotRegex(row.remedy, r'(?i)https?://', row.code)
        # Placeholders are only the ones a caller can fill.
        for row in reasons.TABLE:
            self.assertLessEqual(set(re.findall(r'\{(\w+)\}', row.remedy)), {'name', 'image', 'releases', 'command'}, row.code)

    def test_the_lookup_functions_answer_for_listed_codes_only(self):
        self.assertEqual(reasons.lookup('missing-secret').attribution, 'configuration')
        self.assertEqual(reasons.attribution('docker-error'), 'infrastructure')
        self.assertEqual(reasons.attribution('endpoint-unreachable'), 'endpoint')
        self.assertIn('NAME', reasons.remedy('missing-secret', name='NAME'))
        self.assertIn('<name>', reasons.remedy('missing-secret'))
        self.assertEqual(reasons.codes_with('endpoint'), {'endpoint-auth-failed', 'endpoint-error', 'endpoint-redirected',
                                                           'endpoint-unreachable', 'chat-failed', 'preflight-failed'})
        for value in ('LabError', '', None, 7, ['missing-secret']):
            self.assertIsNone(reasons.lookup(value))
            self.assertEqual((reasons.meaning(value), reasons.remedy(value), reasons.attribution(value)), ('', '', ''))

    def test_a_malformed_table_is_refused_when_it_loads(self):
        good = reasons.TABLE[0]
        for rows in ((good, good), (good._replace(code='Two-Words'),), (good._replace(code='a-b-c-d-e'),),
                     (good._replace(attribution='operator'),), (good._replace(remedy=''),),
                     (good._replace(meaning='two\nlines'),), ('not a row',)):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                reasons._checked(rows)

    def test_the_module_imports_nothing_from_the_runner(self):
        imported = {alias.name.split('.')[0] for node in ast.walk(ast.parse((ROOT / 'scripts/reasons.py').read_text()))
                    if isinstance(node, (ast.Import, ast.ImportFrom))
                    for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(node.module)])}
        self.assertLessEqual(imported, {'__future__', 're', 'sys', 'types', 'typing'})

    def test_the_other_tables_are_views_of_this_one(self):
        for code, (message, guidance) in resources.ADMISSION_FAILURES.items():
            self.assertEqual((message, guidance), (reasons.meaning(code), reasons.remedy(code)))
        self.assertLessEqual(set(diagnostics.REMEDIES), reasons.CODES)
        self.assertEqual(set(diagnostics.REMEDIES), reasons.CODES)
        self.assertEqual(outcomes.BLOCKED_CONFIGURATION - {'LabError', 'ScorerError', 'ProfileError', 'JSONDecodeError'},
                         reasons.codes_with('configuration'))
        self.assertEqual(outcomes.BLOCKED_INFRASTRUCTURE, reasons.codes_with('infrastructure'))


class PublishedCodeTests(unittest.TestCase):
    def test_every_reason_code_of_v4_11_0_still_exists_with_the_same_spelling(self):
        self.assertEqual(len(V4_11_0_CODES), len(set(V4_11_0_CODES)))
        self.assertEqual(sorted(set(V4_11_0_CODES) - reasons.CODES), [])
        # Spelling is the whole interface: no code is reachable only under a variant of its name.
        for code in V4_11_0_CODES:
            self.assertEqual(reasons.lookup(code).code, code)
        self.assertEqual({code for code in V4_11_0_CODES if '_' in code}, reasons.UNDERSCORE_CODES)

    def test_a_published_code_keeps_the_attribution_of_a_blocked_run(self):
        for code in V4_11_0_CONFIGURATION:
            self.assertEqual(outcomes.blocked_attribution(code), 'configuration', code)
        for code in V4_11_0_INFRASTRUCTURE:
            self.assertEqual(outcomes.blocked_attribution(code), 'infrastructure', code)
        for name in ('LabError', 'ScorerError', 'ProfileError', 'JSONDecodeError'):
            self.assertEqual(outcomes.blocked_attribution(name), 'configuration')
        for code in outcomes.ENDPOINT_REASONS:
            self.assertEqual(reasons.attribution(code), 'endpoint')

    def test_remedy_texts_of_published_codes_are_unchanged(self):
        # The doctor rows and the printed remedies carry these words; spot-check the long, templated ones.
        self.assertIn('secrets set {name}', diagnostics.REMEDIES['missing-secret'])
        self.assertIn('--policy auto', diagnostics.remedy('image-missing', image='img'))
        self.assertIn(' '.join(('Pi', lab.release_contracts.describe(), 'native image')), diagnostics.REMEDIES['unsupported-pi-release'])


class RaiseSiteTests(unittest.TestCase):
    modules = sorted((ROOT / 'scripts').glob('*.py'))

    def test_no_labError_is_constructed_without_a_reason_from_the_table(self):
        total = 0
        for path in self.modules:
            for line, name, function, argument in raise_sites(path):
                if name != 'LabError':
                    continue
                total += 1
                where = f'{path.name}:{line} in {function}'
                self.assertIsNotNone(argument, f'{where}: LabError without a reason')
                if isinstance(argument, ast.Constant):
                    self.assertIn(argument.value, reasons.CODES, f'{where}: reason is not in reasons.py')
                else:
                    self.assertIn((path.name, function, ast.unparse(argument)), COMPUTED, f'{where}: computed reason that is not listed')
        self.assertGreater(total, 150)

    def test_every_constructor_of_a_coded_error_names_a_listed_code(self):
        for path in self.modules:
            for line, name, function, argument in raise_sites(path):
                where = f'{path.name}:{line} in {function}'
                if argument is None:
                    # An EnvError without a code is a saved-environment state, not a blocker; nothing else may omit it.
                    self.assertIn(name, ('EnvError', 'IndexedError', 'ControlError', 'SecretError'), where)
                elif isinstance(argument, ast.Constant):
                    if name == 'EnvError' and not argument.value:
                        continue
                    self.assertIn(argument.value, reasons.CODES, f'{where}: {name} reason is not in reasons.py')
                else:
                    self.assertIn((path.name, function, ast.unparse(argument)), COMPUTED, f'{where}: computed reason that is not listed')

    def test_every_listed_computed_site_still_exists(self):
        found = {(path.name, function, ast.unparse(argument)) for path in self.modules
                 for _, _, function, argument in raise_sites(path)
                 if argument is not None and not isinstance(argument, ast.Constant)}
        self.assertEqual(found, COMPUTED)

    def test_the_computed_reasons_are_listed_codes(self):
        for text in ('permission denied', 'context not found', 'cannot connect to the docker daemon', 'anything else', ''):
            self.assertIn(diagnostics.classify_docker_error(text), reasons.CODES)
        refused = lab_env.HTTPError('http://example.invalid', 401, 'refused', {}, None)
        self.addCleanup(refused.close)
        for exc in (refused, lab_env.URLError('x'), ValueError('x')):
            self.assertIn(lab_env.classify_http(exc)[0], reasons.CODES)
        self.assertIn(lab.application_credentials.CredentialError.reason, reasons.CODES)
        self.assertLessEqual(set(diagnostics.ENVIRONMENT_STATE_CODES.values()), reasons.CODES)
        for state in ('needs-session', 'no-environment', 'needs-confirmation', 'broken', 'invalid-input', 'other'):
            with mock.patch.object(lab.lab_env, 'require_ready', side_effect=lab_env.EnvError('x', state)):
                with self.assertRaises(lab.LabError) as caught:
                    lab.resolve_endpoint_path(mock.Mock(endpoint=None, session=None, secrets_dir=None))
            self.assertIn(caught.exception.reason, reasons.CODES)
        with tempfile.TemporaryDirectory() as directory:
            garbage = Path(directory) / 'garbage'
            garbage.write_bytes(b'\xff')
            with self.assertRaises(lab.LabError) as caught:
                lab.read_input(lab.load_endpoint, 'invalid-endpoint', garbage)
            self.assertEqual(caught.exception.reason, 'invalid-endpoint')
        for code in lab.egress.REMEDIES:
            self.assertIn(code, reasons.CODES)
        for code in resources.ADMISSION_FAILURES:
            self.assertEqual(resources.AdmissionError(code).reason, code)
        with self.assertRaises(ValueError):
            resources.AdmissionError('not-a-code')

    def test_no_listed_code_is_unused(self):
        used = set()
        for path in [*self.modules, *sorted((ROOT / 'runtime').glob('*.py'))]:
            if path.name == 'reasons.py':
                continue
            tree = ast.parse(path.read_text())
            docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                          if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body
                          and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
            used |= {node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings}
        self.assertEqual(sorted(reasons.CODES - used), [], 'listed in reasons.py, named nowhere else')


class ReferencePageTests(unittest.TestCase):
    page = (ROOT / 'references/REASON-CODES.md').read_text()

    def test_the_page_carries_the_generated_table_exactly(self):
        match = re.search(r'<!-- BEGIN GENERATED: reason-codes -->\n(.*?)<!-- END GENERATED: reason-codes -->', self.page, re.S)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), reasons.reference_table(),
                         'run `python3 skill/scripts/reasons.py` and paste the output into the page')

    def test_the_page_lists_every_code_once_with_its_attribution(self):
        rows = re.findall(r'^\| `([^`]+)` \| (\w+) \|', self.page, re.M)
        self.assertEqual(sorted(code for code, _ in rows), sorted(reasons.CODES))
        for code, kind in rows:
            self.assertEqual(kind, reasons.attribution(code))

    def test_the_command_prints_the_table(self):
        text = io.StringIO()
        with contextlib.redirect_stdout(text), mock.patch.object(sys, 'argv', ['reasons.py']):
            exec(compile((ROOT / 'scripts/reasons.py').read_text(), 'reasons.py', 'exec'), {'__name__': '__main__'})
        self.assertEqual(text.getvalue(), reasons.reference_table())

    def test_the_skill_and_the_contract_point_to_the_page(self):
        self.assertIn('references/REASON-CODES.md', (ROOT / 'SKILL.md').read_text())
        self.assertIn('(REASON-CODES.md)', (ROOT / 'references/EVALUATION-CONTRACT.md').read_text())


if __name__ == '__main__':
    unittest.main()
