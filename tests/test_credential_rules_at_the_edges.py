"""The credential rules where a value is expanded, read or refused outside an ordinary run.

A template of an endpoint file must not bring an application credential into a frozen experiment, a prompt file that
disappears while it is opened is reported as replaced, and a refused application credential says nothing about the key
of the endpoint.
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
import test_endpoint_input_rules  # noqa: E402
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

    def test_the_key_is_still_compared_when_the_plan_names_its_variable(self):
        plan = json.loads((self.root / 'plan.json').read_text())
        plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'FIXTURE_API_KEY'}
        (self.root / 'plan.json').write_text(json.dumps(plan))
        done = self.prepare(PI_MODEL=test_endpoint_input_rules.KEY)
        self.assertIn('BLOCKED [invalid-endpoint]', done.stderr)
        self.assertFalse((self.root / 'frozen').exists())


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
