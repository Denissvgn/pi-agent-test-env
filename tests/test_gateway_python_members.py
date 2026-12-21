import http.client
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skill/runtime'))
import inference_gateway as gateway


class GatewayPythonMembersTests(unittest.TestCase):
    def test_the_running_python_provides_every_member(self):
        self.assertEqual(gateway.missing_http_client_members(), [])
        gateway.require_http_client()

    def test_the_gateway_names_all_six_private_members(self):
        self.assertEqual(len(gateway.GATEWAY_HTTP_CLIENT_MEMBERS), 6)
        self.assertEqual(len(set(gateway.GATEWAY_HTTP_CLIENT_MEMBERS)), 6)

    def test_a_stub_without_any_one_of_the_six_members_exits_with_the_reason_and_the_python_version(self):
        for name in gateway.GATEWAY_HTTP_CLIENT_MEMBERS:
            with self.subTest(member=name):
                stub = self.stub_without(name)
                self.assertEqual(gateway.missing_http_client_members(stub), [name])
                with self.assertRaises(SystemExit) as caught:
                    gateway.require_http_client(stub)
                message = str(caught.exception)
                self.assertTrue(message.startswith('gateway-python-unsupported: Python '), message)
                self.assertIn(sys.version.split()[0], message)
                self.assertIn(name, message)

    @staticmethod
    def stub_without(name):
        """A stand-in for http.client that lacks exactly one member; the real module is never changed."""
        stub = types.ModuleType('http.client')
        for key, value in vars(http.client).items():
            setattr(stub, key, value)
        if '.' not in name:
            delattr(stub, name)
            return stub
        owner, member = name.split('.')
        if owner == 'HTTPResponse':
            # A class without the member and without the real base, so the member cannot be inherited.
            attributes = {key: value for key, value in vars(http.client.HTTPResponse).items()
                          if key not in (member, '__dict__', '__weakref__')}
            stub.HTTPResponse = type('HTTPResponse', (), attributes)
        else:
            # HTTPConnection: its constructor sets the member per connection; a class without it lacks the member.
            stub.HTTPConnection = type('HTTPConnection', (), {'__init__': lambda self, *args, **kwargs: None})
        return stub

    def test_main_checks_before_it_reads_the_configuration(self):
        with mock.patch.object(gateway, 'require_http_client', side_effect=SystemExit('gateway-python-unsupported: x')):
            with self.assertRaises(SystemExit):
                gateway.main(str(ROOT / 'no-such-configuration.json'))

    def test_the_real_module_is_unchanged_after_the_stub_checks(self):
        self.assertTrue(hasattr(http.client, '_MAXLINE'))
        self.assertTrue(hasattr(http.client.HTTPResponse, '_get_chunk_left'))


if __name__ == '__main__':
    unittest.main()
