"""A scorer asset lies in the directory of its plan or in the project.

The files of a scorer are copied into the evidence of a run or an experiment, and a plan may come from somebody
else. An asset outside both places is refused with `invalid-plan` before anything is read or copied; a plan whose
assets stay inside runs as before. The run is tried as a real command line with a fake docker first on PATH,
experiments through their validation and preparation. Nothing here reads the caller's XDG_* or PI_LAB_*.
"""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / 'skill' / 'scripts')]
import experiments  # noqa: E402
import fake_docker  # noqa: E402
import input_rules  # noqa: E402
import pi_lab as lab  # noqa: E402
import scoring  # noqa: E402
from test_experiments import ExperimentFixture  # noqa: E402
from test_indexed_experiments import IndexedSetup  # noqa: E402

CANARY = 'canary-of-a-private-file'
SCORER = {'schema': 1, 'id': 'answer', 'version': '1', 'score_domain': {'min': 0, 'max': 1, 'direction': 'higher', 'pass_threshold': 1},
          'required_assertions': ['answer'], 'zero_test_policy': 'fail', 'all_skipped_policy': 'fail'}
OUTSIDE = ('../private.txt', 'parts/../../private.txt', 'link.py', 'up/private.txt', 'linked-folder/private.txt',
           '../neighbour/oracle.py', '/etc/hosts', '/dev/stdin', 'PRIVATE')


class Layout(unittest.TestCase):
    """root/plans holds the plan, root/project the project; root/private.txt belongs to neither."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.base, self.project = self.root / 'plans', self.root / 'project'
        (self.base / 'parts').mkdir(parents=True)
        (self.project / 'tests').mkdir(parents=True)
        (self.root / 'neighbour').mkdir()
        self.private = self.root / 'private.txt'
        self.private.write_text(CANARY)
        (self.root / 'neighbour' / 'oracle.py').write_text(CANARY)
        (self.base / 'oracle.py').write_text('print(1)')
        (self.base / 'parts' / 'cases.json').write_text('[]')
        (self.project / 'tests' / 'expected.json').write_text('{}')
        (self.project / 'SPEC.md').write_text('specification')
        (self.base / 'link.py').symlink_to(self.private)
        (self.base / 'up').symlink_to('..')
        (self.base / 'linked-folder').symlink_to(self.root)
        (self.base / 'project-link').symlink_to(self.project)

    def source(self, name):
        return str(self.private) if name == 'PRIVATE' else name

    def contract(self, *sources):
        assets = [{'source': self.source(source), 'target': f'asset-{index}'} for index, source in enumerate(sources)]
        return scoring.validate({**SCORER, 'assets': assets}, self.base)


class RuleTests(Layout):
    INSIDE = ('oracle.py', './parts/cases.json', 'parts/../oracle.py', '../plans/oracle.py', '../project/tests/expected.json',
              'project-link/tests/expected.json', 'up/project/SPEC.md')

    def test_an_asset_in_the_directory_of_the_plan_or_in_the_project_is_admitted(self):
        for source in (*self.INSIDE, str(self.base / 'oracle.py'), str(self.project / 'SPEC.md')):
            with self.subTest(source=source):
                input_rules.confine_assets(self.contract(source), 'score', self.base, self.project)
        input_rules.confine_assets(self.contract(*self.INSIDE), 'score', self.base, self.project)

    def test_an_asset_outside_both_is_refused_without_its_content(self):
        for source in OUTSIDE:
            with self.subTest(source=source), self.assertRaises(lab.LabError) as caught:
                input_rules.confine_assets(self.contract('oracle.py', source), 'score', self.base, self.project)
            self.assertEqual(caught.exception.reason, 'invalid-plan')
            self.assertIn('asset-1 of check score is outside the directory of the plan and the project', str(caught.exception))
            self.assertNotIn(CANARY, str(caught.exception))


class CommandLineTests(Layout):
    def setUp(self):
        super().setUp()
        self.home = self.root / 'home'
        self.home.mkdir()
        _, self.state, self.environment = fake_docker.install(self.root)
        self.environment['FIXTURE_API_KEY'] = 'fixture-key-0123456789abcdef'
        self.endpoint = self.root / 'endpoint.json'
        self.endpoint.write_text(json.dumps({'base_url': 'http://example.invalid/v1', 'model': 'fixture-model', 'context_window': 8192,
                                             'max_tokens': 1024, 'api_key_env': 'FIXTURE_API_KEY'}))
        self.file = self.base / 'plan.json'

    def write_plan(self, *sources):
        assets = [{'source': self.source(source), 'target': f'asset-{index}'} for index, source in enumerate(sources)]
        self.file.write_text(json.dumps({'schema': 1, 'required_paths': ['SPEC.md'],
                                         'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
                                         'checks': [{'name': 'score', 'argv': ['python3', '/opt/pi-scorer/asset-0'],
                                                     'scorer': {**SCORER, 'assets': assets}}]}))

    def run_cli(self, *extra):
        return fake_docker.run_command_line(['run', '--project', self.project, '--plan', self.file, '--endpoint', self.endpoint,
                                             '--results-dir', self.root / 'results', '--lock-file', self.root / 'lease', *extra],
                                            home=self.home, environment=self.environment, timeout=60)

    def test_run_and_dry_run_refuse_before_anything_is_read_or_copied(self):
        for source in OUTSIDE:
            self.write_plan('oracle.py', source)
            for extra in ((), ('--dry-run',)):
                with self.subTest(source=source, dry=bool(extra)):
                    done = self.run_cli(*extra)
                    self.assertEqual(done.returncode, 2, done.stderr)
                    self.assertIn('BLOCKED [invalid-plan]', done.stderr)
                    self.assertIn('outside the directory of the plan and the project', done.stderr)
                    self.assertNotIn(CANARY, done.stdout + done.stderr)
                    self.assertFalse((self.root / 'results').exists())
                    self.assertEqual(fake_docker.read_lines(self.state / 'launches.jsonl'), [])

    def test_a_plan_with_its_assets_inside_runs_and_freezes_them(self):
        self.write_plan('oracle.py', 'parts/cases.json', '../project/tests/expected.json')
        done = self.run_cli()
        self.assertNotIn('BLOCKED', done.stderr)
        self.assertEqual([item['operation'][0] for item in fake_docker.read_lines(self.state / 'launches.jsonl')][-1], 'check')
        frozen = Path(json.loads(done.stdout)['run_dir']) / 'scorers' / '0'
        self.assertEqual({path.name: path.read_text() for path in frozen.iterdir()},
                         {'asset-0': 'print(1)', 'asset-1': '[]', 'asset-2': '{}'})


class ExperimentTests(ExperimentFixture):
    """The plan moves to plans/, so that the temporary directory holds a file outside the plan's and the project's."""

    def setUp(self):
        super().setUp()
        (self.root / 'plans').mkdir()
        (self.root / 'plans' / 'scorer.py').write_text('print("synthetic schema fixture only")\n')
        (self.root / 'private.txt').write_text(CANARY)
        self.definition['cases'][0]['plan'] = 'plans/plan.json'
        self.write('experiment.json', self.definition)

    def with_source(self, source):
        plan = copy.deepcopy(self.plan)
        plan['checks'][0]['scorer']['assets'][0]['source'] = source
        self.write('plans/plan.json', plan)

    def test_a_case_plan_with_an_asset_outside_is_refused_before_anything_is_copied(self):
        for source in ('../private.txt', str(self.root / 'private.txt'), '/etc/hosts'):
            self.with_source(source)
            with self.subTest(source=source):
                with self.assertRaises(lab.LabError) as caught:
                    self.validate()
                self.assertEqual(caught.exception.reason, 'invalid-plan')
                with self.assertRaises(lab.LabError):
                    self.prepare()
                self.assertFalse((self.root / 'prepared').exists())

    def test_a_case_plan_with_its_asset_beside_it_or_in_the_project_is_prepared(self):
        for source, body in (('scorer.py', 'print("synthetic schema fixture only")\n'), ('../project/app.py', 'value=0\n')):
            self.with_source(source)
            with self.subTest(source=source):
                self.prepare(name='prepared-' + str(len(body)))
                frozen = self.root / ('prepared-' + str(len(body))) / 'inputs' / 'scorers' / 'case' / '0' / 'scorer.py'
                self.assertEqual(frozen.read_text(), body)


class IndexedExperimentTests(IndexedSetup):
    def test_an_indexed_case_plan_with_an_asset_outside_is_refused(self):
        (self.root / 'plans').mkdir()
        (self.root / 'private.txt').write_text(CANARY)
        plan = copy.deepcopy(self.plan)
        plan['checks'][0]['scorer']['assets'][0]['source'] = '../private.txt'
        self.write('plans/plan.json', plan)
        self.definition['cases'][0]['plan'] = 'plans/plan.json'
        self.write('experiment.json', self.definition)
        with self.assertRaises(lab.LabError) as caught:
            experiments.validate(self.root / 'experiment.json', lab, catalog=self.catalog)
        self.assertEqual(caught.exception.reason, 'invalid-plan')

    def test_an_indexed_case_plan_with_its_asset_beside_it_is_admitted(self):
        self.assertEqual(len(experiments.validate(self.root / 'experiment.json', lab, catalog=self.catalog)['cases']), 1)


if __name__ == '__main__':
    unittest.main()
