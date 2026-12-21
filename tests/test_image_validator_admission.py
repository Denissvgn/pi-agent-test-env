"""ensure-image admits no image, new or existing, whose installed validator differs from the pinned one.

Docker is mocked. Only the answer of the capability probe is synthetic.
"""

import contextlib
import copy
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1] / "skill"
sys.path[:0] = [str(SKILL / "scripts"), str(SKILL / "runtime")]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract_fixture
import pi_lab as lab
import release_contracts

RELEASE = release_contracts.RELEASES[-1]


def probed(**versions):
    entry = release_contracts.entry(RELEASE)
    validators = {field: [entry[field]["version"]] if entry[field] else []
                  for field in release_contracts.VALIDATOR_PACKAGES}
    return {"id": "sha256:unit", "repo_digests": [],
            "capabilities": contract_fixture.capabilities(pi=RELEASE, validators={**validators, **versions})}


class ValidatorAdmissionTests(unittest.TestCase):
    def ensure(self, policy, image):
        """Run ensure-image as the CLI does; return its exit code, stderr and whether a receipt exists."""
        with tempfile.TemporaryDirectory() as scratch:
            receipt = Path(scratch).resolve() / "receipt.json"
            argv = ["ensure-image", "--policy", policy, "--platform", "linux/arm64", "--uid", "1000",
                    "--pi-version", RELEASE, "--lock-file", str(receipt.with_name("lease")), "--receipt", str(receipt)]
            stderr = io.StringIO()
            with mock.patch.object(lab, "require_host", return_value={}), \
                 mock.patch.object(lab, "limited_build", return_value={"argv": ["fixture"]}), \
                 mock.patch.object(lab, "probe_image", side_effect=lambda *_: copy.deepcopy(image)), \
                 contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                code = lab.cli(argv)
            return code, stderr.getvalue(), receipt.exists()

    def test_the_pinned_versions_are_admitted(self):
        for policy in ("build", "reuse"):
            with self.subTest(policy=policy):
                code, stderr, receipt = self.ensure(policy, probed())
                self.assertEqual((code, receipt), (0, True), stderr)

    def test_a_built_image_with_another_version_is_refused_without_a_receipt(self):
        pinned = [field for field in release_contracts.VALIDATOR_PACKAGES if release_contracts.entry(RELEASE)[field]]
        self.assertIn("typebox", pinned)
        for field in pinned:
            with self.subTest(package=field):
                code, stderr, receipt = self.ensure("build", probed(**{field: ["0.0.1"]}))
                self.assertNotEqual(code, 0)
                self.assertIn("image-incompatible", stderr)
                self.assertIn("0.0.1", stderr)
                self.assertFalse(receipt)

    def test_an_existing_image_with_another_version_is_not_reused(self):
        code, stderr, receipt = self.ensure("reuse", probed(typebox=["0.0.1"]))
        self.assertNotEqual(code, 0)
        self.assertIn("0.0.1", stderr)
        self.assertFalse(receipt)


if __name__ == "__main__":
    unittest.main()
