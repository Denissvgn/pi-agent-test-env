"""Every image the Dockerfile or pi_lab.py names carries a digest, whatever its repository."""

import ast
import re
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skill"
sys.path.insert(0, str(SKILL / "scripts"))
import pi_lab as lab

PINNED = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}")
NAME_AND_TAG = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[0-9]+/[a-z0-9._/-]+)?:[A-Za-z0-9_][A-Za-z0-9_.-]*")
# The local name a build gives its result, and a host alias. Neither is pulled.
NOT_A_SOURCE = {lab.DEFAULT_IMAGE, "host.docker.internal:host-gateway"}


def dockerfile_sources(text):
    """Images a build reads: FROM, --from, a mount's from and the syntax directive; not stage names."""
    sources, stages = re.findall(r"(?im)^#\s*syntax\s*=\s*(\S+)", text), set()
    joined = re.sub(r"\\\n", " ", re.sub(r"(?m)^\s*#.*\n?", "", text))
    for line in joined.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0].upper() == "FROM":
            image, *rest = [word for word in words[1:] if not word.startswith("--")]
            sources.append(image)
            if len(rest) == 2 and rest[0].upper() == "AS":
                stages.add(rest[1].lower())
        sources += re.findall(r"--from=([^\s,]+)", line)
        for mount in re.findall(r"--mount=(\S+)", line):
            sources += re.findall(r"(?:^|,)from=([^,\s]+)", mount)
    return [source for source in sources if source.lower() not in stages and not source.isdigit()]


def named_by_tag(source):
    """String literals of a Python source that are a whole name:tag reference."""
    return {node.value for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME_AND_TAG.fullmatch(node.value)}


class ImageReferenceTests(unittest.TestCase):
    def test_dockerfile_reads_only_the_base_argument_or_pinned_images(self):
        text = (SKILL / "docker" / "Dockerfile").read_text()
        sources = dockerfile_sources(text)
        self.assertIn("${BASE_IMAGE}", sources)
        for source in sources:
            self.assertTrue(source == "${BASE_IMAGE}" or PINNED.fullmatch(source), source)
        # The argument has no default, so it cannot bring a tag back in.
        self.assertEqual(re.findall(r"(?m)^\s*ARG\s+BASE_IMAGE\b.*$", text), ["ARG BASE_IMAGE"])

    def test_pi_lab_names_no_image_by_tag(self):
        source = (SKILL / "scripts" / "pi_lab.py").read_text()
        self.assertEqual(named_by_tag(source) - NOT_A_SOURCE, set())

    def test_every_way_to_name_an_image_is_seen(self):
        text = ("# syntax=docker/dockerfile:1\nFROM golang:1.22 AS build\nFROM build\n"
                "COPY --from=build /a /a\nCOPY --from=alpine/git:2 \\\n  /b /b\n"
                "RUN --mount=type=bind,from=python:3.12,target=/c true\n")
        self.assertEqual(dockerfile_sources(text),
                         ["docker/dockerfile:1", "golang:1.22", "alpine/git:2", "python:3.12"])
        self.assertEqual(named_by_tag("image = 'localhost:5000/tool:1'\nnote = 'see: this'\n"),
                         {"localhost:5000/tool:1"})


if __name__ == "__main__":
    unittest.main()
