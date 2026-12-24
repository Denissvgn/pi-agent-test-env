"""The CI step that proves the endpoint-only network on a real engine: where it runs, and that a failed proof fails the job."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/ci'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / 'skill/scripts'))
import egress  # noqa: E402
import egress_proof  # noqa: E402
import test_release_workflow as reader  # noqa: E402

STEP = 'Prove the endpoint-only network on this Docker engine'
PASSED = dict.fromkeys(egress_proof.EXPECTED, True)


def report(status='ok', checks=None, confirmed=True, passed=True):
    return {'status': 'blocked', 'checks': [
        {'check': 'environment', 'status': 'fail'},
        {'check': 'egress-containment', 'status': status, 'detail': 'x', 'cleanup': {'confirmed': confirmed},
         'proof': {'passed': passed, 'incomplete': None, 'checks': PASSED if checks is None else checks}}]}


class JudgeTests(unittest.TestCase):
    def judged(self, text, code=2):
        done = subprocess.CompletedProcess([], code, stdout=text, stderr='')
        output = io.StringIO()
        with mock.patch.object(egress_proof.subprocess, 'run', return_value=done) as run, contextlib.redirect_stdout(output):
            result = egress_proof.main(['--image', 'fixture'])
        self.command = run.call_args
        return result, output.getvalue()

    def test_only_the_row_of_the_proof_decides(self):
        # Doctor ends with 2 on a machine without a saved model environment; that is not the question here.
        code, output = self.judged(json.dumps(report()))
        self.assertEqual(code, 0)
        self.assertIn('egress-containment: contained', output)
        argv, environment = self.command.args[0], self.command.kwargs['env']
        self.assertEqual(argv[2:4], ['doctor', '--egress-proof'])
        self.assertEqual(argv[argv.index('--image') + 1], 'fixture')
        self.assertNotIn('--endpoint', argv)
        self.assertEqual([name for name in environment if name.startswith(('PI_LAB_', 'PI_APP_'))], ['PI_LAB_NO_DEFAULTS'])

    def test_every_other_result_fails_even_when_doctor_ends_with_zero(self):
        rows = report()['checks']
        cases = {'failed row': report(status='fail'), 'skipped row': report(status='skip'),
                 'a failed check': report(checks={**PASSED, 'inside_no_neighbour_canary': False}),
                 'an unknown check': report(checks={**PASSED, 'another': True}),
                 **{'without ' + name: report(checks={key: True for key in PASSED if key != name}) for name in PASSED},
                 'no checks': report(checks={}), 'not passed': report(passed=False), 'left behind': report(confirmed=False),
                 'no row': {'checks': rows[:1]}, 'two rows': {'checks': rows[1:] * 2}, 'no checks at all': {}, 'a list': []}
        for name, value in cases.items():
            with self.subTest(case=name):
                code, output = self.judged(json.dumps(value), code=0)
                self.assertEqual(code, 1)
                self.assertIn('NOT contained', output)
        self.assertEqual(self.judged('')[0], 2)

    def test_the_expected_checks_are_those_of_the_proof(self):
        self.assertEqual(set(egress.evaluate(None, None, 'nonce', None, False)), egress_proof.EXPECTED)
        _, output = self.judged(json.dumps(report(checks={key: True for key in PASSED if key != 'inside_blocked_canary'})))
        self.assertIn('inside_blocked_canary is missing', output)


@unittest.skipUnless(reader.CI.exists(), 'workflow is not in source archives')
class StepTests(unittest.TestCase):
    def setUp(self):
        self.job = reader.jobs(reader.uncommented(reader.CI))['linux']

    def test_it_runs_on_both_native_lanes_with_the_image_that_the_job_built(self):
        self.assertIn('runner: [ubuntu-24.04-arm, ubuntu-24.04]', self.job)
        names = re.findall(r'(?m)^      - name: (.*)$', self.job)
        self.assertEqual(names[:2], ['Build native image', STEP])
        image = re.search(r'-t (\S+) tools/ci', self.job).group(1)
        self.assertEqual(self.body(), f'run: python3 tools/ci/egress_proof.py --image {image}')

    def test_the_job_of_the_step_blocks_a_merge_except_on_amd64(self):
        # A key of the job itself, not of a step: it would make every step of both lanes optional.
        self.assertEqual(re.findall(r'(?m)^ {4}(if|continue-on-error): *(.*)$', self.job),
                         [('continue-on-error', "${{ matrix.runner == 'ubuntu-24.04' }}")])
        required = reader.jobs(reader.uncommented(reader.CI))['ci-ok']
        self.assertIn('linux', reader.needs(required))
        self.assertIn('LINUX: ${{ needs.linux.result }}', required)
        self.assertRegex(required, r'(?m)^ +run: test .*"\$LINUX" = success')

    def body(self):
        """The whole step below its name: nothing in it makes the proof optional or hides its result."""
        return re.search(rf'(?ms)^      - name: {re.escape(STEP)}\n(.*?)(?=^      - )', self.job).group(1).strip()

    def test_a_failed_proof_fails_the_step(self):
        script = self.body().removeprefix('run: ')
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / 'tools/ci').mkdir(parents=True)
            (work / 'skill/scripts').mkdir(parents=True)
            (work / 'tools/ci/egress_proof.py').write_text((ROOT / 'tools/ci/egress_proof.py').read_text())
            for value, code in ((report(), 0), (report(status='fail', passed=False), 1), (None, 2)):
                (work / 'skill/scripts/pi_lab.py').write_text(f'import sys\nprint({json.dumps(value)!r})\nsys.exit(2)\n'
                                                              if value else 'raise SystemExit(2)\n')
                (work / 'step.sh').write_text(script + '\n')
                done = subprocess.run(['bash', '-e', 'step.sh'], cwd=work, capture_output=True, text=True, timeout=60,
                                      env={'PATH': os.path.dirname(sys.executable) + os.pathsep + os.environ.get('PATH', os.defpath),
                                           'HOME': temporary, 'PYTHONDONTWRITEBYTECODE': '1'})
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)


if __name__ == '__main__':
    unittest.main()
