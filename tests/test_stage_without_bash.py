"""The built-in prompt of a stage without bash says what the stage can do; every other stage keeps its text."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skill/runtime'))
sys.path.insert(0, str(ROOT / 'skill/scripts'))
import pi_lab as lab
import release_contracts
import worker

READER = ['read', 'grep', 'find', 'ls']
COMMANDS = ('node', 'npm', 'python3', 'git', 'bash', 'rg')
BROWSER = '/usr/bin/chromium'
# The whole prompt of a stage with bash. A change here changes what every implementer is told.
WITH_BASH = '''=== ENVIRONMENT CAPABILITIES MANIFEST ===
{
  "schema": 1,
  "configured_platform": "linux/arm64",
  "observed_architecture": "arm64",
  "host_platform": "linux/arm64",
  "cwd": "/workspace",
  "workspace": {
    "path": "/workspace",
    "access": "%(access)s"
  },
  "configured_root_read_only": true,
  "writable_locations": [%(writable)s
    "/pi-state",
    "/opt/pi-control/outbox"
  ],
  "temporary_directory": "/pi-state/tmp",
  "network": {
    "mode": "bridge",
    "external_routing": "unverified",
    "destination_allowlist": false
  },
  "pi_startup_network_disabled": true,
  "available_commands": [
    "node",
    "npm",
    "python3",
    "git",
    "bash",
    "rg"
  ],
  "chromium_path": "/usr/bin/chromium",
  "pi_tools": [
%(tools)s
  ],
  "package_installation_policy": "disallowed_in_agent",
  "bash_guard": "additional pattern filter; not a shell parser or general confinement proof"
}
The configured OS/mount boundary permits only the listed writable locations. The project access mode applies to the whole mount; cwd is not a subtree sandbox. PI_OFFLINE disables Pi startup network work, independently of Docker routing. Command discovery does not prove a functional application/browser test. Use existing toolchains and $TMPDIR; report missing requirements. Do not install packages, invoke Docker/other agents or change the selected endpoint.
==========================================

Work only on the task below. The project root is /workspace; your starting directory is /workspace. Work on the project within its configured access mode. Runtime temporary files use $TMPDIR. The Linux root filesystem is read-only. Write temporary files under $TMPDIR. Do not install operating-system packages; report a missing environment requirement. Do not invoke Docker, other agents, or another model endpoint. Do not weaken container or browser isolation. Use real available tools and run the required tests; do not mock the model, fabricate traces, or call an unrun test passed. If blocked, describe the exact command, exit status and missing prerequisite. %(protection)sFinal answer: changes, executed tests, results, and unresolved limitations.

Do the task.'''


def prompt(tools, access='rw', protected=('tests',)):
    """The text that the worker sends for one stage in a container with every command and a browser."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / 'inbox').mkdir(), (root / 'outbox').mkdir()
        (root / 'stage.json').write_text(json.dumps({'schema': 2, 'protected_paths': list(protected)}))
        task = {'pi_release': '1.2.0', 'release_contract': release_contracts.identity('1.2.0'), 'tools': tools,
                'max_turns': 1, 'max_total_tokens': 1000, 'timeout_seconds': 20, 'session_id': 'fixture',
                'prompt': 'Do the task.', 'cwd': '.'}
        env = {'PI_CODING_AGENT_DIR': str(root / 'agent'), 'PI_LAB_STAGE_CONTEXT': str(root / 'stage.json'),
               'PI_LAB_STAGE_ACCESS': access, 'PI_LAB_NETWORK_MODE': 'bridge', 'PI_LAB_ROOT_READONLY': '1',
               'PI_LAB_RUNTIME_PATH': '/pi-state', 'TMPDIR': '/pi-state/tmp', 'PI_OFFLINE': '1',
               'CONTAINER_ARCH': 'linux/arm64', 'HOST_ARCH': 'linux/arm64', 'PATH': os.environ['PATH']}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(worker, 'execute', return_value='1.2.0'), \
             mock.patch.object(worker, 'select_cwd', return_value='/workspace'), \
             mock.patch.object(worker, 'control_dirs', return_value=(root / 'inbox', root / 'outbox')), \
             mock.patch.object(worker.platform, 'machine', return_value='aarch64'), \
             mock.patch.object(worker.shutil, 'which', side_effect=lambda name: '/usr/bin/' + name if name in COMMANDS else None), \
             mock.patch.object(worker, 'chromium_path', return_value=BROWSER), \
             mock.patch.object(worker, 'model_configuration', return_value=({}, {}, [], {})), \
             mock.patch.object(worker, 'agent_pi_arguments', return_value=[sys.executable, '-c', 'import sys; sys.stdin.read()']):
            worker.agent({'model': 'fixture-model'}, task)
        return (root / 'effective-prompt.txt').read_text()


def manifest(text):
    return json.JSONDecoder().raw_decode(text, text.index('{'))[0]


class StageWithBashTests(unittest.TestCase):
    def test_the_whole_text_is_unchanged(self):
        for tools in (['bash'], ['read', 'bash'], ['read', 'bash', 'edit', 'write', 'grep', 'find', 'ls']):
            for access in ('rw', 'ro'):
                with self.subTest(tools=tools, access=access):
                    expected = WITH_BASH % {'access': access, 'writable': '\n    "/workspace",' if access == 'rw' else '',
                                            'tools': ',\n'.join(f'    "{name}"' for name in tools),
                                            'protection': worker.protection_notice(['tests'], access)}
                    self.assertEqual(prompt(tools, access), expected)

    def test_a_task_without_a_tool_list_counts_as_one_with_bash(self):
        self.assertFalse(worker.without_bash({}))


class StageWithoutBashTests(unittest.TestCase):
    FILE_TOOL_SETS = (['read', 'write'], ['read', 'edit', 'ls'], ['read', 'write', 'edit'])
    TOOL_SETS = (READER, ['read'], ['read', 'fixture_lookup'], [], *FILE_TOOL_SETS)

    def test_it_is_told_that_it_cannot_run_anything_and_that_this_is_intended(self):
        for tools in self.TOOL_SETS:
            for access in ('rw', 'ro'):
                with self.subTest(tools=tools, access=access):
                    text = prompt(tools, access)
                    self.assertIn('You cannot run commands or tests in this stage. That is intended', text)
                    self.assertIn('judge by reading', text)
                    self.assertIn('Never report a command or a test as run.', text)
                    self.assertIn('what was not run', text)
                    self.assertTrue(text.endswith('unresolved limitations.\n\nDo the task.'))

    def test_only_stages_that_can_write_are_told_not_to_mock_the_model_or_fabricate_traces(self):
        notice = 'Do not mock the model or fabricate traces. '
        for tools in self.TOOL_SETS:
            for access in ('rw', 'ro'):
                with self.subTest(tools=tools, access=access):
                    text = prompt(tools, access)
                    if tools in self.FILE_TOOL_SETS:
                        self.assertIn('Never report a command or a test as run. ' + notice, text)
                        self.assertEqual(text.count(notice), 1)
                    else:
                        self.assertNotIn(notice, text)

    def test_nothing_names_a_command_or_asks_for_a_test_run(self):
        for tools in self.TOOL_SETS:
            for access in ('rw', 'ro'):
                with self.subTest(tools=tools, access=access):
                    text = prompt(tools, access)
                    for phrase in ('run the required tests', 'find a shell', 'exit status', 'executed tests',
                                   'toolchain', 'Docker', 'outbox', BROWSER):
                        self.assertNotIn(phrase, text)
                    for name in COMMANDS:
                        self.assertNotRegex(text, rf'\b{name}"|\b{name}\b(?!_guard)')
                    facts = manifest(text)
                    self.assertEqual((facts['available_commands'], facts['chromium_path'], facts['bash_guard']), ([], None, None))
                    self.assertEqual(facts['pi_tools'], tools)

    def test_the_manifest_keeps_its_fields(self):
        self.assertEqual(list(manifest(prompt(READER, 'ro'))), list(manifest(prompt(['bash'], 'ro'))))

    def test_only_the_places_that_write_and_edit_reach_are_named(self):
        for tools in self.TOOL_SETS:
            for access in ('rw', 'ro'):
                with self.subTest(tools=tools, access=access):
                    places = []
                    if tools in self.FILE_TOOL_SETS:
                        places = ['/workspace', '/pi-state/tmp'] if access == 'rw' else ['/pi-state/tmp']
                    text = prompt(tools, access)
                    facts = manifest(text)
                    self.assertEqual(facts['workspace'], {'path': '/workspace', 'access': access})
                    self.assertEqual(facts['writable_locations'], places)
                    self.assertEqual(facts['temporary_directory'], '/pi-state/tmp' if places else None)
                    self.assertEqual('You can write files only below ' + ' and '.join(places) in text, bool(places))
                    self.assertEqual('/pi-state' in text, bool(places))

    def test_the_protected_paths_are_still_named(self):
        for tools in self.TOOL_SETS:
            for access in ('rw', 'ro'):
                with self.subTest(tools=tools, access=access):
                    notice = ('Do not modify these protected paths of the project, anything below them or the targets '
                              'of links there: "tests". ')
                    if access == 'rw':
                        notice += 'You may update other existing tests when the task changes the behavior they describe. '
                    notice += 'Do not modify the acceptance criteria. '
                    self.assertIn(notice, prompt(tools, access))


class CopyLineTests(unittest.TestCase):
    EMPTY = {'classes': {}, 'links_copied': 0, 'included': [], 'refused': [], 'matched': set()}

    def said(self, includes=(), **changes):
        report = {**self.EMPTY, **changes}
        with contextlib.redirect_stderr(io.StringIO()) as text:
            lab.report_copy({'copied': 1}, report, list(includes), {})
        return text.getvalue(), report

    def test_a_copy_with_nothing_to_report_prints_nothing(self):
        self.assertEqual(self.said()[0], '')
        self.assertEqual(self.said(classes={'symbolic link': 0})[0], '')

    def test_every_other_copy_prints_its_line(self):
        for change in ({'classes': {'excluded name': 2}}, {'classes': {'changed during copy': 1}}, {'links_copied': 1},
                       {'included': ['.env.example']}, {'refused': ['k.pem']}):
            with self.subTest(change=change):
                text, report = self.said(**change)
                self.assertEqual(text, lab.snapshot_line(report) + '\n')

    def test_an_unmatched_include_is_still_named(self):
        text = self.said(includes=['nothing'])[0]
        self.assertIn("--include 'nothing': no skipped path matches it", text)
        self.assertNotIn('Snapshot:', text)


if __name__ == '__main__':
    unittest.main()
