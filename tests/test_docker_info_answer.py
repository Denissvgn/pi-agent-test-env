"""`docker info` answers with a lone surrogate in ServerErrors: the refusal is a coded LabError, not an encoding error."""
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

ROOT = (Path(__file__).resolve().parents[1] / 'skill')
sys.path.insert(0, str(ROOT / 'scripts'))

from diagnostics import LabError  # noqa: E402
import pi_lab as lab  # noqa: E402


def answer(stdout):
    return types.SimpleNamespace(returncode=0, stdout=stdout, stderr='')


class DockerInfoServerErrorsTests(unittest.TestCase):
    def test_a_lone_surrogate_in_server_errors_is_a_coded_docker_error(self):
        # The JSON escape \ud800 decodes to a lone surrogate, which UTF-8 cannot encode.
        stdout = '{"ServerErrors": ["daemon said \\ud800 and stopped"]}'
        with mock.patch.object(lab.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(lab, 'command', return_value=answer(stdout)):
            with self.assertRaises(LabError) as caught:
                lab.docker_info()
        self.assertEqual(caught.exception.reason, 'docker-error')
        message = str(caught.exception)
        self.assertIn('Docker daemon is not usable', message)
        self.assertIn('daemon said', message)
        self.assertIn('\\ud800', message)
        message.encode('utf-8')

    def test_server_errors_without_a_surrogate_are_unchanged(self):
        stdout = '{"ServerErrors": ["permission denied while trying to connect"]}'
        with mock.patch.object(lab.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(lab, 'command', return_value=answer(stdout)):
            with self.assertRaises(LabError) as caught:
                lab.docker_info()
        self.assertEqual(caught.exception.reason, 'docker-permission-denied')


if __name__ == '__main__':
    unittest.main()
