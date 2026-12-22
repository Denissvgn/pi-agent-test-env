"""No fingerprint is printed for a key that is too short to be removed from output.

Ten hex digits of SHA-256 identify a key of a few characters: trying every short key finds it. The commands that
print a key's fingerprint (`secrets set`, `secrets status`, `doctor`) say instead that the key has none. They run
as real command lines with a private HOME, no XDG_* or PI_LAB_* of the caller and a fake docker first on PATH.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / 'skill' / 'scripts'), str(TESTS.parent / 'skill' / 'runtime')]
import fake_docker  # noqa: E402
import key_rules  # noqa: E402
import secret_store  # noqa: E402

LONG = 'fixture-key-0123456789abcdef'
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192, 'max_tokens': 1024,
            'api_key_env': 'FIXTURE_API_KEY'}


def digests(key):
    """Every way the printed fingerprint could hold the key's hash."""
    full = hashlib.sha256(key.encode()).hexdigest()
    return [full[:10], full[:8]]


class FingerprintTests(unittest.TestCase):
    def test_every_length_below_the_redaction_floor_has_no_fingerprint(self):
        self.assertEqual(key_rules.MINIMUM_KEY_LENGTH, 8)
        for length in range(1, key_rules.MINIMUM_KEY_LENGTH):
            key = 'k' * length
            with self.subTest(length=length):
                shown = secret_store.fingerprint(key)
                self.assertEqual(shown, secret_store.SHORT_KEY)
                self.assertNotIn('sha256', shown)
        self.assertEqual(secret_store.fingerprint('k' * 8), 'sha256:' + digests('k' * 8)[0])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / 'home').mkdir()
        _, _, self.environment = fake_docker.install(self.root)
        self.store = self.root / 'secrets'
        self.endpoint = self.root / 'endpoint.json'
        self.endpoint.write_text(json.dumps(ENDPOINT))

    def cli(self, *argv, environment=None, input=None):
        return fake_docker.run_command_line([str(item) for item in argv], home=self.root / 'home',
                                            environment={**self.environment, **(environment or {})}, cwd=self.root,
                                            input=input, timeout=60)

    def assertNoFingerprintOf(self, key, text):
        for digest in digests(key):
            self.assertNotIn(digest, text)

    def test_set_and_status_of_a_stored_short_key(self):
        for key in ('abc', 'seven77'):
            with self.subTest(key=key):
                stored = self.cli('secrets', 'set', 'FIXTURE_API_KEY', '--stdin', '--allow-short-key', '--secrets-dir', self.store,
                                  input=key)
                self.assertEqual(stored.returncode, 0, stored.stderr)
                self.assertEqual(json.loads(stored.stdout)['fingerprint'], secret_store.SHORT_KEY)
                status = self.cli('secrets', 'status', 'FIXTURE_API_KEY', '--secrets-dir', self.store)
                self.assertEqual(status.returncode, 0, status.stderr)
                self.assertEqual(json.loads(status.stdout)[0]['fingerprint'], secret_store.SHORT_KEY)
                for text in (stored.stdout, stored.stderr, status.stdout, status.stderr):
                    self.assertNoFingerprintOf(key, text)

    def test_status_and_doctor_with_a_short_key_in_the_environment(self):
        status = self.cli('secrets', 'status', '--endpoint', self.endpoint, '--secrets-dir', self.store,
                          environment={'FIXTURE_API_KEY': 'abc'})
        self.assertEqual((status.returncode, json.loads(status.stdout)[0]['fingerprint']), (0, secret_store.SHORT_KEY))
        doctor = self.cli('doctor', '--endpoint', self.endpoint, '--skip-network', '--format', 'json',
                          environment={'FIXTURE_API_KEY': 'abc', 'PI_LAB_SECRETS_DIR': str(self.store)})
        line = next(check for check in json.loads(doctor.stdout)['checks'] if check['check'] == 'endpoint-key')
        self.assertIn(secret_store.SHORT_KEY, line['detail'])
        for text in (status.stdout, doctor.stdout, doctor.stderr):
            self.assertNoFingerprintOf('abc', text)

    def test_a_key_of_the_redaction_length_keeps_its_fingerprint(self):
        status = self.cli('secrets', 'status', 'FIXTURE_API_KEY', '--secrets-dir', self.store, environment={'FIXTURE_API_KEY': LONG})
        self.assertEqual(json.loads(status.stdout)[0]['fingerprint'], 'sha256:' + digests(LONG)[0])


if __name__ == '__main__':
    unittest.main()
