"""The worker's check operation, started as in a container, applies the task's own timeout."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[1] / "skill" / "runtime"

# The container's entry point. Only the change to /workspace, which a host does
# not have, is left out.
WORKER = """
import sys
sys.path.insert(0, sys.argv.pop(1))
import worker
worker.select_cwd = lambda *arguments: None
sys.exit(worker.main())
"""


class WorkerCheckTimeoutTests(unittest.TestCase):
    def test_main_ends_a_check_at_its_timeout_and_records_it(self):
        with tempfile.TemporaryDirectory() as scratch:
            task = Path(scratch) / "task.json"
            # Without the worker's timer the command ends by itself, with status 0.
            task.write_text(json.dumps(
                {"argv": [sys.executable, "-c", "import time; time.sleep(20)"], "timeout_seconds": 1}))
            result = subprocess.run(
                [sys.executable, "-B", "-c", WORKER, str(RUNTIME), "check", "--task", str(task)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 124, result.stderr)
        records = [json.loads(line.split(": ", 1)[1]) for line in result.stderr.splitlines()
                   if line.startswith("PI_LAB_LIMIT: ")]
        self.assertEqual(records, [{"check_timeout": True, "timeout_seconds": 1, "action": "process_group_killed"}])


if __name__ == "__main__":
    unittest.main()
