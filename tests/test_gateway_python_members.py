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

    def test_a_stub_without_one_member_exits_with_the_reason_and_the_python_version(self):
        stub = types.ModuleType('http.client')
        for key, value in vars(http.client).items():
            setattr(stub, key, value)
        del stub._MAXLINE
        self.assertEqual(gateway.missing_http_client_members(stub), ['_MAXLINE'])
        with self.assertRaises(SystemExit) as caught:
            gateway.require_http_client(stub)
        message = str(caught.exception)
        self.assertTrue(message.startswith('gateway-python-unsupported: Python '), message)
        self.assertIn(sys.version.split()[0], message)
        self.assertIn('_MAXLINE', message)

    def test_main_checks_before_it_reads_the_configuration(self):
        with mock.patch.object(gateway, 'require_http_client', side_effect=SystemExit('gateway-python-unsupported: x')):
            with self.assertRaises(SystemExit):
                gateway.main(str(ROOT / 'no-such-configuration.json'))

    def test_the_real_module_is_unchanged_after_the_stub_checks(self):
        self.assertTrue(hasattr(http.client, '_MAXLINE'))
        self.assertTrue(hasattr(http.client.HTTPResponse, '_get_chunk_left'))


if __name__ == '__main__':
    unittest.main()
