"""Every container that the runner and the tools start names Docker's built-in seccomp profile."""
import argparse
import ast
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skill/scripts'))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import application_owner_cleanup as cleanup  # noqa: E402
import browser_security  # noqa: E402
import docker_ci  # noqa: E402
import pi_lab as lab  # noqa: E402
import pi_tools_dump  # noqa: E402

OPTION = '--security-opt=seccomp=builtin'
# Where a container is started. A new place is added here once its containers have the option.
STARTS = {
    ('skill/scripts/pi_lab.py', 'docker_args'), ('skill/scripts/egress.py', '_container'),
    ('skill/scripts/application_client.py', 'start'), ('tools/docker_ci.py', 'container'), ('tools/pi_tools_dump.py', 'start'),
    ('tools/qualification/parallel.py', 'start'), ('tools/qualification/pi_release.py', 'start')}
# These two write down how an earlier version started its helper, to compare a record with it. They start nothing.
RECORDED = {('skill/scripts/application_owner_legacy_launchers.py', name) for name in ('_direct_command', '_artifact_command')}


def words(node):
    """The leading elements of a list, a tuple or a call: a constant as its value, anything else as None."""
    items = node.args if isinstance(node, ast.Call) else node.elts
    return [item.value if isinstance(item, ast.Constant) else None for item in items]


def is_start(node):
    """Whether an expression is the command of a `docker run` or `docker create`, with at least one option."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and re.match(r'docker (container )?(run|create) -', node.value) is not None
    if isinstance(node, ast.Call):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
        found = ['docker', *words(node)] if name.strip('_') == 'docker' else []
    else:
        found = words(node) if isinstance(node, (ast.List, ast.Tuple)) else []
    if found[:1] != ['docker'] or len(found) < 3:
        return False
    rest = found[2:] if found[1] == 'container' else found[1:]
    # A computed verb counts when options follow it: `['docker', *verb, '--name', name]`.
    return rest[0] in ('run', 'create') and len(rest) > 1 or rest[0] is None and any(
        isinstance(word, str) and word.startswith('--') for word in rest[1:])


def starts(text):
    """{name of the function: whether its body names the option} for every function that has the command of a start."""
    found = {}

    def visit(node, function, inner):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function, inner = node.name, node
        if is_start(node):
            names = {item.value for item in ast.walk(inner) if isinstance(item, ast.Constant)}
            names |= {item.attr for item in ast.walk(inner) if isinstance(item, ast.Attribute)}
            found[function] = found.get(function, True) and bool(names & {OPTION, 'BUILTIN', 'docker_options'})
        for child in ast.iter_child_nodes(node):
            visit(child, function, inner)
    tree = ast.parse(text)
    visit(tree, '', tree)
    return found


class SourceTests(unittest.TestCase):
    def test_every_place_that_starts_a_container_names_the_profile(self):
        found = {}
        for folder in ('skill', 'tools'):
            for path in sorted((ROOT / folder).rglob('*.py')):
                name = path.relative_to(ROOT).as_posix()
                found.update({(name, function): named for function, named in starts(path.read_text(encoding='utf-8')).items()})
        self.assertEqual(set(found), STARTS | RECORDED)
        self.assertEqual({place for place, named in found.items() if not named}, RECORDED)

    def test_no_other_file_starts_a_container(self):
        for folder in ('skill', 'tools', '.github'):
            for path in sorted((ROOT / folder).rglob('*')):
                if path.is_file() and path.suffix in ('.sh', '.yml', '.yaml', '.mjs', '.js', '.ts'):
                    with self.subTest(path=path.name):
                        self.assertNotRegex(path.read_text(encoding='utf-8'), r'docker (container )?(run|create)\b')

    def test_the_search_sees_the_forms_that_a_start_can_have(self):
        for form in ("['docker', 'run', '--rm', image]", "('docker', 'create', image)", "['docker', 'container', 'run', '--rm', image]",
                     "['docker', *verb, '--name', name]", "docker('run', '--rm', image)", "self._docker('create', image)",
                     "'docker run --rm image'.split()"):
            with self.subTest(form=form):
                self.assertEqual(starts(f'def new():\n    return {form}\n'), {'new': False})
                self.assertEqual(starts(f'def new():\n    x = {OPTION!r}\n    return {form}\n'), {'new': True})
        for other in ("argv[:2] == ['docker', 'run']", "['docker', *argv]", "['docker', 'network', 'create', name]",
                      "['docker', 'buildx', 'create', '--name', name]", "['docker', 'rm', '-f', name]"):
            with self.subTest(other=other):
                self.assertEqual(starts(f'def new():\n    return {other}\n'), {})


def profiles(argv):
    """Every seccomp profile that a command line names, in either form of the option."""
    return ([value.split('=', 2)[2] for value in argv if value.startswith('--security-opt=seccomp')]
            + [argv[i + 1].split('=', 1)[1] for i, value in enumerate(argv) if value == '--security-opt' and argv[i + 1].startswith('seccomp')])


class ArgumentTests(unittest.TestCase):
    def test_a_stage_names_one_profile_with_and_without_the_browser_policy(self):
        with tempfile.TemporaryDirectory() as temporary:
            top = Path(temporary)
            for policy in browser_security.POLICIES:
                args = argparse.Namespace(platform='linux/arm64', uid=1000, gid=1000, memory='2g', cpus=2, pids_limit=512,
                                          allow_browser_no_sandbox=False, software_webgl=False, profile='browser',
                                          browser_sandbox_policy=policy, native_platform='linux/arm64')
                argv = lab.docker_args(args, 'image', top / 'workspace', top / 'control', top / 'state', 'name', 'none')
                expected = 'builtin' if policy == 'docker-default' else str(browser_security.ROOT / 'assets/security/chromium-userns.json')
                self.assertEqual(profiles(argv), [expected])
                self.assertLess(argv.index('--security-opt' if policy != 'docker-default' else OPTION), argv.index('image'))

    def test_the_tools_name_the_profile(self):
        done = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(docker_ci.subprocess, 'run', return_value=done) as run:
            docker_ci.container('image', 'linux/arm64', Path(temporary), {'cpus': 1, 'memory': '1g', 'pids': 64}, ['true'], 5)
            pi_tools_dump.start('image', arguments=[], timeout=5)
        started = [call.args[0] for call in run.call_args_list if call.args[0][:2] == ['docker', 'run']]
        self.assertEqual([profiles(argv) for argv in started], [['builtin'], ['builtin']])


class RecordTests(unittest.TestCase):
    def test_a_recorded_launch_is_valid_with_and_without_the_option(self):
        record = {'container': 'pi-fixture', 'image': 'sha256:' + 'a' * 64, 'launch_id': 'launch', 'registry': 'registry',
                  'mounts': [], 'application_helper': True}
        argv = ['docker', 'run', '--name', 'pi-fixture', '--label', cleanup.ownership.LABEL + '=launch',
                '--label', cleanup.ownership.REGISTRY_LABEL + '=registry', '--security-opt=no-new-privileges=true', record['image'],
                '/opt/pi-application/runtime/application_client_service.py']
        cleanup.validate_launcher_arguments(argv, record)
        cleanup.validate_launcher_arguments(argv[:2] + [OPTION] + argv[2:], record)
        with self.assertRaises(cleanup.ownership.RegistryError):
            cleanup.validate_launcher_arguments(argv[:2] + ['--security-opt=seccomp=unconfined'] + argv[2:], record)


if __name__ == '__main__':
    unittest.main()
