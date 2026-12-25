"""The scratch folder of the image probe: a system that refuses to remove it does not fail a probe that is over.

Docker is mocked or replaced by the fake of tests/fake_docker.py, and `os.rmdir` is refused for the name `outbox`
only, the folder that the probe mounts writable. HOME is a temporary directory."""
import contextlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock
import uuid

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent / 'skill'
sys.path[:0] = [str(TESTS), str(ROOT / 'scripts'), str(ROOT / 'runtime')]
import fake_docker  # noqa: E402
import pi_lab as lab  # noqa: E402
import release_contracts  # noqa: E402

REAL_RMDIR = os.rmdir
# What a refusal leaves of one probe folder: the refused folder and its parent, both empty of files.
LEFT = ['control', 'control/outbox']
# The same refusal in a process of its own, installed before the program starts.
REFUSING = '''
import os, shutil
real = os.rmdir
def rmdir(path, *args, **kwargs):
    if os.path.basename(os.fspath(path)) == 'outbox':
        raise PermissionError(13, 'Permission denied', os.fspath(path))
    return real(path, *args, **kwargs)
os.rmdir = rmdir
'''


def capabilities():
    """What the helper reports for an image that passes the admission of its validator, as the fake docker says it."""
    release = fake_docker.RELEASE
    selected = release_contracts._selected(release)
    pins = {field: ([selected[field]['version']] if selected[field] else []) for field in release_contracts.VALIDATOR_PACKAGES}
    return {'pi': release, 'validators': pins, 'chromium_path': '/usr/bin/chromium'}


class ProbeFolder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        (self.top / 'home').mkdir()
        environment = mock.patch.dict(os.environ, {'HOME': str(self.top / 'home')})
        environment.start()
        self.addCleanup(environment.stop)
        self.refused = []

    def scratch(self, args):
        if getattr(args, '_parallel_session', None):
            return args._attempt_root / 'image-probe-work'
        return self.top / 'home/.cache/pi-agent-test-env'

    def arguments(self, parallel=False):
        args = lab.parser().parse_args(['run', '--platform', 'linux/arm64'])
        args._attempt_root = self.top / ('parallel-run' if parallel else 'run')
        args._attempt_root.mkdir(exist_ok=True)
        args._attempt_identity = {'run_id': str(uuid.uuid4()), 'attempt_id': str(uuid.uuid4())}
        args._parallel_session = object() if parallel else None
        return args

    def left(self, args):
        """The entries of every probe folder that stayed, one list for each."""
        return [sorted(str(path.relative_to(folder)) for path in folder.rglob('*'))
                for folder in sorted(self.scratch(args).glob('probe-*'))]

    @contextlib.contextmanager
    def refusing(self):
        def rmdir(path, *args, **kwargs):
            if os.path.basename(os.fspath(path)) == 'outbox':
                self.refused.append(path)
                raise PermissionError(13, 'Permission denied', os.fspath(path))
            return REAL_RMDIR(path, *args, **kwargs)
        with mock.patch.object(os, 'rmdir', rmdir):
            yield

    def probe(self, args, exit_code=0, interrupt=False):
        def stream(argv, logs, timeout, name):
            logs.mkdir()
            lab.save(logs / 'process.json', {'exit_code': 130 if interrupt else exit_code, 'cleanup_confirmed': True})
            (logs / 'stderr.log').write_text('the helper failed')
            (logs / 'stdout.jsonl').write_text(json.dumps(capabilities()))
            if interrupt:
                raise KeyboardInterrupt
            return {'exit_code': exit_code, 'cleanup_confirmed': True}
        with mock.patch.object(lab, 'image_info', return_value={'id': 'sha256:' + 'a' * 64}), \
                mock.patch.object(lab, 'trusted_runtime', return_value=self.top / 'runtime'), \
                mock.patch.object(lab, 'docker_args', return_value=['synthetic-probe']), \
                mock.patch.object(lab, 'stream_run', side_effect=stream):
            return lab.probe_image(args, 'fixture')

    def receipts(self, args):
        return [json.loads(path.read_text()) for path in (args._attempt_root / 'image-probes').glob('*.json')]

    def test_a_finished_probe_returns_what_it_returns_without_the_refusal(self):
        for parallel in (False, True):
            with self.subTest(parallel=parallel):
                args = self.arguments(parallel)
                expected = self.probe(args)
                with self.refusing():
                    self.assertEqual(self.probe(args), expected)
                self.assertTrue(self.refused, 'the removal was never refused')
                self.assertEqual(self.left(args), [LEFT])
                outbox = next(self.scratch(args).glob('probe-*')) / 'control/outbox'
                self.assertEqual((stat.S_IMODE(outbox.stat().st_mode), list(outbox.iterdir())), (0o700, []))
                # A later probe makes a folder of its own, is not disturbed and leaves nothing more.
                self.assertEqual(self.probe(args), expected)
                self.assertEqual(self.left(args), [LEFT])
                self.refused.clear()

    def test_a_failed_probe_keeps_its_own_reason(self):
        args = self.arguments()
        with self.refusing(), self.assertRaises(lab.LabError) as caught:
            self.probe(args, exit_code=1)
        self.assertEqual(caught.exception.reason, 'image-probe-failed')
        self.assertTrue(self.refused, 'the removal was never refused')
        self.assertEqual(self.left(args), [LEFT])

    def test_an_interrupt_stays_an_interrupt_and_the_receipt_is_written(self):
        args = self.arguments()
        with self.refusing(), self.assertRaises(KeyboardInterrupt):
            self.probe(args, interrupt=True)
        self.assertTrue(self.refused, 'the removal was never refused')
        receipt, = self.receipts(args)
        self.assertEqual(receipt['process'], {'exit_code': 130, 'cleanup_confirmed': True})
        self.assertEqual(self.left(args), [LEFT])

    def test_without_a_refusal_nothing_stays(self):
        for parallel in (False, True):
            args = self.arguments(parallel)
            for name, outcome in (('finished', {}), ('failed', {'exit_code': 1}), ('interrupted', {'interrupt': True})):
                with self.subTest(name, parallel=parallel):
                    with contextlib.suppress(lab.LabError, KeyboardInterrupt):
                        self.probe(args, **outcome)
                    self.assertEqual(list(self.scratch(args).iterdir()), [])

    def test_ensure_image_ends_as_it_does_without_the_refusal(self):
        _, _, environment = fake_docker.install(self.top)
        command = ['ensure-image', '--image', 'pi-agent:fixture', '--platform', 'linux/arm64', '--policy', 'reuse',
                   '--format', 'json']
        results = []
        for prelude in ('', REFUSING):
            done = fake_docker.run_command_line(command, home=self.top / 'home', environment=environment, prelude=prelude)
            results.append((done.returncode, done.stdout, done.stderr))
        self.assertEqual(results[0][0], 0, results[0][2])
        self.assertEqual(results[1], results[0])
        # The second command really met the refusal: its folder is the one thing that stayed.
        folder, = (self.top / 'home/.cache/pi-agent-test-env').glob('probe-*')
        self.assertEqual(sorted(str(path.relative_to(folder)) for path in folder.rglob('*')), LEFT)


if __name__ == '__main__':
    unittest.main()
