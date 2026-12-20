"""`run --dry-run` lists what the same command line launches.

Each case runs the real command line twice with a fake `docker` first on PATH (tests/fake_docker.py): with
--dry-run, which must not call docker at all, and for real. The fake records the complete argument list of
every `docker run` at the docker process; the wrapper notes the time limit of every launch. The test compares
each launch with the stage of the dry run in the same position: arguments, operation and time limit. It
replaces only values that the document lists under `placeholders`, and checks that every placeholder in the
arguments is listed.
"""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_docker


ROOT = Path(__file__).resolve().parents[1] / 'skill'
PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'setup': [{'name': 'prepare', 'argv': ['true'], 'timeout_seconds': 77}],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'tools': ['read', 'bash'],
                    'require_tools': ['read'], 'timeout_seconds': 321},
                   {'name': 'review', 'prompt': 'Review', 'access': 'ro', 'require_tools': ['read'], 'timeout_seconds': 111}],
        'checks': [{'name': 'oracle', 'argv': ['true'], 'timeout_seconds': 55},
                   {'name': 'second', 'argv': ['true'], 'timeout_seconds': 66}]}
ENDPOINT = {'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'FIXTURE_ENDPOINT_API_KEY'}
UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
DAEMON_PLATFORM = 'linux/arm64'
REPORTED_CHROMIUM = '/opt/reported/chromium'


class Case(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'SPEC.md').write_text('specification')
        self.plan, self.endpoint = self.root / 'plan.json', self.root / 'endpoint.json'
        self.plan.write_text(json.dumps(PLAN))
        self.endpoint.write_text(json.dumps(ENDPOINT))
        self.secrets = self.root / 'secrets'
        self.secrets.mkdir(mode=0o700)
        self.options = {'chromium': REPORTED_CHROMIUM}

    def command(self, *extra):
        return ['run', '--project', self.project, '--plan', self.plan, '--endpoint', self.endpoint,
                '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease',
                '--secrets-dir', self.secrets, *extra]

    def both(self, *extra, expect=None):
        """The dry run, then the run; returns (document, launches, timeouts, run directory)."""
        _, state, environment = fake_docker.install(self.root, **self.options)
        environment['FIXTURE_ENDPOINT_API_KEY'] = 'fixture-key-0123456789abcdef'
        environment['PI_API_KEY'] = 'ambient-key-fedcba9876543210'
        dry = fake_docker.run_command_line(self.command(*extra, '--dry-run', '--format', 'json'),
                                           home=self.home, environment=environment)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(sorted(path.name for path in state.iterdir()), [], 'the dry run called docker')
        self.assertFalse((self.root / 'results').exists())
        document = json.loads(dry.stdout)
        real = fake_docker.run_command_line(self.command(*extra), home=self.home, environment=environment)
        self.assertNotIn('INTERNAL', real.stderr)
        launches = fake_docker.read_lines(state / 'launches.jsonl')
        timeouts = fake_docker.read_lines(state / 'timeouts.jsonl')
        run_dir = next(path for path in (self.root / 'results').iterdir() if path.name != 'latest')
        return document, launches, timeouts, run_dir

    def normalized_launch(self, argv, run_dir, probe, platform_given):
        """A real launch with the values that the document lists as placeholders replaced."""
        identity = json.loads((run_dir / 'identity.json').read_text())
        out = []
        for item in argv:
            item = item.replace(run_dir.name, '<run-id>').replace(identity['attempt_id'], '<attempt-id>')
            item = re.sub(r'(org\.pi-agent-test-env\.launch=)' + UUID, r'\1<launch-id>', item)
            item = re.sub(r'(org\.pi-agent-test-env\.registry=)\S+', r'\1<registry-id>', item)
            item = re.sub(r'controls/' + UUID, 'controls/<stage-id>', item)
            item = re.sub(r'\.pi-lab/' + UUID, '.pi-lab/<stage-id>', item)
            item = re.sub(r'segments/' + UUID, 'segments/<segment-id>', item)
            item = re.sub(r'probe-[A-Za-z0-9_]{8}\b', 'probe-<random>', item)
            item = re.sub(r'^pi-lab-(probe-)?[0-9a-f]{10,12}$', '<container-name>', item)
            item = re.sub(r'^sha256:a{64}$', '<image-id>', item)
            item = re.sub(r'^HOST_ARCH=.*$', 'HOST_ARCH=<native-platform>', item)
            if not platform_given:
                item = re.sub(r'^CONTAINER_ARCH=.*$', 'CONTAINER_ARCH=<platform>', item)
            if not probe:
                item = re.sub(r'^(CHROME_BIN|PUPPETEER_EXECUTABLE_PATH)=' + re.escape(REPORTED_CHROMIUM) + '$',
                              r'\1=<chromium-path>', item)
            out.append(item)
        if not platform_given and '--platform' in out:
            out[out.index('--platform') + 1] = '<platform>'
        return out

    def normalized_dry(self, argv):
        return [re.sub(r'\.pi-lab/<segment-id>', '.pi-lab/<stage-id>', item) for item in argv]

    def assertMatches(self, document, launches, timeouts, run_dir, *, platform_given=False):
        stages = document['stages']
        self.assertEqual(len(launches), len(stages), [item['operation'] for item in launches])
        self.assertEqual(len(timeouts), len(launches))
        listed = set(document['placeholders'])
        for index, (launch, limit) in enumerate(zip(launches, timeouts)):
            stage = stages[index]
            with self.subTest(stage=stage['label']):
                shown = self.normalized_dry(stage['docker_arguments'])
                self.assertEqual(self.normalized_launch(launch['argv'], run_dir, index == 0, platform_given), shown)
                self.assertEqual([re.sub('segments/' + UUID, 'segments/<segment-id>', item) for item in launch['operation']],
                                 stage['operation'])
                self.assertEqual(limit['timeout'], stage['timeout_seconds'])
                for item in shown:
                    for token in re.findall(r'probe-<random>|<[a-z-]+>', item.replace('probe-<random>', 'probe-<random> ')):
                        self.assertIn(token, listed, f'{token} is not a listed placeholder')


class DryRunMatchesLaunches(Case):
    def test_the_plan_with_setup_two_agents_and_two_checks(self):
        self.assertMatches(*self.both())

    def test_the_bundled_python_plan(self):
        shutil.copytree(ROOT / 'examples' / 'python-project', self.project, dirs_exist_ok=True)
        self.plan = ROOT / 'assets' / 'python-feature.plan.json'
        self.assertMatches(*self.both())

    def test_a_browser_profile_with_webgl_and_the_chromium_path_the_image_reports(self):
        document, launches, timeouts, run_dir = self.both('--profile', 'browser', '--software-webgl')
        self.assertIn('browser', [stage['kind'] for stage in document['stages']])
        browser = next(stage for stage in document['stages'] if stage['kind'] == 'browser')
        self.assertEqual(browser['operation'], ['browser', '--webgl'])
        self.assertIn('CHROME_SOFTWARE_WEBGL=1', browser['docker_arguments'])
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_an_agent_profile_mount(self):
        profile = self.root / 'profile'
        shutil.copytree(ROOT / 'assets' / 'profiles' / 'fixture-lookup', profile)
        document, launches, timeouts, run_dir = self.both('--agent-profile', profile / 'profile.json')
        agent = next(stage for stage in document['stages'] if stage['kind'] == 'agent')
        self.assertTrue(any('dst=/opt/pi-profile,readonly' in item for item in agent['docker_arguments']))
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_a_scorer_check(self):
        plan = json.loads((ROOT / 'assets' / 'artifact-scorer.plan.json').read_text())
        shutil.copy(ROOT / 'examples' / 'scorers' / 'artifact.py', self.root / 'artifact.py')
        plan['checks'][0]['scorer']['assets'][0]['source'] = 'artifact.py'
        self.plan.write_text(json.dumps(plan))
        document, launches, timeouts, run_dir = self.both()
        self.assertTrue(any('dst=/opt/pi-scorer,readonly' in item for stage in document['stages']
                            for item in stage['docker_arguments']))
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_a_platform_that_is_not_the_one_of_the_daemon(self):
        self.options['image_arch'] = 'amd64'
        document, launches, timeouts, run_dir = self.both('--platform', 'linux/amd64')
        probe = document['stages'][0]['docker_arguments']
        self.assertEqual(probe[probe.index('--platform') + 1], 'linux/amd64')
        self.assertIn('HOST_ARCH=<native-platform>', probe)
        self.assertIn('CONTAINER_ARCH=linux/amd64', probe)
        self.assertMatches(document, launches, timeouts, run_dir, platform_given=True)

    def test_an_environment_file_with_probes_changes_the_probe_limit(self):
        environment = self.root / 'environment.json'
        environment.write_text(json.dumps({'schema': 1, 'required_commands': [], 'probes': [
            {'name': 'versions', 'argv': ['python3', '--version'], 'timeout_seconds': 60}]}))
        document, launches, timeouts, run_dir = self.both('--environment', environment)
        self.assertEqual(document['stages'][0]['timeout_seconds'], 150)
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_an_in_place_run(self):
        document, launches, timeouts, run_dir = self.both('--in-place')
        self.assertEqual(document['workspace']['mode'], 'IN_PLACE_ORIGINAL_FILES')
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_application_credentials_by_name(self):
        (self.secrets / 'APP_TOKEN').write_text('application-token-0123456789abcdef\n')
        (self.secrets / 'APP_TOKEN').chmod(0o600)
        plan = json.loads(self.plan.read_text())
        plan['agents'][0]['application_secrets'] = {'PI_APP_TOKEN': 'APP_TOKEN'}
        self.plan.write_text(json.dumps(plan))
        document, launches, timeouts, run_dir = self.both()
        agent = next(stage for stage in document['stages'] if stage['kind'] == 'agent')
        self.assertIn('PI_APP_TOKEN', agent['docker_arguments'])
        self.assertNotIn('application-token-0123456789abcdef', json.dumps(document))
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_one_cpu_without_jobs_passes_one_thread_to_every_stage(self):
        document, launches, timeouts, run_dir = self.both('--cpus', '1')
        for stage in document['stages']:
            self.assertEqual(stage['docker_arguments'][stage['docker_arguments'].index('--cpus') + 1], '1.0')
        agent = next(stage for stage in document['stages'] if stage['kind'] == 'agent')
        self.assertIn('PI_TEST_JOBS=1', agent['docker_arguments'])  # the resource policy asks for 2 jobs by default
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_cpus_from_a_resources_file_are_spelled_as_the_run_spells_them(self):
        resources = self.root / 'resources.json'
        resources.write_text(json.dumps({'runtime': {'cpus': 3}}))
        document, launches, timeouts, run_dir = self.both('--resources', resources)
        probe = document['stages'][0]['docker_arguments']
        self.assertEqual(probe[probe.index('--cpus') + 1], '3.0')
        self.assertMatches(document, launches, timeouts, run_dir)

    def test_resource_limits_a_network_and_the_host_gateway(self):
        self.assertMatches(*self.both('--memory', '2g', '--cpus', '1', '--pids-limit', '128', '--jobs', '1',
                                      '--network', 'none', '--host-gateway', '--uid', str(os.getuid())))


if __name__ == '__main__':
    unittest.main()
