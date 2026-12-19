"""The host Python floor is 3.12 in doctor, in the package text, and an explicit lease needs no home directory.

Existing checks named here already prove parts of this: tests/test_dedicated_lease.py
(python_floor_check at 3.11 and 3.12, and an explicit lease with Path.home raising),
tests/test_verdict.py ReferenceTests (every outcome-examples.json example reproduces,
including provider_fatal, whose reason is `error`) and test_verdict.py's endpoint_error
rows. The checks below add what those do not: doctor end to end on a simulated 3.11
host, a real home lookup with no HOME and no passwd entry, and a scan of the package text.
"""
import argparse
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skill/scripts'))
import pi_lab

DOCKER_OK = {'ServerVersion': '27.0.0', 'OSType': 'linux', 'Architecture': 'aarch64'}

# A sentence about a different tool, not the host runtime, may name an older Python.
VALIDATOR_SENTENCE = re.compile(r'Offline standards validation|development validator|standards validator', re.I)

FLOOR_BELOW_312 = [
    (r'\b3\.1[01]\s*\+', 'a 3.10+ or 3.11+ floor'),
    (r'>=?\s*3\.1[01]\b', 'a >= 3.10 or >= 3.11 comparison'),
    (r'\b3\.1[01]\s+(or|and)\s+(later|newer|above|higher)\b', 'a 3.10 or 3.11 "or later" floor'),
    (r'\b(accepts?|accepting|passes?|requires?|requiring|minimum|floor|at least|supports?)\b[^.]{0,40}\b3\.1[01]\b', 'a verb that makes 3.10 or 3.11 a floor'),
]


def docker_command(argv, **named):
    """Stand-in for the Docker CLI calls the doctor makes; no container is started."""
    if argv[:3] == ['docker', 'context', 'show']:
        return argparse.Namespace(returncode=0, stdout='desktop-linux\n')
    if argv[:3] == ['docker', 'context', 'inspect']:
        return argparse.Namespace(returncode=0, stdout=json.dumps([{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}]))
    return argparse.Namespace(returncode=0, stdout='arm64\n')


def run_doctor(args_list, environment, version_info=None, getpwuid=None):
    """Run the doctor CLI with Docker mocked; return the parsed report."""
    output = io.StringIO()
    patches = [
        mock.patch.object(pi_lab, 'docker_info', return_value=DOCKER_OK),
        mock.patch.object(pi_lab, 'command', side_effect=docker_command),
        mock.patch.dict(os.environ, environment, clear=True),
    ]
    if version_info is not None:
        patches.append(mock.patch.object(sys, 'version_info', version_info))
    if getpwuid is not None:
        patches.append(mock.patch('pwd.getpwuid', side_effect=getpwuid))
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        with contextlib.redirect_stdout(output):
            pi_lab.main(['doctor', '--skip-network'] + args_list)
    return json.loads(output.getvalue())


class DoctorPythonFloorTests(unittest.TestCase):
    def test_doctor_python_check_fails_on_3_11_and_passes_on_3_12(self):
        with tempfile.TemporaryDirectory() as td:
            lock = str(Path(td) / 'lease.lock')
            env = {'HOME': td}
            on_311 = run_doctor(['--lock-file', lock], env, version_info=(3, 11, 9, 'final', 0))
            python_311 = next(c for c in on_311['checks'] if c['check'] == 'python')
            self.assertEqual(python_311['status'], 'fail')
            self.assertEqual(python_311['reason'], 'python-version')
            self.assertIn('3.12', python_311['remedy'])

            on_312 = run_doctor(['--lock-file', lock], env, version_info=(3, 12, 0, 'final', 0))
            python_312 = next(c for c in on_312['checks'] if c['check'] == 'python')
            self.assertEqual(python_312['status'], 'ok')
            self.assertNotIn('reason', python_312)


class ExplicitLeaseWithoutHomeTests(unittest.TestCase):
    def test_doctor_host_lock_reports_explicit_lease_with_no_home_and_no_passwd_entry(self):
        def no_passwd_entry(uid):
            raise KeyError(uid)
        with tempfile.TemporaryDirectory() as td:
            lock = str(Path(td) / 'lease.lock')
            # No HOME and a uid without a passwd entry: Path.home() cannot resolve.
            report = run_doctor(['--lock-file', lock], {}, getpwuid=no_passwd_entry)
        host_lock = next(c for c in report['checks'] if c['check'] == 'host-lock')
        self.assertEqual(host_lock['selected_by'], '--lock-file')
        self.assertEqual(host_lock['state'], 'free')
        self.assertEqual(host_lock['path'], lock)


class PackageFloorTextTests(unittest.TestCase):
    def package_sentences(self):
        """Sentences of every text file in the package, with a file name for each."""
        skip = {'CHANGELOG.md', 'MANIFEST.sha256'}
        for path in sorted((ROOT / 'skill').rglob('*')):
            if not path.is_file() or path.name in skip or path.suffix in {'.png', '.jpg', '.gz', '.whl', '.tar', '.zip'}:
                continue
            try:
                text = path.read_text(encoding='utf-8')
            except UnicodeDecodeError:
                continue
            # Prose sentences end at a full stop; table cells and paragraphs are separate units.
            for unit in re.split(r'(?<=[.!?])\s+|\s*\|\s*|\n\s*\n', text):
                sentence = ' '.join(unit.split())
                if sentence:
                    yield path.relative_to(ROOT).as_posix(), sentence

    def test_no_package_text_states_a_floor_below_3_12(self):
        found = []
        for name, sentence in self.package_sentences():
            if VALIDATOR_SENTENCE.search(sentence):
                continue
            for pattern, label in FLOOR_BELOW_312:
                if re.search(pattern, sentence, re.I):
                    found.append('%s: %s: %s' % (name, label, sentence[:160]))
        self.assertEqual(found, [], '\n'.join(found))

    def test_the_doctor_remedy_names_3_12(self):
        self.assertIn('Python 3.12', pi_lab.remedy('python-version'))


if __name__ == '__main__':
    unittest.main()
