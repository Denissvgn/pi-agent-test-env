"""Which environment variables an endpoint file may use, and that no secret gets into a URL or a model id.

An endpoint file may come from somebody else. `${NAME}` puts a variable into the address or the model id of
every request, and `api_key_env` sends one as the key: neither may pick up an arbitrary variable of the user.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts')]
import fake_docker  # noqa: E402
import indexed_contract  # noqa: E402
import inference_catalog  # noqa: E402
import input_rules  # noqa: E402
import pi_lab as lab  # noqa: E402

KEY = 'fixture-key-0123456789abcdef'
CANARY = 'canary-value-of-a-variable'
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192, 'max_tokens': 1024,
            'api_key_env': 'FIXTURE_API_KEY'}


def refusal(case, call, *arguments):
    with case.assertRaises(lab.LabError) as caught:
        call(*arguments)
    case.assertEqual(caught.exception.reason, 'invalid-endpoint')
    case.assertNotIn(CANARY, str(caught.exception))
    return str(caught.exception)


class NameRuleTests(unittest.TestCase):
    def expanded(self, field, name, value):
        text = f'http://${{{name}}}:8000/v1' if field != 'model' else f'org/${{{name}}}'
        with mock.patch.dict(os.environ, {name: value}):
            return lab.normalize_endpoint({**ENDPOINT, field: text})[field]

    def test_addresses_and_model_ids_are_expanded_in_every_field(self):
        for name in ('PI_MODEL', 'PI_BASE_HOST', 'PI_X', 'UNSLOTH_HOST', 'VLLM_MODEL', 'LLM_BASE_URL', 'LLM_PORT', 'PI_KEYCLOAK_HOST',
                     'SECRET_HOST', 'PI_AUTH_BASE_URL', 'TOKEN_PORT', 'PI_TOKENIZER_MODEL', 'PI_TOKENIZER', 'PI_MONKEY', 'PI_PATH', 'PI_AUTHOR',
                     'PI_PRIVATE_HOST', 'SESSION_BASE_URL', 'PI_JWT_PORT', 'COOKIE_MODEL', 'PI_PRIVATEER'):
            for field in ('base_url', 'host_base_url', 'model'):
                with self.subTest(name=name, field=field):
                    self.assertIn('some-value', self.expanded(field, name, 'some-value'))

    def test_the_bundled_endpoint_examples_still_load(self):
        values = {'PI_BASE_URL': 'http://lan-host:8000/v1', 'PI_MODEL': 'org/model', 'UNSLOTH_BASE_URL': 'http://lan-host:8001/v1'}
        with mock.patch.dict(os.environ, values):
            for name in ('endpoint', 'unsloth', 'vllm'):
                with self.subTest(name=name):
                    self.assertEqual(lab.load_endpoint(ROOT / 'assets' / f'{name}.example.json')['model'], 'org/model')

    def test_a_credential_name_is_never_expanded(self):
        for name in ('PI_API_KEY', 'OPENAI_API_KEY', 'PI_ACCESS_TOKEN', 'PI_AUTH_TOKEN', 'PI_PASSWORD', 'PI_CLIENT_SECRET', 'GITHUB_TOKEN',
                     'PI_HUB_TOKEN', 'PGPASSWORD', 'AWS_SECRET_ACCESS_KEY', 'PI_AWS_SECRET_ACCESS_KEY', 'GITHUB_PAT', 'PI_GITHUB_PAT',
                     'PI_PRIVATE_KEY', 'PI_OPENAI_KEY', 'PI_DB_PASSWD', 'PI_DB_PASS', 'PI_SECRET_VALUE', 'PI_CREDENTIALS', 'PI_LAB_SECRETS_DIR',
                     'PI_DB_PWD', 'PI_KEY_PASSPHRASE', 'PI_OPENAI_APIKEY', 'PI_AWS_SECRETKEY', 'PI_TLS_PRIVATEKEY', 'PI_PRIVATE', 'PI_BEARER',
                     'PI_USER_JWT', 'PI_COOKIE', 'PI_SESSION_ID', 'PI_LAB_SESSION',
                     *(f'{start}{word}{end}' for word in sorted(input_rules.CREDENTIAL_WORDS) for start in ('PI_', '') for end in ('', '_X'))):
            for field in ('base_url', 'host_base_url', 'model'):
                with self.subTest(name=name, field=field):
                    said = refusal(self, self.expanded, field, name, CANARY)
                    self.assertIn('${' + name + '}', said)
                    self.assertIn('holds a credential', said)
                    self.assertIn('api_key_env', said)
                    self.assertNotIn('rename', said.lower())  # advice to rename it would put the credential into the URL
                    self.assertNotIn('PI_', said.replace('${' + name + '}', ''))

    def test_any_other_name_is_refused_with_the_rule_and_the_endings_that_say_what_it_holds(self):
        for name in ('HOME', 'DATABASE_URL', 'LLM_URL', 'MODEL', 'HOST', '_X'):
            with self.subTest(name=name):
                said = refusal(self, self.expanded, 'base_url', name, CANARY)
                self.assertIn('${' + name + '}', said)
                self.assertIn(input_rules.EXPANSION_RULE, said)
                self.assertIn('only if it is the address or the model id', said)
                advice = said.partition(input_rules.EXPANSION_RULE)[2]
                self.assertIn('ending with _BASE_URL, _HOST, _PORT or _MODEL', advice)
                self.assertNotIn('PI_', advice)  # that prefix would let any value through, whatever the variable holds

    def test_the_rule_comes_before_the_question_whether_the_variable_is_set(self):
        with mock.patch.dict(os.environ):
            os.environ.pop('LLM_URL', None)
            os.environ.pop('PI_UNSET', None)
            self.assertIn(input_rules.EXPANSION_RULE, refusal(self, input_rules.expand, '${LLM_URL}'))
            self.assertIn('Export PI_UNSET', refusal(self, input_rules.expand, '${PI_UNSET}'))

    def test_the_key_variable_is_named_as_a_key(self):
        for name in ('PI_API_KEY', 'UNSLOTH_API_KEY', 'HF_TOKEN'):
            self.assertEqual(lab.normalize_endpoint({**ENDPOINT, 'api_key_env': name})['api_key_env'], name)
        for name, better in (('AWS_SECRET_ACCESS_KEY', 'AWS_SECRET_ACCESS_API_KEY'), ('MY_KEY', 'MY_API_KEY'), ('PGPASSWORD', 'PGPASSWORD_API_KEY'),
                             ('HOME', 'HOME_API_KEY'), ('KEY', 'MODEL_API_KEY')):
            with self.subTest(name=name):
                said = refusal(self, lab.normalize_endpoint, {**ENDPOINT, 'api_key_env': name})
                self.assertIn(name, said)
                self.assertIn(input_rules.KEY_NAME_RULE, said)
                self.assertIn('only if it is the key of that server', said)
                self.assertIn(better, said)
                self.assertTrue(input_rules.key_name_allowed(better))
        # What is no variable name may be the key itself: it is not repeated.
        self.assertNotIn('sk-0123', refusal(self, lab.normalize_endpoint, {**ENDPOINT, 'api_key_env': 'sk-0123'}))

    def test_no_key_is_resolved_for_a_name_outside_the_rule_whoever_wrote_the_record(self):
        record = lab.normalize_endpoint({**ENDPOINT, 'api_key_env': 'OLD_KEY'}, recorded=True)
        with mock.patch.object(lab.secret_store, 'resolve_secret') as resolve:
            refusal(self, lab.endpoint_secret, record, type('Args', (), {})())
        resolve.assert_not_called()


class CommandLine(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home, self.project = self.root / 'home', self.root / 'project'
        self.home.mkdir()
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        _, self.state, self.environment = fake_docker.install(self.root)
        self.environment.update(FIXTURE_API_KEY=KEY, PI_MODEL='org/model', PI_LAB_SECRETS_DIR=str(self.root / 'secrets'),
                                PI_LAB_CONFIG_DIR=str(self.root / 'config'))
        (self.root / 'plan.json').write_text(json.dumps({
            'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
            'checks': [{'name': 'oracle', 'argv': ['true']}]}))

    def endpoint(self, **changes):
        (self.root / 'endpoint.json').write_text(json.dumps({**ENDPOINT, **changes}))

    def command(self, *argv, prelude='', **environment):
        return fake_docker.run_command_line(argv, home=self.home, environment={**self.environment, **environment}, timeout=60,
                                            prelude=prelude)

    def run_command(self, *extra, **options):
        return self.command('run', '--project', self.project, '--plan', self.root / 'plan.json', '--endpoint', self.root / 'endpoint.json',
                            '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease', *extra, **options)

    def launched(self):
        return [item['operation'][0] for item in fake_docker.read_lines(self.state / 'launches.jsonl')]


class RunTests(CommandLine):
    def test_a_run_and_its_dry_run_refuse_both_names_and_start_nothing(self):
        for changes, shown in (({'base_url': 'http://h/${PI_CLIENT_SECRET}/v1'}, 'PI_CLIENT_SECRET'), ({'api_key_env': 'PI_CLIENT_SECRET'}, input_rules.KEY_NAME_RULE)):
            self.endpoint(**changes)
            for extra in ((), ('--dry-run',)):
                with self.subTest(changes=changes, extra=extra):
                    done = self.run_command(*extra, PI_CLIENT_SECRET=CANARY)
                    self.assertEqual(done.returncode, 2)
                    self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
                    self.assertIn(shown, done.stderr)
                    self.assertNotIn(CANARY, done.stdout + done.stderr)
                    self.assertFalse((self.root / 'results').exists())
                    self.assertEqual(self.launched(), [])

    def test_the_model_variable_still_reaches_the_run(self):
        self.endpoint(model='${PI_MODEL}')
        done = self.run_command()
        self.assertEqual(json.loads(done.stdout)['endpoint']['model'], 'org/model', done.stderr)
        self.assertEqual(self.launched()[-2:], ['agent', 'check'])

    def test_a_template_whose_value_is_the_key_is_refused_before_anything_is_stored_or_sent(self):
        for source in ('environment', 'store'):
            with self.subTest(source=source):
                self.endpoint(model='${PI_MODEL}', base_url='http://example.invalid/${PI_MODEL}/v1')
                environment = {'PI_MODEL': KEY}
                if source == 'store':
                    environment['FIXTURE_API_KEY'] = ''
                    lab.secret_store.write_secret('FIXTURE_API_KEY', KEY, self.root / 'secrets')
                done = self.run_command(**environment)
                self.assertEqual(done.returncode, 2)
                self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
                self.assertIn('${PI_MODEL}', done.stderr)
                self.assertIn('never becomes part of a URL', done.stderr)
                self.assertNotIn(KEY, done.stdout + done.stderr)
                self.assertEqual(self.launched(), [])
                stored = [path for path in (self.root / 'results').rglob('*') if path.is_file() and not path.is_symlink()]
                self.assertTrue(stored)
                self.assertEqual([path for path in stored if KEY.encode() in path.read_bytes()], [])

    def test_a_template_whose_value_is_an_application_credential_is_refused(self):
        secret = 'application-secret-0123456789'
        lab.secret_store.write_secret('PERSONA', secret, self.root / 'secrets')
        plan = json.loads((self.root / 'plan.json').read_text())
        self.endpoint(model='${PI_MODEL}')
        for references, reason in (({'PI_APP_TOKEN': 'PERSONA'}, 'invalid-endpoint'),
                                   ({'PI_APP_TOKEN': 'PERSONA', 'PI_APP_OTHER': 'ABSENT'}, 'application-credentials')):
            with self.subTest(reason=reason):  # the second run fails before every credential is known
                plan['agents'][0]['application_secrets'] = references
                (self.root / 'plan.json').write_text(json.dumps(plan))
                done = self.run_command(PI_MODEL=secret)
                self.assertIn(f'BLOCKED [{reason}]', done.stderr)
                self.assertEqual(self.launched(), [])
                self.assertEqual([path for path in (self.root / 'results').rglob('*')
                                  if path.is_file() and secret.encode() in path.read_bytes()], [])

    def test_the_offline_check_and_the_dry_run_read_no_secret(self):
        self.endpoint(model='${PI_MODEL}')
        watch = ("import sys\nsys.path.insert(0, %r)\nimport secret_store\n"
                 "def refuse(*a, **k): raise AssertionError('a secret was read')\n"
                 "secret_store.resolve_secret = secret_store.read_secret = refuse\n") % str(ROOT / 'scripts')
        done = self.run_command('--dry-run', prelude=watch, PI_MODEL=KEY)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['endpoint']['model'], '${PI_MODEL}')
        self.assertNotIn(KEY, done.stdout + done.stderr)


class SavedEnvironmentTests(CommandLine):
    def save(self, *extra, **environment):
        return self.command('env', 'save', '--base-url', 'http://model-server:9/v1', '--context-window', '8192', '--max-tokens', '1024',
                            '--no-verify', *extra, **environment)

    def stored(self):
        path = self.root / 'config' / 'endpoint.json'
        return json.loads(path.read_text()) if path.exists() else None

    def test_a_template_is_expanded_when_the_environment_is_saved(self):
        done = self.save('--model', '${PI_MODEL}', '--api-key-env', 'FIXTURE_API_KEY')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(self.stored()['model'], 'org/model')

    def test_saving_applies_the_rules_and_stores_nothing(self):
        for argv, environment, shown in (
                (('--model', '${PI_CLIENT_SECRET}', '--api-key-env', 'FIXTURE_API_KEY'), {'PI_CLIENT_SECRET': CANARY}, 'holds a credential'),
                (('--model', '${PI_MODEL}', '--api-key-env', 'FIXTURE_API_KEY'), {'PI_MODEL': KEY}, 'never becomes part of a URL'),
                (('--model', 'm', '--api-key-env', 'FIXTURE_KEY'), {'FIXTURE_KEY': CANARY}, input_rules.KEY_NAME_RULE)):
            with self.subTest(shown=shown):
                done = self.save(*argv, **environment)
                report = json.loads(done.stdout)
                self.assertEqual((done.returncode, report['reason']), (2, 'invalid-endpoint'))
                self.assertIn(shown, report['detail'])
                self.assertNotIn(CANARY, done.stdout + done.stderr)
                self.assertNotIn(KEY, done.stdout + done.stderr)
                self.assertIsNone(self.stored())
                self.assertEqual([path for path in (self.root / 'config').rglob('*') if path.is_file()], [])

    def test_an_environment_saved_under_an_old_key_name_is_refused_with_the_command_that_repairs_it(self):
        """The old name is neither read nor sent; `env status`, `env check` and a run say the same."""
        (self.root / 'config').mkdir()
        saved = {**ENDPOINT, 'base_url': 'http://127.0.0.1:9/v1', 'api_key_env': 'OLD_KEY'}
        (self.root / 'config' / 'endpoint.json').write_text(json.dumps(saved))
        confirmed = self.command('env', 'confirm', '--session', 's1')
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout)
        run = ('run', '--project', self.project, '--plan', self.root / 'plan.json', '--session', 's1', '--results-dir',
               self.root / 'results', '--lock-file', self.root / 'lease')
        for argv in (('env', 'status', '--session', 's1'), ('env', 'check'), run):
            with self.subTest(argv=argv[:2]):
                done = self.command(*argv, OLD_KEY=CANARY)
                said = done.stdout + done.stderr
                self.assertNotEqual(done.returncode, 0)
                self.assertIn('env save --api-key-env OLD_API_KEY', said)
                self.assertIn(input_rules.KEY_NAME_RULE, said)
                self.assertNotIn(CANARY, said)
        self.assertEqual(self.launched(), [])

    def test_the_key_status_answers_for_an_old_key_name_and_says_what_to_change(self):
        (self.root / 'config').mkdir()
        path = self.root / 'config' / 'endpoint.json'
        for name, environment, source, code in (('OLD_KEY', {'OLD_KEY': CANARY}, 'env', 3), ('OLD_KEY', {}, 'missing', 3),
                                                ('FIXTURE_API_KEY', {}, 'env', 0)):
            with self.subTest(name=name, source=source):
                path.write_text(json.dumps({**ENDPOINT, 'api_key_env': name}))
                done = self.command('secrets', 'status', **environment)
                self.assertEqual(done.returncode, code, done.stderr)
                row, = json.loads(done.stdout)
                self.assertEqual((row['name'], row['active_source']), (name, source))
                self.assertEqual('env save --api-key-env OLD_API_KEY' in row.get('refused', ''), name == 'OLD_KEY')
                self.assertEqual('refused' in row, name == 'OLD_KEY')
                self.assertNotIn(CANARY, done.stdout + done.stderr)
        # An endpoint file that somebody hands over is still refused, and a key that is named is only looked up.
        self.endpoint(api_key_env='OLD_KEY')
        self.assertEqual(self.command('secrets', 'status', '--endpoint', self.root / 'endpoint.json', OLD_KEY=CANARY).returncode, 2)
        self.assertEqual(self.command('secrets', 'status', 'OLD_KEY', OLD_KEY=CANARY).returncode, 0)

    def test_discovery_sends_no_variable_that_is_not_named_as_a_key(self):
        done = self.command('env', 'discover', '--base-url', 'http://127.0.0.1:9/v1', '--api-key-env', 'OLD_KEY', OLD_KEY=CANARY)
        self.assertEqual((done.returncode, json.loads(done.stdout)['reason']), (2, 'invalid-endpoint'))


class CatalogTests(CommandLine):
    def configuration(self, name, source='env', **endpoint):
        value = {key: ENDPOINT[key] for key in ('base_url', 'model', 'context_window', 'max_tokens')}
        return {'api': indexed_contract.API, 'adapter_contract': indexed_contract.ADAPTER, 'endpoint': {**value, **endpoint},
                'credential': {'source': source, **({'name': name} if name else {})}, 'capacity_group': 'shared'}

    def register(self, configuration, identifier='builder', **environment):
        (self.root / 'profile.json').write_text(json.dumps(configuration))
        return self.command('env', 'register', '--id', identifier, '--config', self.root / 'profile.json', '--catalog-dir',
                            self.root / 'catalog', **environment)

    def test_registering_applies_both_rules(self):
        for source in ('env', 'store'):
            done = self.register(self.configuration('OLD_KEY', source))
            self.assertEqual((done.returncode, json.loads(done.stdout)['reason']), (2, 'invalid-endpoint'))
            self.assertIn('_API_KEY or _TOKEN', done.stdout)
        done = self.register(self.configuration('FIXTURE_API_KEY', model='${PI_CLIENT_SECRET}'), PI_CLIENT_SECRET=CANARY)
        self.assertEqual(done.returncode, 2)
        self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
        self.assertNotIn(CANARY, done.stdout + done.stderr)
        for identifier, name, source in (('keyed', 'FIXTURE_API_KEY', 'env'), ('open', None, 'none')):
            self.assertEqual(self.register(self.configuration(name, source), identifier).returncode, 0)
        listed = self.command('env', 'list', '--catalog-dir', self.root / 'catalog')
        self.assertEqual([row['id'] for row in json.loads(listed.stdout)['entries']], ['keyed', 'open'])

    def test_an_entry_of_an_earlier_version_is_listed_and_removed_but_its_key_is_not_used(self):
        catalog = inference_catalog.Catalog(lab.normalize_endpoint, self.root / 'catalog', self.root / 'secrets')
        with mock.patch.object(indexed_contract, 'require_key_name'):
            catalog.register('old', self.configuration('OLD_KEY'))
            catalog.register('new', self.configuration('FIXTURE_API_KEY'))
            with mock.patch.dict(os.environ, {'OLD_KEY': CANARY}):
                catalog.confirm('old', 's1')
        options = ('--catalog-dir', self.root / 'catalog')
        self.assertEqual(len(json.loads(self.command('env', 'list', *options).stdout)['entries']), 2)
        self.assertEqual(self.command('env', 'confirm', '--id', 'new', '--session', 's1', *options).returncode, 0)
        for operation in ('confirm', 'status'):
            with self.subTest(operation=operation):
                done = self.command('env', operation, '--id', 'old', '--session', 's1', *options, OLD_KEY=CANARY)
                self.assertEqual((done.returncode, json.loads(done.stdout)['reason']), (2, 'invalid-endpoint'))
                self.assertNotIn(CANARY, done.stdout + done.stderr)
        (self.root / 'profile.json').write_text(json.dumps(self.configuration('FIXTURE_API_KEY')))
        repaired = self.command('env', 'update', '--id', 'old', '--expected-revision', '1', '--config', self.root / 'profile.json', *options)
        self.assertEqual(repaired.returncode, 0, repaired.stdout)
        self.assertEqual(self.command('env', 'confirm', '--id', 'old', '--session', 's1', *options).returncode, 0)

    def test_the_bundled_profile_example_can_be_registered(self):
        example = json.loads((ROOT / 'assets' / 'inference-profile.example.json').read_text())
        self.assertEqual(self.register(example).returncode, 0)


class PreparedCommandTests(CommandLine):
    """Commands that show or store the endpoint without a run."""

    def test_doctor_does_not_show_or_send_a_key_that_a_template_brought_in(self):
        self.endpoint(model='${PI_MODEL}', base_url='http://127.0.0.1:9/v1')
        done = self.command('doctor', '--endpoint', self.root / 'endpoint.json', '--lock-file', self.root / 'lease', PI_MODEL=KEY)
        rows = {row['check']: row for row in json.loads(done.stdout)['checks']}
        self.assertEqual((rows['endpoint-file']['status'], rows['endpoint-file']['reason']), ('fail', 'invalid-endpoint'))
        self.assertIn('${PI_MODEL}', rows['endpoint-file']['detail'])
        self.assertNotIn('endpoint-host-reachability', rows)
        self.assertNotIn(KEY, done.stdout + done.stderr)

    def experiment(self, **endpoint):
        """The smallest definition whose plan has a scorer; only validated and frozen, never run."""
        self.endpoint(**endpoint)
        (self.root / 'score.py').write_text('print(1)')
        scorer = {'schema': 1, 'id': 'answer', 'version': '1', 'assets': [{'source': 'score.py', 'target': 'score.py'}],
                  'score_domain': {'min': 0, 'max': 1, 'direction': 'higher', 'pass_threshold': 1}, 'required_assertions': ['answer'],
                  'zero_test_policy': 'fail', 'all_skipped_policy': 'fail'}
        (self.root / 'plan.json').write_text(json.dumps({
            'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
            'checks': [{'name': 'oracle', 'argv': ['python3', '/opt/pi-scorer/score.py'], 'scorer': scorer}]}))
        (self.root / 'resources.json').write_text(json.dumps({'runtime': {'cpus': 1, 'memory': '512m', 'pids_limit': 64, 'jobs': 1}}))
        (self.root / 'experiment.json').write_text(json.dumps({
            'schema': 1, 'name': 'fixture', 'baseline': 'one', 'repetitions': 1,
            'cases': [{'name': 'case', 'project': 'project', 'plan': 'plan.json'}],
            'variants': [{'name': name, 'endpoint': 'endpoint.json'} for name in ('one', 'two')],
            'budgets': {'timeout_seconds': 60, 'max_turns': 2, 'max_total_tokens': 1000},
            'execution': {'image': 'sha256:' + 'a' * 64, 'platform': 'linux/arm64', 'resources': 'resources.json'},
            'policies': {'primary_attempt': 'first', 'assistance': 'exclude', 'on_failure': 'continue', 'max_attempts': 1}}))

    def prepare(self, **environment):
        return self.command('experiment-prepare', '--definition', self.root / 'experiment.json', '--experiment-dir', self.root / 'frozen',
                            **environment)

    def test_freezing_an_experiment_refuses_a_template_that_holds_the_key(self):
        self.experiment(model='${PI_MODEL}')
        done = self.prepare(PI_MODEL=KEY)
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
        self.assertIn('${PI_MODEL}', done.stderr)
        self.assertFalse((self.root / 'frozen').exists())
        done = self.prepare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads((self.root / 'frozen/inputs/endpoints/one.json').read_text())['model'], 'org/model')

    def test_an_experiment_of_an_earlier_version_can_still_be_reported(self):
        self.experiment(api_key_env='OLD_KEY')
        self.assertIn('BLOCKED [invalid-endpoint]', self.prepare().stderr)
        earlier = ('import sys\nsys.path.insert(0, %r)\nimport input_rules\ninput_rules.key_name_allowed = lambda name: True\n'
                   % str(ROOT / 'scripts'))
        self.assertEqual(self.prepare(prelude=earlier).returncode, 0)
        done = self.command('experiment-report', '--experiment', self.root / 'frozen')
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == '__main__':
    unittest.main()
