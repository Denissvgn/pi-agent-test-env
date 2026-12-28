"""MODEL-SERVERS.md copies numbers from the plan, the policy and the code, and shows commands: this keeps them equal.

It also holds every recipe to its rule: each option names a source with the date it was read, and the recipe says that it
is not qualified. Nothing here contacts a server or starts Docker.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
import pi_lab as lab  # noqa: E402
import resources  # noqa: E402

PAGE = (ROOT / 'references' / 'MODEL-SERVERS.md').read_text(encoding='utf-8')
PLAN = json.loads((ROOT / 'assets' / 'python-feature.plan.json').read_text())
POLICY = json.loads((ROOT / 'assets' / 'resources' / 'low-impact.json').read_text())
SOURCE = re.compile(r'\]\(https://[^)\s]+\)[^|]*, 20\d\d-\d\d-\d\d$')


def section(title):
    """The text below a heading, up to the next heading of the same or a higher level."""
    level = title.split(' ', 1)[0]
    rest = PAGE.split('\n' + title + '\n', 1)[1]
    return re.split(rf'^#{{1,{len(level)}}} ', rest, maxsplit=1, flags=re.MULTILINE)[0]


def rows(text):
    """The cells of the table rows of a text, without the heading and the separator."""
    lines = [line for line in text.splitlines() if line.startswith('|')]
    return [[cell.strip() for cell in line[1:-1].split('|')] for line in lines[2:]]


class ModelServersPage(unittest.TestCase):
    def ceiling(self, what):
        return next(row[1] for row in rows(section('## What a first run costs')) if row[0] == what)

    def test_the_ceilings_of_the_demo_run_are_those_of_the_plan(self):
        agents = {agent['name']: agent for agent in PLAN['agents']}
        minutes = [agents['implementer']['timeout_seconds'] // 60, agents['reviewer']['timeout_seconds'] // 60,
                   sum(check['timeout_seconds'] for check in PLAN['checks']) // 60]
        self.assertEqual(self.ceiling('Demo run, time of its stages'),
                         '%d minutes: implementer %d, reviewer %d, checks %d' % (sum(minutes), *minutes))
        tokens = [agents[name]['max_total_tokens'] for name in ('implementer', 'reviewer')]
        self.assertEqual(self.ceiling('Demo run, tokens'), f'{sum(tokens):,}: implementer {tokens[0]:,}, reviewer {tokens[1]:,}')

    def test_the_ceilings_of_the_smoke_and_of_the_build_are_those_of_the_code_and_the_policy(self):
        smoke = re.search(r"'name': 'smoke-agent'.*?'max_turns': (\d+), 'timeout_seconds': (\d+)",
                          (ROOT / 'scripts' / 'pi_lab.py').read_text(encoding='utf-8'), re.DOTALL)
        self.assertEqual(self.ceiling('`smoke`'), f'{int(smoke[2]) // 60} minutes and {smoke[1]} turns for the agent')
        self.assertEqual(self.ceiling('Image build, time'), f'{POLICY["build"]["timeout_seconds"] // 60} minutes for the build step')
        self.assertIn(f'without a policy file it is {resources.DEFAULTS["build"]["timeout_seconds"] // 60} minutes', PAGE)

    def test_the_smallest_docker_allocation_is_the_smallest_that_the_policy_does_not_lower(self):
        cpus, gib = re.search(r'^(\d+) CPUs and (\d+) GiB', section('### The smallest Docker allocation').strip()).groups()

        def lowered(cpus, memory):
            args = argparse.Namespace(resources=str(ROOT / 'assets' / 'resources' / 'low-impact.json'))
            effective = resources.configure(args, {'NCPU': cpus, 'MemTotal': memory})['effective']
            return any(effective[part]['cpus'] < POLICY[part]['cpus'] or
                       resources.memory_bytes(effective[part]['memory']) < resources.memory_bytes(POLICY[part]['memory'])
                       for part in ('runtime', 'build'))
        cpus, memory = int(cpus), int(gib) * 1024 ** 3
        self.assertFalse(lowered(cpus, memory))
        self.assertTrue(lowered(cpus - 1, memory))
        self.assertTrue(lowered(cpus, memory - 1))
        self.assertIn(str(memory), PAGE)
        for part in ('runtime', 'build'):
            wanted = f"{POLICY[part]['cpus']} CPU and {resources.memory_bytes(POLICY[part]['memory']) // 1024 ** 3} GiB"
            self.assertIn(f'Its requests are {wanted}, for a stage\nand for a build', PAGE)

    def test_every_recipe_says_it_is_not_qualified_and_names_a_dated_source_for_every_option(self):
        recipes = re.split(r'^### ', section('## Recipes'), flags=re.MULTILINE)[1:]
        self.assertEqual([recipe.split('\n', 1)[0] for recipe in recipes], ['llama.cpp server', 'vLLM', 'Ollama', 'LM Studio'])
        for recipe in recipes:
            name = recipe.split('\n', 1)[0]
            command = re.search(r'```bash\n(.*?)```', recipe, re.DOTALL)[1]
            table = rows(recipe)
            for row in table:
                with self.subTest(recipe=name, row=row[0]):
                    self.assertRegex(row[2], SOURCE)
            with self.subTest(recipe=name):
                self.assertIn('\nNot qualified; `smoke` is the test.\n', recipe)
                described = ' '.join(row[1] for row in table)
                used = re.findall(r'(?<!\S)(--?[a-z][a-z-]*|[A-Z]+_[A-Z_]+(?==))', command)
                self.assertTrue(used)
                self.assertEqual([option for option in used if f'`{option}`' not in described], [])

    def test_a_recipe_names_one_port_and_takes_its_facts_from_the_pages_of_its_server(self):
        hosts = {'llama.cpp server': 'github.com/ggml-org/llama.cpp/', 'vLLM': 'docs.vllm.ai/',
                 'Ollama': 'docs.ollama.com/', 'LM Studio': 'lmstudio.ai/'}
        for recipe in re.split(r'^### ', section('## Recipes'), flags=re.MULTILINE)[1:]:
            name = recipe.split('\n', 1)[0]
            port = re.search(r'(?:--port |OLLAMA_HOST=[\d.]+:)(\d+)', re.search(r'```bash\n(.*?)```', recipe, re.DOTALL)[1])[1]
            table = rows(recipe)
            with self.subTest(recipe=name):
                address = next(row[1] for row in table if row[0] == 'Base URL')
                self.assertEqual(set(re.findall(r'(?<=[:`])\d{4,5}(?=[`/])', address)), {port})
                for row in table:
                    self.assertIn('](https://' + hosts[name], row[2])

    def test_the_allocation_that_is_refused_is_the_one_of_the_code(self):
        cpus, mib = re.search(r'It refuses only when half is below ([\d.]+) CPU or (\d+) MiB', PAGE).groups()
        cpus, memory = float(cpus), int(mib) * 1024 ** 2

        def refused(half_cpu, half_memory):
            args = argparse.Namespace(resources=str(ROOT / 'assets' / 'resources' / 'low-impact.json'))
            args._resource_request = resources.requested_policy(args)
            args._resource_request['host_budget'] = {'cpu_fraction': half_cpu, 'memory_fraction': 0.5}
            try:
                resources.configure(args, {'NCPU': 1, 'MemTotal': 2 * half_memory})
            except resources.DockerResourcesError:
                return True
            return False
        self.assertFalse(refused(cpus, memory))
        self.assertTrue(refused(cpus - 0.001, memory))
        self.assertTrue(refused(cpus, memory - 1024 ** 2))

    def test_the_example_job_starts_only_by_hand(self):
        job = re.search(r'```yaml\n(.*?)```', PAGE, re.DOTALL)[1]
        self.assertEqual(re.search(r'^on:\n((?:[ ]+.*\n)+)', job, re.MULTILINE)[1], '  workflow_dispatch:\n')

    def test_every_command_of_the_runner_on_the_page_is_accepted(self):
        text = PAGE.replace('\\\n', ' ')
        commands = re.findall(r'^.*?python3 "\$SKILL_DIR/scripts/pi_lab\.py" (.*)$', text, re.MULTILINE)
        self.assertGreater(len(commands), 8)
        for command in commands:
            command = command.removesuffix(')')  # the end of `export PI_LAB_SESSION=$(... env new-session)`
            command = command.removesuffix(' &&')  # `&&` chains a line to the next one
            with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()):
                lab.parser().parse_args(shlex.split(command))

    def test_the_offline_commands_run_as_written_without_docker_and_without_a_model(self):
        block = re.search(r'```bash\n(.*?)```', section('### Without a model'), re.DOTALL)[1]
        spec = importlib.util.spec_from_file_location('page_example_configure', ROOT / 'examples/application-baseline/configure.py')
        configure = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(configure)
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            (top / 'home').mkdir()
            (top / 'bin').mkdir()
            python = top / 'bin' / 'python3'  # the only program on PATH: no docker
            python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
            python.chmod(0o755)
            definition = configure.definitions('sha256:' + 'a' * 64, '1.5.2')['baseline.experiment.json']
            (top / 'definition.json').write_text(json.dumps(definition))
            environment = {'PATH': str(top / 'bin'), 'HOME': str(top / 'home'), 'PYTHONDONTWRITEBYTECODE': '1',
                           'SKILL_DIR': str(ROOT), 'DEFINITION': str(top / 'definition.json')}
            *first, doctor = re.split(r'^(?=python3 )', block, flags=re.MULTILINE)
            done = subprocess.run(['/bin/sh', '-ec', ''.join(first)], env=environment, cwd=top, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            done = subprocess.run(['/bin/sh', '-ec', doctor], env=environment, cwd=top, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertEqual(json.loads(done.stdout)['document_type'], 'doctor_report')
            self.assertEqual(list((top / 'home').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
