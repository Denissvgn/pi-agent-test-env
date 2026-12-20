"""The tests of the defaults name no release by hand: after the adoption of an invented next Pi release in a copy of the
repository they still pass, with the built-in image named after the new release.

Same machinery as tests/test_pi_release_adopt.py (the real intake against the synthetic upstream, then `apply`); the copy
is deleted with the test and nothing contacts a network or Docker.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import test_pi_release_adopt as base  # noqa: E402  (puts tools and skill/runtime on the path)

REPOSITORY = base.REPOSITORY
MODULES = ('test_cli_defaults', 'test_cli_defaults_edges')


class AdoptionKeepsTheTestsGreen(base.AdoptionFixture):
    def setUp(self):
        super().setUp()
        for name in ('tests', 'tools'):
            target = self.root / name
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(REPOSITORY / name, target, ignore=shutil.ignore_patterns('__pycache__', 'test_cli_defaults_adoption.py'))
        for name in ('changes',):
            shutil.copytree(REPOSITORY / name, self.root / name, ignore=shutil.ignore_patterns('__pycache__'))

    def test_the_modules_of_the_defaults_pass_after_an_adoption(self):
        packet = self.packet()
        self.command('apply', '--intake', packet)
        newest = base.TARGET
        self.assertNotEqual(newest, base.BASE)
        environment = {key: value for key, value in os.environ.items() if not key.startswith('PI_LAB_')}
        environment.update(PYTHONDONTWRITEBYTECODE='1')
        done = subprocess.run([sys.executable, '-m', 'unittest', *(f'tests.{name}' for name in MODULES)], cwd=self.root,
                              env=environment, capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        probe = subprocess.run([sys.executable, '-c', 'import sys;sys.path.insert(0,"skill/scripts");import pi_lab;print(pi_lab.DEFAULT_IMAGE)'],
                               cwd=self.root, env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(probe.stdout.strip(), f'pi-agent-tests:core-{newest}')


if __name__ == '__main__':
    unittest.main()
