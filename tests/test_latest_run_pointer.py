"""`latest` names the run that holds the host lease; real child processes hold the lease, no Docker or keys."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab
import resources
from test_host_lock_holder import LATE_HOLDER, RUN_HOLDER


class LatestRunPointerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.use('first')
        self.children = []
        self.addCleanup(self.stop_children)

    def use(self, name):
        """A results directory and a lease of their own, so one test can start several scenarios."""
        self.lease = self.root / (name + '-lease')
        self.results = self.root / (name + '-results')

    def stop_children(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)

    def environment(self):
        empty = self.root / 'no-tools'
        empty.mkdir(exist_ok=True)
        home = self.root / 'home'
        home.mkdir(exist_ok=True)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(('PI_APP_', 'PI_LAB_')) and k not in ('PI_API_KEY', 'DOCKER_HOST')}
        env.update(PYTHONPATH=str(ROOT / 'scripts'), PYTHONDONTWRITEBYTECODE='1', PATH=str(empty), HOME=str(home))
        return env

    def arguments(self, operation, *extra, results=None):
        project = self.root / 'project'
        project.mkdir(exist_ok=True)
        # A run reads its plan and endpoint file offline before it queues for the lease; no key is read.
        plan, endpoint = self.root / 'plan.json', self.root / 'endpoint.json'
        plan.write_text(json.dumps({'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
                                    'checks': [{'name': 'oracle', 'argv': ['true']}]}))
        endpoint.write_text(json.dumps({'base_url': 'http://example.invalid/v1', 'model': 'fixture-model',
                                        'context_window': 8192, 'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'}))
        return [operation, '--project', str(project), '--endpoint', str(endpoint),
                *(['--plan', str(plan)] if operation == 'run' else []),
                '--results-dir', str(results or self.results), '--platform', 'linux/arm64',
                '--lock-file', str(self.lease), *extra]

    def start(self, code, argv):
        child = subprocess.Popen([sys.executable, '-c', code, *[str(value) for value in argv]], env=self.environment(),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.children.append(child)
        return child

    def line(self, child):
        self.assertTrue(select.select([child.stdout], [], [], 60)[0], 'the helper never reported')
        return child.stdout.readline().strip()

    def cli(self, argv, **named):
        return subprocess.run([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'), *argv], env=self.environment(),
                              capture_output=True, text=True, timeout=120, **named)

    def active_run(self, operation):
        """A real run in another process that holds the lease and has published `latest`."""
        child = self.start(RUN_HOLDER, self.arguments(operation))
        entered = json.loads(self.line(child))
        latest = self.results / 'latest'
        self.assertTrue(latest.is_symlink())
        self.assertEqual(lab.controls.read(latest.resolve() / 'identity.json')['run_id'], entered['run_id'])
        return child, entered, latest.resolve()

    def test_a_busy_run_or_smoke_in_another_process_leaves_latest_on_the_active_run(self):
        for operation in ('run', 'smoke'):
            with self.subTest(operation=operation):
                self.use(operation)
                child, entered, active = self.active_run(operation)
                result = self.cli(self.arguments(operation))
                self.assertEqual(result.returncode, 2, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual((report['status'], report['infrastructure']['reason']), ('BLOCKED', 'host-admission-busy'))
                self.assertIn('BLOCKED [host-admission-busy] phase=admission', result.stderr)
                blocked = Path(report['run_dir'])
                self.assertTrue(blocked.is_dir())
                self.assertNotEqual(blocked, active)
                self.assertNotEqual(report['run_id'], entered['run_id'])
                self.assertEqual((self.results / 'latest').resolve(), active)
                status = self.cli(['status', '--results-dir', str(self.results)])
                self.assertEqual(status.returncode, 0, status.stderr)
                self.assertIn(f'Run Directory: {active}', status.stdout)
                self.assertNotIn(str(blocked), status.stdout)

    def test_a_busy_attempt_creates_no_latest_when_none_existed(self):
        child = self.start(LATE_HOLDER, [self.lease, 'holder-run'])
        self.assertEqual(self.line(child), 'entered')
        result = self.cli(self.arguments('run'))
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['infrastructure']['reason'], 'host-admission-busy')
        self.assertTrue(Path(report['run_dir']).is_dir())
        latest = self.results / 'latest'
        self.assertFalse(latest.is_symlink() or latest.exists())

    def test_a_run_interrupted_while_it_waits_for_the_lease_leaves_latest_alone(self):
        child, entered, active = self.active_run('run')
        waiter = subprocess.Popen([sys.executable, str(ROOT / 'scripts' / 'pi_lab.py'),
                                   *self.arguments('run', '--lock-wait-seconds', '60')], env=self.environment(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.children.append(waiter)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            queued = [p for p in self.results.iterdir() if p.is_dir() and not p.is_symlink() and p != active]
            if queued:
                break
            time.sleep(0.1)
        self.assertTrue(queued, 'the waiting run never created its attempt')
        time.sleep(1)
        self.assertIsNone(waiter.poll(), 'the run did not wait for the lease')
        self.assertEqual((self.results / 'latest').resolve(), active)
        waiter.send_signal(signal.SIGINT)
        stdout, stderr = waiter.communicate(timeout=60)
        self.assertEqual(waiter.returncode, 2, stderr)
        self.assertEqual(json.loads(stdout)['status'], 'INTERRUPTED')
        self.assertEqual((self.results / 'latest').resolve(), active)
        self.assertEqual(lab.controls.read(active / 'identity.json')['run_id'], entered['run_id'])


if __name__ == '__main__':
    unittest.main()
