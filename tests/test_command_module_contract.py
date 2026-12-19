"""The command-module contract: a broken module is explained, and what a module may rely on.

Local processes only: no Docker, model endpoint or network."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SCRIPTS = ROOT / 'skill' / 'scripts'
for _path in (str(SCRIPTS), str(ROOT / 'skill' / 'runtime'), str(TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import command_modules
import pi_lab
import resources

SAMPLE = 'test_sample_command_module'


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = pi_lab.main(argv)
        except SystemExit as exit_:
            code = exit_.code
    return code, out.getvalue(), err.getvalue()


class NotCallableRegisterTests(unittest.TestCase):
    def test_register_that_is_not_a_function_blocks_the_command_and_names_the_module(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'not_callable_command.py').write_text('register = 5\n', encoding='utf-8')
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PI_LAB_DEBUG': '0',
                   'PYTHONPATH': os.pathsep.join((directory, str(SCRIPTS)))}
            program = ("import sys, command_modules\n"
                       "command_modules.COMMAND_MODULES = ('not_callable_command',)\n"
                       "import pi_lab\n"
                       "sys.exit(pi_lab.cli(['--help']))\n")
            done = subprocess.run([sys.executable, '-c', program], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(done.stdout, '')
        self.assertIn("command module 'not_callable_command'", done.stderr)
        self.assertTrue(done.stderr.startswith('BLOCKED [internal-error]'), done.stderr)
        self.assertNotIn('Traceback', done.stderr)


class VersionOutputTests(unittest.TestCase):
    def test_version_prints_one_line_on_stdout_and_nothing_on_stderr(self):
        expected = json.loads((ROOT / 'skill' / 'skill.json').read_text(encoding='utf-8'))['version']
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        done = subprocess.run([sys.executable, str(SCRIPTS / 'pi_lab.py'), '--version'],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, f'pi-agent-test-env {expected}\n', ''))


class HandlerSeparationTests(unittest.TestCase):
    def test_built_in_command_has_no_handler_and_a_registered_one_does(self):
        with mock.patch.object(command_modules, 'COMMAND_MODULES', (SAMPLE,)):
            parser = pi_lab.parser()
        built_in = parser.parse_args(['validate-agent-profile', '--agent-profile', 'x'])
        self.assertIsNone(getattr(built_in, 'handler', None))
        registered = parser.parse_args(['sample-greet'])
        self.assertTrue(callable(registered.handler))

    def test_registered_handler_runs_instead_of_the_built_in_dispatch(self):
        with mock.patch.object(command_modules, 'COMMAND_MODULES', (SAMPLE,)), \
                mock.patch.object(pi_lab, 'dispatch', side_effect=AssertionError('built-in dispatch ran')), \
                mock.patch.object(pi_lab, 'run_suite', side_effect=AssertionError('built-in dispatch ran')):
            code, out, _ = run_main(['sample-greet', '--name', 'pi'])
        self.assertEqual((code, out), (0, 'hello pi\n'))


class ModuleArgumentTests(unittest.TestCase):
    def test_module_options_are_parsed_and_rejected_by_the_module_parser(self):
        with mock.patch.object(command_modules, 'COMMAND_MODULES', (SAMPLE,)):
            args = pi_lab.parser().parse_args(['sample-greet', '--name', 'pi', '--exit-code', '3'])
            self.assertEqual((args.op, args.name, args.exit_code), ('sample-greet', 'pi', 3))
            code, _, err = run_main(['sample-greet', '--exit-code', 'three'])
            self.assertEqual(code, 2)
            self.assertIn('--exit-code', err)
            code, _, err = run_main(['sample-greet', '--no-such-option'])
            self.assertEqual(code, 2)
            self.assertIn('--no-such-option', err)


class DeclarationLayoutTests(unittest.TestCase):
    def test_declaration_is_one_alphabetical_unique_name_per_line(self):
        source = (SCRIPTS / 'command_modules.py').read_text(encoding='utf-8')
        body = source.split('COMMAND_MODULES: tuple[str, ...] = (', 1)[1].split('\n)', 1)[0]
        lines = [line for line in body.splitlines() if line.strip()]
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"^    '[a-z][a-z0-9_]*',$")
        names = [re.match(r"^    '([^']+)',$", line).group(1) for line in lines]
        self.assertEqual(names, sorted(set(names)))
        self.assertEqual(tuple(names), command_modules.COMMAND_MODULES)


class LeaseLabelTests(unittest.TestCase):
    def test_registered_command_name_reaches_the_record_of_a_lease_it_takes(self):
        saved = resources._holder_op, resources._holder_next_run
        self.addCleanup(lambda: (setattr(resources, '_holder_op', saved[0]),
                                 setattr(resources, '_holder_next_run', saved[1])))
        resources._holder_op = resources._holder_next_run = None
        with tempfile.TemporaryDirectory() as directory:
            lease = Path(directory) / 'lease'
            seen = []

            def handler(args):
                with resources.admission_lock(lease):
                    seen.append(json.loads(lease.read_text(encoding='utf-8')))
                return 0

            def register(subparsers):
                subparsers.add_parser('sample-lease').set_defaults(handler=handler)

            module = type(sys)('lease_label_command')
            module.register = register
            with mock.patch.dict(sys.modules, {'lease_label_command': module}), \
                    mock.patch.object(command_modules, 'COMMAND_MODULES', ('lease_label_command',)):
                self.assertEqual(run_main(['sample-lease'])[0], 0)
        self.assertEqual(seen[0].get('op'), 'sample-lease')


class HelperProgramExclusionTests(unittest.TestCase):
    def test_command_modules_are_not_copied_into_the_application_helper(self):
        import application_client_service as service
        listed = [name for name in service.TRUSTED_CODE if 'command_modules' in name]
        self.assertEqual(listed, [])
        for name in command_modules.COMMAND_MODULES:
            self.assertNotIn(f'scripts/{name}.py', service.TRUSTED_CODE)


if __name__ == '__main__':
    unittest.main()
