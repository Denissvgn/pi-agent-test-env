"""The gateway and example tests start their servers without a host name lookup: they run with socket.getfqdn trapped."""
import socket
import sys
from pathlib import Path
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

MODULES = ('test_inference_gateway', 'test_indexed_gateway', 'test_authenticated_application_example')


class ServerStartPathTests(unittest.TestCase):
    def test_gateway_and_example_servers_start_without_a_name_lookup(self):
        def refused(*_args, **_kwargs):
            raise AssertionError('a server start looked up the host name')

        suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(name) for name in MODULES)
        result = unittest.TestResult()
        with mock.patch.object(socket, 'getfqdn', side_effect=refused):
            suite.run(result)
        self.assertGreater(result.testsRun, 50)
        self.assertEqual([(str(test), trace) for test, trace in result.failures + result.errors], [])


if __name__ == '__main__':
    unittest.main()
