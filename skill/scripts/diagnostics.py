"""Classify host prerequisite failures into a stable reason code plus a concrete remedy.

A parent agent must not end a session with "could not start". Every blocker
returned here names what failed and the next action the user or agent can take.
"""
from __future__ import annotations
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
import release_contracts  # noqa: E402
import reasons  # noqa: E402


class LabError(RuntimeError):
    """A blocker. `reason` is a code from reasons.TABLE; `remedy` is the next action.

    Without `remedy` the table's default is used when the failure is recorded. A raise site in the
    runner always names a code; one that does not is recorded as `internal-error`. `status` is the word
    of the failure line: a command that had begun to change something says INCOMPLETE instead."""
    status = 'BLOCKED'

    def __init__(self, message: str, reason: str = '', remedy: str = ''):
        super().__init__(message)
        self.reason = reason
        self.remedy = remedy


class ContainerStartError(LabError):
    """A Docker launch refusal with the supervisor receipt and its place in the run."""

    def __init__(self, process, phase, stage):
        reason = process['launch_failure']
        super().__init__(f'Docker could not start {stage}. Inspect its launch and cleanup evidence.',
                         reason, remedy(reason))
        self.process, self.phase, self.stage = process, phase, stage


def failure_text(text, redactor):
    """Remove credentials and endpoint URLs before exposing exception details."""
    text = text.encode('utf-8', 'backslashreplace').decode()
    text = redactor.value(text)
    return re.sub(r'https?://[^\s]+', '<REDACTED>', text, flags=re.IGNORECASE)


# The code of a saved-environment failure that carries a state but no reason of its own.
ENVIRONMENT_STATE_CODES = {'needs-session': 'environment-needs-session', 'no-environment': 'environment-no-environment',
                           'needs-confirmation': 'environment-needs-confirmation', 'broken': 'environment-broken',
                           'invalid-input': 'environment-invalid-input'}

# Every listed code with its default remedy; reasons.py is the one source. `{releases}` is filled
# here, the other placeholders ({name}, {image}) by the caller of `remedy`.
REMEDIES = {row.code: row.remedy.replace('{releases}', release_contracts.describe()) for row in reasons.TABLE}


def remedy(reason: str, **fields) -> str:
    """The table's remedy for a listed code; '' for anything else, such as the word a verdict gives as its reason."""
    text = REMEDIES.get(reason, '')
    try:
        return text.format(**fields)
    except (KeyError, IndexError):
        return text


def default_remedy(reason) -> str:
    """The table's remedy for a listed code with unfilled placeholders shown as <name>; '' for anything else."""
    return re.sub(r'\{(\w+)\}', r'<\1>', REMEDIES.get(reason, '')) if isinstance(reason, str) else ''


def classify_docker_error(text: str) -> str:
    low = (text or '').lower()
    if 'permission denied' in low or 'operation not permitted' in low or 'access is denied' in low:
        return 'docker-permission-denied'
    if 'context' in low and ('not found' in low or 'does not exist' in low):
        return 'docker-context-invalid'
    if any(s in low for s in ('cannot connect to the docker daemon', 'is the docker daemon running',
                              'connection refused', 'no such file or directory', 'error during connect',
                              'docker desktop is not running', 'failed to connect')):
        return 'docker-daemon-unavailable'
    return 'docker-error'


def first_line(text: str, limit: int = 300) -> str:
    for line in (text or '').splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ''
