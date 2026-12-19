"""A campaign tool started with SIGINT ignored, as by a shell background job, still exits 130."""

import errno
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

QUALIFICATION = Path(__file__).resolve().parents[1] / "tools" / "qualification"


def ignore_sigint():
    """Runs in the forked child before exec, as a shell does for a background job."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


class CampaignToolInterruptTests(unittest.TestCase):
    def interrupted(self, tool, arguments, fifo):
        """Start the tool, send exactly one SIGINT once it reads fifo, and return its exit status and stderr."""
        os.mkfifo(fifo)
        process = subprocess.Popen(
            [sys.executable, "-B", str(QUALIFICATION / tool), *map(str, arguments)],
            preexec_fn=ignore_sigint, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        writer = None
        try:
            # A FIFO opens for writing without blocking only once a reader has
            # opened it. The tool is then inside main() and stays there, because
            # nothing is ever written.
            deadline = time.monotonic() + 60
            while writer is None:
                try:
                    writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                except OSError as exc:
                    if exc.errno != errno.ENXIO:
                        raise
                    if process.poll() is not None:
                        self.fail("The tool ended early: " + process.stderr.read())
                    self.assertLess(time.monotonic(), deadline, "the tool never read its input")
                    time.sleep(0.02)
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # Python only notes a signal and raises it after the current
                # call. One that arrives just before the read starts does not
                # wake it, so end the read. The noted interrupt still comes
                # before anything the tool does with the empty input. Repeating
                # the signal instead would hide a tool that loses the first one.
                os.close(writer)
                writer = None
            try:
                _, stderr = process.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                self.fail("The tool did not end")
            return process.returncode, stderr
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stderr.close()
            if writer is not None:
                os.close(writer)

    def test_pi_release(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            self.assertEqual(
                self.interrupted("pi_release.py", ["status", "--evidence", root], root / "state.json"),
                (130, "INTERRUPTED\n"),
            )

    def test_parallel(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            arguments = ["freeze", "--root", root / "new", "--images", root / "images.json",
                         "--endpoint", root / "endpoint.json", "--session", "fixture"]
            self.assertEqual(
                self.interrupted("parallel.py", arguments, root / "images.json"), (130, "INTERRUPTED\n"))
            self.assertFalse((root / "new").exists())

    def test_indexed(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            # inspect checks the manifest hash first and then hashes worker.json.
            (root / "manifest.json").write_text("{}")
            (root / "integrity.json").write_text(
                json.dumps({"manifest_sha256": hashlib.sha256(b"{}").hexdigest(), "worker_sha256": ""}))
            self.assertEqual(
                self.interrupted("indexed.py", ["inspect", "--root", root], root / "worker.json"),
                (130, "INTERRUPTED\n"),
            )


if __name__ == "__main__":
    unittest.main()
