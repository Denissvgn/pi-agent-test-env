"""The credential rules where a value is expanded, read or refused outside an ordinary run.

No endpoint may bring an application credential into a frozen experiment or a compiled plan, whether a template, the
saved environment or a catalog entry holds it. A prompt file that disappears while it is opened is reported as
replaced. A refused application credential says nothing about the key of the endpoint, and one that was read is
removed from output.
"""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts')]
import input_rules  # noqa: E402
import pi_lab as lab  # noqa: E402
import application_experiments  # noqa: E402
import experiments  # noqa: E402
import indexed_contract  # noqa: E402
import indexed_execution  # noqa: E402
import indexed_experiments  # noqa: E402
import inference_catalog  # noqa: E402
import test_application_experiments  # noqa: E402
import test_application_preparation  # noqa: E402
import test_endpoint_input_rules  # noqa: E402
import test_indexed_contract  # noqa: E402
import test_indexed_experiments  # noqa: E402
import test_prompt_file_confinement  # noqa: E402
import test_short_keys  # noqa: E402

APPLICATION = 'application-secret-0123456789'


class FrozenExperimentTests(test_endpoint_input_rules.CommandLine):
    experiment = test_endpoint_input_rules.PreparedCommandTests.experiment
    prepare = test_endpoint_input_rules.PreparedCommandTests.prepare

    def setUp(self):
        super().setUp()
        self.experiment(model='${PI_MODEL}')
        plan = json.loads((self.root / 'plan.json').read_text())
        plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'PERSONA'}
        (self.root / 'plan.json').write_text(json.dumps(plan))

    def test_a_template_that_holds_an_application_credential_is_refused_and_nothing_is_frozen(self):
        lab.secret_store.write_secret('PERSONA', APPLICATION, self.root / 'secrets')
        done = self.prepare(PI_MODEL=APPLICATION)
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
        self.assertIn('${PI_MODEL}', done.stderr)
        self.assertNotIn(APPLICATION, done.stdout + done.stderr)
        self.assertFalse((self.root / 'frozen').exists())

    def test_another_value_is_frozen_whether_the_credential_is_stored_or_not(self):
        for stored in (False, True):
            with self.subTest(stored=stored):
                if stored:
                    lab.secret_store.write_secret('PERSONA', APPLICATION, self.root / 'secrets')
                    (self.root / 'frozen').rename(self.root / 'earlier')
                done = self.prepare()
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(json.loads((self.root / 'frozen/inputs/endpoints/one.json').read_text())['model'], 'org/model')

    def test_a_credential_that_the_endpoint_already_holds_is_refused_too(self):
        """Without a template: as text of the file, next to other text, and from the saved environment."""
        lab.secret_store.write_secret('PERSONA', APPLICATION, self.root / 'secrets')
        saved = self.command('env', 'save', '--no-verify', '--base-url', 'http://192.0.2.1:8000/v1', '--model', '${PI_MODEL}',
                             '--api-key-env', 'FIXTURE_API_KEY', '--context-window', '32768', '--max-tokens', '4096', PI_MODEL=APPLICATION)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        definition = json.loads((self.root / 'experiment.json').read_text())
        for form, change in (('text of the file', {'model': APPLICATION}), ('part of a template', {'model': 'org/${PI_MODEL}'}),
                             ('part of the address', {'base_url': f'http://example.invalid/{APPLICATION}/v1'}), ('saved environment', None)):
            with self.subTest(form=form):
                if change is None:
                    (self.root / 'experiment.json').write_text(json.dumps(
                        {**definition, 'variants': [{'name': variant['name']} for variant in definition['variants']]}))
                else:
                    self.endpoint(**change)
                done = self.prepare(PI_MODEL=APPLICATION + '-large')
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn('BLOCKED [invalid-endpoint]: The endpoint holds an application credential', done.stderr)
                self.assertNotIn(APPLICATION, done.stdout + done.stderr)
                self.assertFalse((self.root / 'frozen').exists())

    def test_the_key_is_still_compared_when_the_plan_names_its_variable(self):
        plan = json.loads((self.root / 'plan.json').read_text())
        plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'FIXTURE_API_KEY'}
        (self.root / 'plan.json').write_text(json.dumps(plan))
        done = self.prepare(PI_MODEL=test_endpoint_input_rules.KEY)
        self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
        self.assertFalse((self.root / 'frozen').exists())


def register(catalog, name, session, revision=None, **endpoint):
    """An entry without a key of its own, registered while PI_MODEL holds the application credential."""
    value = {**test_indexed_contract.config(), 'credential': {'source': 'none'}}
    value['endpoint'].update(endpoint)
    with mock.patch.dict(os.environ, {'PI_MODEL': APPLICATION}):
        catalog.register(name, value, revision)
    catalog.confirm(name, session)


class CatalogEntryTests(test_indexed_experiments.IndexedSetup):
    """The catalog holds expanded values, so the credential itself is compared."""
    def setUp(self):
        super().setUp()
        self.plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'PERSONA'}
        self.write('plan.json', self.plan)
        lab.secret_store.write_secret('PERSONA', APPLICATION, self.catalog.store)

    def prepare(self):
        return experiments.prepare(self.root / 'experiment.json', self.root / 'indexed', lab, session='fixture', catalog=self.catalog)

    def test_an_entry_that_holds_an_application_credential_is_refused_and_nothing_is_frozen(self):
        for revision, (field, value) in enumerate((('model', '${PI_MODEL}'), ('model', 'org/${PI_MODEL}'), ('base_url', 'http://${PI_MODEL}/v1'),
                                                   ('host_base_url', 'http://fixture.invalid/${PI_MODEL}/v1')), 1):
            with self.subTest(field=field, value=value):
                register(self.catalog, 'beta', 'fixture', revision, **{field: value})
                with self.assertRaises(indexed_contract.IndexedError) as caught:
                    self.prepare()
                self.assertEqual(caught.exception.reason, 'inference-configuration-secret')
                self.assertNotIn(APPLICATION, str(caught.exception))
                self.assertFalse((self.root / 'indexed').exists())

    def test_other_entries_are_frozen_and_a_credential_stored_later_stops_the_trials(self):
        self.prepare()
        root = self.root / 'indexed'
        metadata, matrix = experiments.verify(root, lab)
        indexed_experiments.admit_work(root, metadata, matrix['cells'], lab, 'fixture')
        lab.secret_store.write_secret('PERSONA', 'http://synthetic.invalid', self.catalog.store)
        with self.assertRaises(indexed_contract.IndexedError) as caught:
            indexed_experiments.admit_work(root, metadata, matrix['cells'], lab, 'fixture')
        self.assertEqual(caught.exception.reason, 'inference-configuration-secret')

    def test_a_single_run_refuses_the_entry_as_well(self):
        register(self.catalog, 'beta', 'fixture', 1, model='${PI_MODEL}')
        plan = lab.validate_plan(self.plan, self.root)
        for name, refused in (('alpha', False), ('beta', True)):
            with self.subTest(name=name):
                bindings = {'dev': self.catalog.freeze(name, 'fixture')}
                call = (self.catalog, bindings, 'fixture', plan, self.root / 'project', self.root / 'runs', lab)
                if refused:
                    with self.assertRaises(indexed_contract.IndexedError):
                        indexed_execution.resolve(*call)
                else:
                    self.assertEqual(indexed_execution.resolve(*call)[2], {'dev': {'PI_APP_TOKEN': APPLICATION}})


class ApplicationFormTests(unittest.TestCase):
    """The two commands that freeze an application plan, with an endpoint file and with a catalog entry."""
    LIMITS = {'context_window': 1000000, 'max_tokens': 4096}

    def fixture(self, kind):
        fixture = kind(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_an_experiment_with_applications_is_refused(self):
        fixture = self.fixture(test_application_experiments.ApplicationExperimentTests)
        lab.secret_store.write_secret('DIAGNOSTIC_ALICE', APPLICATION, fixture.store)
        fixture.fixture.write('endpoint.json', {**fixture.fixture.endpoint, 'model': APPLICATION})
        with self.assertRaises(application_experiments.ApplicationExperimentError):
            fixture.prepare('file')
        catalog = fixture.indexed()
        fixture.prepare('other', session='fixture-session', catalog=catalog)
        register(catalog, 'beta', 'fixture-session', 1, **{**self.LIMITS, 'model': '${PI_MODEL}'})
        with self.assertRaises(application_experiments.ApplicationExperimentError):
            fixture.prepare('entry', session='fixture-session', catalog=catalog)
        self.assertEqual([(fixture.root / name).exists() for name in ('file', 'other', 'entry')], [False, True, False])

    def test_a_compiled_plan_is_refused(self):
        fixture = self.fixture(test_application_preparation.PreparationTests)
        store = fixture.root / 'store'
        catalog = inference_catalog.Catalog(lab.normalize_endpoint, fixture.root / 'catalog', store)
        register(catalog, 'alpha', 'fixture', **self.LIMITS, model='${PI_MODEL}')
        choices = {'file': {'endpoint_path': fixture.write('endpoint.json', {**fixture.endpoint, 'model': APPLICATION})},
                   'catalog': {'inference_env_id': 'alpha', 'catalog_root': fixture.root / 'catalog'}}
        with mock.patch.dict(os.environ, {'PI_LAB_SECRETS_DIR': str(store)}):
            for form, choice in choices.items():
                with self.subTest(form=form):
                    name = 'from-' + form
                    fixture.compile(name + '-before', **choice)  # the credential is not stored: nothing to compare with
                    lab.secret_store.write_secret('DIAGNOSTIC_ALICE', APPLICATION, store)
                    with self.assertRaises(indexed_contract.IndexedError) as caught:
                        fixture.compile(name, **choice)
                    self.assertEqual(caught.exception.reason, 'inference-configuration-secret')
                    self.assertFalse((fixture.root / name).exists())
                    lab.secret_store.delete_secret('DIAGNOSTIC_ALICE', store)


class ReplacedPromptTests(test_prompt_file_confinement.PlanDirectory):
    def test_a_prompt_file_that_vanishes_or_changes_while_it_is_opened_is_reported_as_replaced(self):
        target = self.base / 'prompt.md'
        real = input_rules._open_below

        def another_file():
            (self.base / 'new.md').write_text('new')
            os.replace(self.base / 'new.md', target)

        def a_link():
            target.unlink()
            target.symlink_to(self.private)

        for change in (target.unlink, another_file, a_link):
            target.unlink(missing_ok=True)
            target.write_text('prompt')

            def opening(root, path):
                change()
                return real(root, path)
            with self.subTest(change=change.__name__), mock.patch.object(input_rules, '_open_below', opening):
                self.assertRefused('prompt.md', 'was replaced while it was read')

    @unittest.skipIf(os.getuid() == 0, 'root reads every file')
    def test_a_file_that_may_not_be_read_is_not_called_replaced(self):
        (self.base / 'closed.md').write_text('closed')
        (self.base / 'closed.md').chmod(0)
        self.assertRefused('closed.md', 'cannot be read as UTF-8 text: PermissionError')


class RefusedCredentialTests(test_short_keys.CommandLine):
    def test_a_credential_that_was_read_is_removed_from_the_output_of_the_command(self):
        store = self.root / 'other-store'
        lab.secret_store.write_secret('PERSONA', APPLICATION, store)
        with lab.secret_store.diagnostic_scope():
            self.assertIn(APPLICATION, lab.lab_env.redacted(f'before {APPLICATION}'))
            lab.application_credentials.read('PERSONA', store)
            self.assertNotIn(APPLICATION, lab.lab_env.redacted(f'after {APPLICATION}'))

    def test_only_a_short_key_of_the_endpoint_is_recorded_as_left_in_output(self):
        """The application credential is refused for its length in every case; the record speaks about the key."""
        self.plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'PERSONA'}
        for credential, key, recorded in (('short', test_short_keys.LONG, None), ('twelve-chars', test_short_keys.LONG, None),
                                          ('short', 'test', 'skipped_short_key'), ('test', 'test', 'skipped_short_key')):
            with self.subTest(credential=credential, key=key):
                lab.secret_store.write_secret('PERSONA', credential, self.store)
                done = self.run_command(FIXTURE_API_KEY=key)
                self.assertIn('BLOCKED [application-credentials]', done.stderr)
                self.assertEqual(json.loads(done.stdout).get('redaction'), recorded)


if __name__ == '__main__':
    unittest.main()
