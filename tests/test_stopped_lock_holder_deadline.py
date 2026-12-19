"""The host deadline holds in a separate supervisor while a stopped helper keeps the stage lock.

The supervisor runs in its own process with a bounded wait, so a supervisor
that stays blocked on the lock is a failure here and not a test that hangs.
"""

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_supervisor_signals as signals

SUPERVISOR = '''
import json, sys
from pathlib import Path
sys.path.insert(0, {scripts!r})
import pi_lab as lab
import resources
resources.install_interrupt_handlers()
run, logs, name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
lab.stream_run(['docker', 'run', '--name', name, 'fixture'], logs, 5, name,
               stage=(run, json.loads(sys.argv[4])), resume_budget=True)
'''


class StoppedLockHolderDeadlineTests(unittest.TestCase):
    def start(self, top, source, *arguments, **options):
        script = top / (options.pop("name") + ".py")
        script.write_text(source.format(scripts=str(signals.SCRIPTS)))
        process = subprocess.Popen([sys.executable, "-B", str(script), *map(str, arguments)],
                                   start_new_session=True, text=True, **options)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()  # SIGKILL also ends a stopped process.
        process.communicate()

    def stop_containers(self, docker):
        for path in docker.state.glob("*.pid"):
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(path.read_text()), signal.SIGKILL)

    def test_container_is_removed_at_the_deadline(self):
        with tempfile.TemporaryDirectory() as scratch:
            top = Path(scratch)
            docker = signals.FakeDocker(top)
            run, desc = signals.prepare_stage(top, timeout_seconds=4)
            holder = self.start(top, signals.STOPPED_HOLDER, run, desc["stage_id"], name="holder",
                                stdout=subprocess.PIPE)
            self.assertEqual(holder.stdout.readline(), "locked\n")
            supervisor = self.start(top, SUPERVISOR, run, top / "logs", "pi-lab-fixture", json.dumps(desc),
                                    name="supervisor", env=docker.environment(), stderr=subprocess.PIPE)
            try:
                _, stderr = supervisor.communicate(timeout=45)
            except subprocess.TimeoutExpired:
                self.fail("The stopped lock holder kept the supervisor from enforcing its deadline")
            finally:
                self.stop_containers(docker)
            self.assertEqual(supervisor.returncode, 0, stderr)
            self.assertIsNone(holder.poll(), "the holder must still hold the lock")
            self.assertIn("rm-done pi-lab-fixture", docker.calls())
            record = json.loads((top / "logs" / "process.json").read_text())
            self.assertTrue(record["timed_out"])
            self.assertTrue(record["cleanup_confirmed"])
            self.assertEqual(record["termination_reason"], "timeout")
            self.assertEqual(record["control_warnings"], ["control_lock_busy"])


if __name__ == "__main__":
    unittest.main()
