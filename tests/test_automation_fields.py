"""The fields, arguments and exit codes that the automation page names exist in what the runner really prints.

Every test runs the real command line offline: a fake docker first on PATH (tests/fake_docker.py), a wrapper in front
of it that changes one stage when a test asks (a failing preflight, a sleeping agent), a temporary HOME, XDG_*, PI_*
variables and results directory, and a made-up key that only the child's environment carries. The processes that
a test signals are its own children and the sleeping stand-ins of their stages, by the id each wrote. Nothing starts a
real container or contacts a model endpoint.
"""
import copy
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import fake_docker

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skill' / 'scripts'))
import outcomes  # noqa: E402

REPOSITORY = Path(__file__).resolve().parents[1]
SCRIPTS = REPOSITORY / 'skill' / 'scripts'
ENDPOINT = {'base_url': 'http://model.invalid:8000/v1', 'model': 'test-model', 'context_window': 8192,
            'max_tokens': 1024, 'api_key_env': 'TEST_FIELDS_API_KEY'}
PLAN = {'schema': 1, 'required_paths': ['SPEC.md'],
        'agents': [{'name': 'dev', 'prompt': 'Read the specification', 'require_tools': ['read']}],
        'checks': [{'name': 'oracle', 'argv': ['true']}]}
# A docker that delegates to the fake, except for one stage that the environment asks for (WRAP_MODE).
# The stage is recognised by the operation word after the worker path. A sleeping stand-in replaces the shell and
# writes its process id first, so that a test can end exactly that process. A file `leftover` with a run id makes one
# container of that run exist until `rm` removes it.
WRAPPER = r'''#!/bin/sh
left="$FAKE_DOCKER_STATE/leftover"
case "$*" in
  ps\ *label=org.pi-agent-test-env.run*)
    if [ -f "$left" ]; then
      case "$*" in
        *\ -aq\ *) echo cccccccccccc ;;
        *) printf 'cccccccccccc\tpi-left\trunning\t2026-01-01 00:00:00 +0000 UTC\t1\t%s\n' "$(/bin/cat "$left")" ;;
      esac
      exit 0
    fi ;;
  rm\ *cccccccccccc)
    case "$WRAP_MODE" in
      rm_fail) echo "cannot remove the container" >&2; exit 1 ;;
      rm_sleep) echo $$ > "$FAKE_DOCKER_STATE/rm.started"; exec /bin/sleep 30 ;;
    esac
    /bin/rm -f "$left"; exit 0 ;;
  *worker.py\ probe*)
    case "$WRAP_MODE" in
      probe_sleep) echo $$ > "$FAKE_DOCKER_STATE/probe.started"; exec /bin/sleep 30 ;;
    esac ;;
  *worker.py\ preflight*)
    case "$WRAP_MODE" in
      preflight_401) echo "PI_LAB_ERROR: HTTP 401 from /models: Unauthorized" >&2; exit 2 ;;
      preflight_model) echo "PI_LAB_ERROR: Exact model ID not present in /models: m. No fallback allowed." >&2; exit 2 ;;
      preflight_500) echo "PI_LAB_ERROR: HTTP 500 from /models: Internal Server Error" >&2; exit 2 ;;
      preflight_sleep) echo $$ > "$FAKE_DOCKER_STATE/preflight.started"; exec /bin/sleep 30 ;;
    esac ;;
  *worker.py\ check*)
    case "$WRAP_MODE" in
      check_fail) echo "oracle failed" >&2; exit 7 ;;
    esac ;;
  *worker.py\ agent*)
    case "$WRAP_MODE" in
      agent_sleep) echo $$ > "$FAKE_DOCKER_STATE/agent.started"; exec /bin/sleep 30 ;;
    esac ;;
esac
exec "$FAKE_REAL_DOCKER" "$@"
'''
HOLDER = '''import sys, time
sys.path.insert(0, %r)
import resources
with resources.admission_lock(sys.argv[1]):
    print('held', flush=True)
    time.sleep(60)
''' % str(SCRIPTS)
HOLD_FLOCK = '''import fcntl, sys, time
f = open(sys.argv[1], 'a+')
fcntl.flock(f, fcntl.LOCK_EX)
print('held', flush=True)
time.sleep(60)
'''
# A supervisor that stops for good right after it has sealed its record, so that a test can kill it there.
SEALED_THEN_WAIT = '''import runpy, sys, time
sys.path.insert(0, %r)
import outcomes
marker = sys.argv[1]  # sys.argv is rewritten below
original = outcomes.Attempt.finalize
def finalize(self):
    original(self)
    open(marker, 'w').close()
    time.sleep(60)
outcomes.Attempt.finalize = finalize
sys.argv = [%r, *sys.argv[2:]]
runpy.run_path(sys.argv[0], run_name='__main__')
''' % (str(SCRIPTS), str(SCRIPTS / 'pi_lab.py'))
AGENT_STAGE_FAILURE = '''import sys
import pi_lab as lab
fail = sys.argv[1]
def require_started_agent(*args):
    if fail == 'blocked':
        raise lab.LabError('synthetic stage refusal', 'invalid-plan')
    raise RuntimeError('synthetic runner failure')
if fail == 'early_internal':
    lab.require_host = require_started_agent
else:
    lab.require_started_agent = require_started_agent
lab.resources.install_interrupt_handlers()
sys.exit(lab.cli(sys.argv[2:]))
'''
LOST = 'controller_lost'  # the infrastructure.reason by which step 3 of the page knows a run that did not finish
EXIT_BY_SIGNAL = 2  # a run signalled during a stage (status INTERRUPTED)
# The dotted paths of run_result that the page names; each must exist in the pass run.
RUN_FIELDS = ['status', 'run_id', 'run_dir', 'exit_code', 'verdict.outcome', 'verdict.attribution', 'verdict.phase',
              'verdict.stage', 'verdict.reason', 'verdict.exit_code', 'termination.reason', 'termination.trigger',
              'termination.process_exit_code', 'network.mode', 'network.stages', 'changes.added', 'changes.modified',
              'changes.deleted', 'changes.mode_only', 'changes.type_changed', 'changes.links', 'changes.omitted',
              'usage_summary.stages', 'infrastructure.status']
VERDICT_KEYS = {'schema', 'outcome', 'attribution', 'phase', 'stage', 'reason', 'exit_code'}
TOKEN_KEYS = {'input', 'output', 'total', 'reported'}
LIMIT_KEYS = {'timeout_seconds', 'max_turns', 'max_total_tokens'}
STDERR_KEYS = {'status', 'reason', 'phase', 'message', 'remedy', 'exit_code'}


def field(document, path):
    value = document
    for part in path.split('.'):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def has(document, path):
    value = document
    for part in path.split('.'):
        if not isinstance(value, dict) or part not in value:
            return False
        value = value[part]
    return True


class Harness:
    """One temporary tree: HOME, results, a project and the input files. `docker` False leaves Docker out."""

    def __init__(self, root, docker=True):
        self.root = Path(root)
        for name in ('home', 'results', 'project'):
            (self.root / name).mkdir()
        (self.root / 'project' / 'SPEC.md').write_text('specification')
        self.endpoint = self.root / 'endpoint.json'
        self.endpoint.write_text(json.dumps(ENDPOINT))
        self.environment = self.root / 'environment.json'
        self.environment.write_text(json.dumps({'schema': 1, 'required_commands': [], 'probes': []}))
        self.plan = self.root / 'plan.json'
        self.plan.write_text(json.dumps(PLAN))
        self.lease = self.root / 'lease'
        self.results = self.root / 'results'
        if docker:
            bin_dir, self.state, env = fake_docker.install(self.root)
            real = bin_dir / 'docker'
            real.rename(bin_dir / 'docker-fake')
            wrapper = bin_dir / 'docker'
            wrapper.write_text(WRAPPER)
            wrapper.chmod(0o755)
            self.path = str(bin_dir)
            self.extra = {'FAKE_REAL_DOCKER': str(bin_dir / 'docker-fake'), 'FAKE_DOCKER_STATE': env['FAKE_DOCKER_STATE']}
        else:
            empty = self.root / 'empty-bin'
            empty.mkdir()
            self.state = self.root / 'fake-state'
            self.state.mkdir()
            self.path = str(empty)
            self.extra = {'FAKE_DOCKER_STATE': str(self.state)}

    def environment_for(self, **extra):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('PI_', 'XDG_', 'DOCKER_')) and key not in ('PATH', 'HOME', 'TMPDIR')}
        env.update(PATH=self.path, HOME=str(self.root / 'home'), TMPDIR=str(self.root),
                   XDG_CONFIG_HOME=str(self.root / 'xdg-config'), XDG_STATE_HOME=str(self.root / 'xdg-state'),
                   XDG_CACHE_HOME=str(self.root / 'xdg-cache'), TEST_FIELDS_API_KEY='made-up-key-123456',
                   PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(SCRIPTS), **self.extra)
        env.update(extra)
        return env

    def common(self):
        return ['--endpoint', str(self.endpoint), '--environment', str(self.environment), '--lock-file', str(self.lease)]

    def command(self, *arguments, env=None, cwd=None, timeout=180, entrypoint=(str(SCRIPTS / 'pi_lab.py'),)):
        return subprocess.run([sys.executable, *entrypoint, *map(str, arguments)],
                              env=self.environment_for(**(env or {})), cwd=str(cwd or self.root / 'home'),
                              capture_output=True, text=True, timeout=timeout)

    def start(self, *arguments, env=None):
        return subprocess.Popen([sys.executable, str(SCRIPTS / 'pi_lab.py'), *map(str, arguments)],
                                env=self.environment_for(**(env or {})), cwd=str(self.root / 'home'),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)

    def run(self, mode='', *, output_format='json', entrypoint=(str(SCRIPTS / 'pi_lab.py'),), **options):
        arguments = ['run', '--format', output_format, '--project', self.root / 'project', '--plan', self.plan,
                     '--results-dir', self.results, *self.common()]
        for name, value in options.items():
            arguments += ['--' + name.replace('_', '-'), value]
        return self.command(*arguments, env={'WRAP_MODE': mode}, entrypoint=entrypoint)


def document(result):
    return json.loads(result.stdout)


def wait_for(predicate, what, timeout=60):
    """Poll for a state that a test needs (a file, a record) and fail, naming it, when it does not come."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError('timed out waiting for ' + what)


def page_words(command, must, values):
    """The words of the first inline command line of the page that starts with `command` and holds `must`, with
    the placeholders of the page filled in from `values`. A placeholder that is not there stays."""
    text = (SCRIPTS.parent / 'references' / 'AUTOMATION.md').read_text(encoding='utf-8')
    for span in re.findall(r'`([^`\n]+)`', text):
        words = span.split()
        if words[:1] == [command] and all(item in words for item in must):
            return [values.get(word, word) for word in words]
    raise AssertionError(f'the page has no `{command}` line with {must}')


def rule_of_step_3():
    """Step 3 of "After a killed supervisor" as a function of the run directory: 'finished', 'lost', or None where the
    step says neither.

    It reads one sentence that names `controller_lost`, with or without a negation before it, and says finished or
    lost, and one sentence for every other case. A step built another way has to be taught here."""
    text = (SCRIPTS.parent / 'references' / 'AUTOMATION.md').read_text(encoding='utf-8')
    part = text.split('## After a killed supervisor')[1].split('\n## ')[0]
    step = re.search(r'(?ms)^3\. (.*?)(?=^\d\. |^$)', part).group(1)
    sentences = re.split(r'(?<=\.)\s+', ' '.join(step.split()))

    def concludes(sentence):
        word = re.search(r'\b(finished|lost)\b', re.sub(r'`[^`]*`', ' ', sentence))
        return word and word.group(1)

    named = [sentence for sentence in sentences if f'`{LOST}`' in sentence]
    assert len(named) == 1, f'step 3 names {LOST} in {len(named)} sentences'
    negated = bool(re.search(rf'\b(?:not|other than|differs from)(?:\s+\w+){{0,2}}\s+`{LOST}`', named[0]))
    rest = next((concludes(sentence) for sentence in sentences
                 if re.search(r'(?i)\b(?:other case|other cases|otherwise|else)\b', sentence)), None)

    def decide(run_dir):
        result = run_dir / 'result.json'
        holds = result.exists() and (json.loads(result.read_text())['infrastructure']['reason'] != LOST) == negated
        return concludes(named[0]) if holds else rest

    return decide


def stand_in(harness, stage):
    """The process id of the sleeping stand-in of `stage`, once it has written it."""
    path = harness.state / (stage + '.started')
    return int(wait_for(lambda: path.exists() and path.read_text().endswith('\n') and path.read_text(),
                        f'the {stage} stand-in to run'))


def hold_lease(test, harness):
    """A process of this test holds the host lease, without writing who it is, until the test ends."""
    holder = subprocess.Popen([sys.executable, '-c', HOLD_FLOCK, str(harness.lease)], stdout=subprocess.PIPE,
                              text=True, env=harness.environment_for(), start_new_session=True)

    def release():
        holder.kill()
        holder.communicate(timeout=30)

    test.addCleanup(release)
    test.assertEqual(holder.stdout.readline().strip(), 'held')
    return release


def own_harness(test):
    temporary = tempfile.TemporaryDirectory()
    test.addCleanup(temporary.cleanup)
    return Harness(temporary.name)


def new_directory(results, before):
    """The run directory that appeared in `results` since `before`, once it has its identity record."""
    found = [name for name in os.listdir(results) if name not in before and name != 'latest'
             and (Path(results) / name / 'identity.json').exists()]
    return found[0] if found else None


class AutomationFields(unittest.TestCase):
    """Each command of the page, run once with a fake docker, and the fields the page says it reports."""

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.harness = Harness(cls.temporary.name)
        cls.passed = cls.harness.run()
        cls.pass_document = document(cls.passed)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_the_pass_run_has_the_fields_the_page_names(self):
        self.assert_sealed_exit(self.passed, 0)
        for path in RUN_FIELDS:
            with self.subTest(field=path):
                self.assertTrue(has(self.pass_document, path), path)
        self.assertEqual(self.pass_document['schema'], 2)
        self.assertEqual(self.pass_document['document_type'], 'run_result')
        self.assertEqual(set(self.pass_document['verdict']), VERDICT_KEYS)
        self.assertEqual(self.pass_document['verdict']['outcome'], 'pass')
        self.assertEqual(self.pass_document['verdict']['attribution'], 'none')
        passed_in_text = self.assert_sealed_exit(self.harness.run(output_format='text'), 0)
        self.assertEqual(passed_in_text['status'], 'PASS')

    def test_every_usage_row_has_the_named_fields_and_agent_rows_the_limits(self):
        stages = self.pass_document['usage_summary']['stages']
        self.assertEqual({stage['kind'] for stage in stages}, {'preflight', 'agent', 'check'})
        for stage in stages:
            with self.subTest(stage=stage['stage']):
                self.assertTrue({'stage', 'kind', 'wall_seconds'} <= set(stage))
                if stage['kind'] == 'agent':
                    self.assertEqual(set(stage['tokens']), TOKEN_KEYS)
                    self.assertIsNone(stage['tokens']['total'])
                    self.assertEqual(set(stage['limits']['plan']), LIMIT_KEYS)
                    self.assertEqual(set(stage['limits']['effective']), LIMIT_KEYS)
                    self.assertIn('turns', stage)

    def test_the_change_record_has_the_named_counts(self):
        changes = self.pass_document['changes']
        self.assertTrue({'schema', 'added', 'modified', 'deleted', 'mode_only', 'type_changed', 'links',
                         'omitted'} <= set(changes))

    def test_doctor_without_docker_names_the_reason_in_each_failing_check(self):
        harness = Harness(tempfile.mkdtemp(), docker=False)
        try:
            result = harness.command('doctor', '--format', 'json', '--skip-network', *harness.common())
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stderr, '')
            report = document(result)
            self.assertNotIn('reason', report)
            failing = [check for check in report['checks'] if check['status'] == 'fail']
            self.assertIn('docker-cli-missing', [check.get('reason') for check in failing])
            self.assertTrue(all(check.get('remedy') for check in failing if check.get('reason')))
            self.assertTrue(report['next_steps'])
        finally:
            _remove(harness)

    def test_preflight_ensure_image_and_run_without_docker_name_their_reason_where_the_page_says(self):
        harness = Harness(tempfile.mkdtemp(), docker=False)
        try:
            preflight = document(harness.command('preflight', '--format', 'json', '--results-dir', harness.results,
                                                 *harness.common()))
            self.assertEqual((preflight['reason'], preflight['remedy'] != ''), ('docker-cli-missing', True))
            self.assertNotIn('process', preflight)  # no container ran
            receipt = document(harness.command('ensure-image', '--format', 'json', '--image', 'pi-agent-tests:core-1.11.0',
                                               '--pi-version', '1.11.0'))
            self.assertEqual(receipt['reason'], 'docker-cli-missing')
            run = harness.run()
            blocked = document(run)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(blocked['infrastructure']['reason'], 'docker-cli-missing')
            self.assertTrue(blocked['infrastructure']['remedy'])
            self.assertEqual(blocked['verdict']['attribution'], 'infrastructure')
            self.assertIn('usage_summary', blocked)
            self.assertEqual(set(json.loads(run.stderr)), STDERR_KEYS)
        finally:
            _remove(harness)

    def test_a_failing_preflight_names_its_reason_and_a_run_gives_the_same(self):
        cases = {'preflight_401': ('endpoint-auth-failed', 'endpoint_auth_failed', 'endpoint'),
                 'preflight_model': ('model-not-found', 'blocked', 'configuration'),
                 'preflight_500': ('endpoint-error', 'endpoint_error', 'endpoint')}
        for mode, (reason, outcome, attribution) in cases.items():
            with self.subTest(mode=mode):
                result = self.harness.command('preflight', '--format', 'json', '--results-dir', self.harness.results,
                                              *self.harness.common(), env={'WRAP_MODE': mode})
                report = document(result)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(report['reason'], reason)
                self.assertTrue(report['remedy'])
                self.assertEqual(report['process']['exit_code'], 2)
                self.assertIn('PI_LAB_ERROR:', report['stderr_tail'])
                self.assertEqual(set(json.loads(result.stderr)), STDERR_KEYS)
                run = document(self.harness.run(mode))
                self.assertEqual(run['infrastructure']['reason'], reason)
                self.assertEqual((run['verdict']['outcome'], run['verdict']['attribution'], run['verdict']['reason']),
                                 (outcome, attribution, reason))

    def test_a_failed_check_is_check_failed_with_model_attribution(self):
        for output_format in ('text', 'json'):
            with self.subTest(format=output_format):
                result = self.harness.run('check_fail', output_format=output_format)
                run = self.assert_sealed_exit(result, 1)
                self.assertEqual(run['status'], 'FAIL')
                self.assertEqual(run['verdict']['outcome'], 'check_failed')
                self.assertEqual(run['verdict']['attribution'], 'model')
                self.assertEqual(run['verdict']['phase'], 'check')
                self.assertEqual(run['verdict']['reason'], 'task_fail')
                self.assertIsNone(run['infrastructure']['reason'])
                self.assertEqual(run['checks'][0]['process']['exit_code'], 7)

    def test_a_refused_or_invalid_command_gives_a_run_document_without_verdict(self):
        bad = self.harness.root / 'bad-plan.json'
        bad.write_text('{not json')
        invalid = self.harness.command('run', '--format', 'json', '--project', self.harness.root / 'project',
                                       '--plan', bad, '--results-dir', self.harness.results, *self.harness.common())
        self.assertEqual(invalid.returncode, 2)
        self.assertNotIn('verdict', document(invalid))
        self.assertNotIn('usage_summary', document(invalid))
        self.assertEqual(json.loads(invalid.stderr)['reason'], 'invalid-plan')
        for output_format in ('text', 'json'):
            with self.subTest(format=output_format):
                refused = self.harness.run(network='host', output_format=output_format)
                record = document(refused)
                self.assertEqual((refused.returncode, record['exit_code']), (2, 2))
                self.assertNotIn('verdict', record)
                self.assertEqual(record['infrastructure']['reason'], 'network-mode-refused')
                if output_format == 'json':
                    self.assertEqual(json.loads(refused.stderr)['exit_code'], 2)
                else:
                    self.assertIn('BLOCKED [network-mode-refused]', refused.stderr)
        afile = self.harness.root / 'afile'
        afile.write_text('x')
        unwritable = self.harness.command('run', '--format', 'json', '--project', self.harness.root / 'project',
                                          '--plan', self.harness.plan, '--results-dir', afile, *self.harness.common())
        self.assertNotIn('verdict', document(unwritable))
        self.assertEqual(document(unwritable)['infrastructure']['reason'], 'evidence_destination_unavailable')

    def test_an_early_stop_has_no_change_record_and_the_page_says_so(self):
        refused = document(self.harness.run(network='host'))  # no verdict: the run sealed no record
        self.assertNotIn('changes', refused)
        stopped = document(self.harness.run('preflight_401'))  # a sealed record of a run without an agent
        self.assertIn('changes', stopped)
        self.assertIsNone(stopped['changes'])
        text = (SCRIPTS.parent / 'references' / 'AUTOMATION.md').read_text(encoding='utf-8')
        self.assertIn('`null`', text.split('## The change record')[1].split('\n\n- ')[0])

    def page(self):
        return (SCRIPTS.parent / 'references' / 'AUTOMATION.md').read_text(encoding='utf-8')

    def assert_sealed_exit(self, completed, code):
        record = document(completed)
        self.assertEqual(completed.returncode, code, completed.stderr)
        self.assertEqual(record['exit_code'], code)
        self.assertEqual(record['verdict']['exit_code'], code)
        root = Path(record['run_dir'])
        for name in ('result.json', 'summary.json'):
            self.assertEqual(record, json.loads((root / name).read_text()))
        return record

    def test_a_missing_key_ends_with_3_in_both_the_command_and_record(self):
        for arguments in (['run', '--project', self.harness.root / 'project', '--plan', self.harness.plan], ['smoke']):
            for output_format in ('text', 'json'):
                with self.subTest(command=arguments[0], format=output_format):
                    result = self.harness.command(*arguments, '--format', output_format,
                                                  '--results-dir', self.harness.results, *self.harness.common(),
                                                  env={'TEST_FIELDS_API_KEY': ''})
                    record = self.assert_sealed_exit(result, 3)
                    self.assertEqual((record['status'], record['infrastructure']['reason']), ('BLOCKED', 'missing-secret'))
                    if output_format == 'json':
                        self.assertEqual(json.loads(result.stderr)['exit_code'], 3)
                    else:
                        self.assertIn('BLOCKED [missing-secret]', result.stderr)

    def test_agent_stage_errors_use_the_same_exit_in_every_view(self):
        for case, code, status, reason, label in (
                ('blocked', 1, 'FAIL', 'invalid-plan', 'FAIL [invalid-plan]'),
                ('internal', 70, 'FAIL', 'internal-error', 'INTERNAL [RuntimeError]'),
                ('early_internal', 70, 'BLOCKED', 'internal-error', 'INTERNAL [RuntimeError]')):
            for output_format in ('text', 'json'):
                with self.subTest(case=case, format=output_format):
                    result = self.harness.run(output_format=output_format, entrypoint=('-c', AGENT_STAGE_FAILURE, case))
                    record = self.assert_sealed_exit(result, code)
                    self.assertEqual((record['status'], record['infrastructure']['reason']), (status, reason))
                    if case != 'early_internal':
                        self.assertEqual(record['last_process']['exit_code'], 0)
                    if output_format == 'json':
                        failure = json.loads(result.stderr)
                        self.assertEqual((failure['reason'], failure['exit_code']), (reason, code))
                    else:
                        self.assertIn(label, result.stderr)

    def test_watch_uses_the_stored_exit_of_an_older_result(self):
        harness = own_harness(self)
        completed = harness.command('smoke', '--format', 'json', '--results-dir', harness.results, *harness.common(),
                                    env={'TEST_FIELDS_API_KEY': ''})
        record = self.assert_sealed_exit(completed, 3)
        root = Path(record['run_dir'])
        record['infrastructure'].pop('command_failure')
        record['exit_code'] = record['verdict']['exit_code'] = 2  # the historical missing-key record
        encoded = json.dumps(record).encode()
        for name in ('result.json', 'summary.json'):
            (root / name).write_bytes(encoded)
        for output_format in ('text', 'json'):
            with self.subTest(format=output_format):
                watched = harness.command('status', '--run', root, '--watch', '--format', output_format)
                self.assertEqual(watched.returncode, 2, watched.stderr)
                if output_format == 'json':
                    self.assertEqual(document(watched)['verdict']['exit_code'], 2)
                else:
                    self.assertIn('exit 2)', watched.stdout)
                for name in ('result.json', 'summary.json'):
                    self.assertEqual((root / name).read_bytes(), encoded)

    def test_doctor_with_a_busy_lease_has_a_reason_and_no_checks_as_the_page_says(self):
        harness = own_harness(self)
        hold_lease(self, harness)
        result = harness.command('doctor', '--format', 'json', '--probe-image', '--skip-network', *harness.common())
        report = document(result)
        self.assertEqual((result.returncode, report['reason']), (2, 'host-admission-busy'))
        self.assertTrue(report['remedy'])
        self.assertNotIn('checks', report)
        row = next(line for line in self.page().splitlines() if line.startswith('| `doctor_report`'))
        for word in ('`--probe-image`', '`reason`', 'no `checks`'):
            self.assertIn(word, row)

    def test_a_preflight_sets_no_latest_link_as_step_1_says(self):
        for mode in ('', 'preflight_sleep'):
            with self.subTest(killed=bool(mode)):
                harness = own_harness(self)
                line = ['preflight', '--format', 'json', '--results-dir', harness.results, *harness.common()]
                if not mode:
                    self.assertEqual(harness.command(*line).returncode, 0)
                else:
                    preflight = harness.start(*line, env={'WRAP_MODE': mode})
                    pid = None
                    try:
                        pid = stand_in(harness, 'preflight')
                    finally:
                        preflight.kill()
                        preflight.wait(timeout=30)
                        if pid:
                            os.kill(pid, signal.SIGKILL)
                        preflight.communicate(timeout=60)
                self.assertTrue(os.listdir(harness.results))
                self.assertFalse(os.path.lexists(harness.results / 'latest'))
        step = re.search(r'(?ms)^1\. (.*?)(?=^\d\. )', self.page().split('## After a killed supervisor')[1]).group(1)
        said = [part for part in re.split(r'(?<=\.)\s+', ' '.join(step.split())) if '`preflight`' in part]
        self.assertTrue(said)
        self.assertRegex(said[0], r'(?i)\b(?:never|no|not)\b[^.]*`latest`|`latest`[^.]*\b(?:never|no|not)\b')

    def test_each_cause_of_a_missing_verdict_that_the_page_names_gives_none(self):
        harness = own_harness(self)
        bad = harness.root / 'bad.json'
        bad.write_text('{not json')
        causes = {'command line': ['--nope'], 'option value': ['--max-turns', '0'], 'plan': ['--plan', bad],
                  'project': ['--project', harness.root / 'nowhere'], 'endpoint': ['--endpoint', bad],
                  'environment': ['--environment', bad], 'resources': ['--resources', bad],
                  'agent profile': ['--agent-profile', bad], 'root': ['--uid', '0'],
                  'network mode': ['--network', 'host'], 'evidence directory': ['--results-dir', bad]}
        part = ' '.join(self.page().split('## When a field is missing')[1].split('\n- ')[1].split())
        for cause, extra in causes.items():
            with self.subTest(cause=cause):
                # The later option of a pair wins, so each case changes one thing of a run that would pass.
                result = harness.command('run', '--format', 'json', '--project', harness.root / 'project', '--plan',
                                         harness.plan, '--results-dir', harness.results, *harness.common(), *extra)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertNotIn('verdict', document(result))
                self.assertRegex(part, rf'\b{cause}\b')

    def test_a_refused_command_line_prints_its_reason_on_stderr_in_json(self):
        result = self.harness.command('run', '--nope', '--format', 'json')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr)['reason'], 'invalid-arguments')
        text = self.harness.command('run', '--nope')
        self.assertEqual(text.stdout, '')

    def test_a_busy_lease_names_the_holder_and_preflight_gives_the_same_reason(self):
        holder = subprocess.Popen([sys.executable, '-c', HOLDER, str(self.harness.lease)], text=True,
                                  stdout=subprocess.PIPE, env=self.harness.environment_for(), start_new_session=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'held')
            run = self.harness.run()
            busy = document(run)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(busy['infrastructure']['reason'], 'host-admission-busy')
            self.assertEqual(set(busy['infrastructure']['holder']), {'pid', 'op', 'started_unix', 'age_seconds', 'alive'})
            self.assertEqual(busy['infrastructure']['holder']['pid'], holder.pid)
            preflight = document(self.harness.command('preflight', '--format', 'json', '--results-dir',
                                                      self.harness.results, *self.harness.common()))
            self.assertEqual(preflight['reason'], 'host-admission-busy')
        finally:
            holder.kill()
            holder.wait(timeout=30)

    def page_words(self, command, must):
        return page_words(command, must, {'RUN_DIR': self.run_dir, 'RESULTS_DIR': str(self.harness.results),
                                          'PROJECT_DIR': str(self.harness.root / 'project'),
                                          'LOCK_FILE': str(self.harness.lease)})

    def test_the_diff_apply_report_and_cleanup_lines_of_the_page_run_as_written(self):
        self.run_dir = self.pass_document['run_dir']
        diff = self.harness.command(*self.page_words('diff', ['--run', '--format']))
        self.assertEqual(diff.returncode, 0, diff.stderr)
        self.assertEqual(document(diff)['document_type'], 'run_diff')
        stat = self.harness.command(*self.page_words('diff', ['--run', '--stat']))
        self.assertEqual(stat.returncode, 0, stat.stderr)
        check = self.harness.command(*self.page_words('apply', ['--run', '--check']))
        self.assertEqual(check.returncode, 0, check.stderr)
        report = self.harness.command(*self.page_words('report', ['--run']))
        self.assertEqual(report.returncode, 0, report.stderr)
        cleanup = self.harness.command(*self.page_words('cleanup', ['--run', '--json']))
        self.assertEqual(document(cleanup)['document_type'], 'run_cleanup')
        self.assertTrue(document(cleanup)['dry_run'])
        leftovers = self.harness.command(*self.page_words('leftovers', ['--results-dir', '--json']))
        self.assertTrue({'leftovers', 'unclassified', 'active_resources'} <= set(document(leftovers)))

    def test_a_run_id_is_refused_where_the_page_says_it_is(self):
        run_id = self.pass_document['run_id']
        results = str(self.harness.results)
        self.assertEqual(document(self.harness.command('diff', '--run', run_id, '--results-dir', results,
                                                       '--project', self.harness.root / 'project',
                                                       '--format', 'json'))['reason'], 'run-not-found')
        self.assertEqual(self.harness.command('report', '--run', run_id, '--results-dir', results).returncode, 2)

    def test_the_receipt_file_is_overwritten(self):
        receipt = self.harness.root / 'receipt.json'
        receipt.write_text('OLD CONTENT')
        result = self.harness.command('ensure-image', '--format', 'json', '--image', 'pi-agent-tests:core-1.11.0',
                                      '--policy', 'reuse', '--receipt', receipt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(document(result)['action'], 'reused')
        self.assertIn('alias', document(result))
        self.assertEqual(json.loads(receipt.read_text())['action'], 'reused')

    def test_a_layered_receipt_has_no_alias(self):
        harness = own_harness(self)
        dockerfile = harness.root / 'context' / 'Dockerfile'
        dockerfile.parent.mkdir()
        dockerfile.write_text('FROM pi-base\n')
        result = harness.command('ensure-image', '--format', 'json', '--from-image', 'admitted-image:1', '--image',
                                 'project-image:1', '--dockerfile', dockerfile, '--lock-file', harness.lease,
                                 env={'FAKE_DOCKER_LAYERS': '1'})
        receipt = document(result)
        self.assertEqual((result.returncode, receipt['action']), (0, 'layered'), result.stdout)
        self.assertEqual(receipt['reference'], 'project-image:1')
        self.assertNotIn('alias', receipt)

    def test_the_holder_is_null_when_the_lease_has_no_record(self):
        harness = own_harness(self)
        hold_lease(self, harness)
        busy = document(harness.run())
        self.assertEqual(busy['infrastructure']['reason'], 'host-admission-busy')
        self.assertIsNone(busy['infrastructure']['holder'])

    def test_the_egress_proof_record_has_the_named_fields(self):
        harness = own_harness(self)
        result = harness.run(network='endpoint-only')
        blocked = document(result)
        self.assertEqual(blocked['infrastructure']['reason'], 'egress-not-contained', result.stderr)
        self.assertEqual(blocked['network']['mode'], 'endpoint-only')
        proof = json.loads((Path(blocked['run_dir']) / 'egress' / 'proof.json').read_text())
        self.assertIs(proof['passed'], False)
        self.assertEqual(proof['failed'], [])
        self.assertTrue(proof['incomplete'])  # the fake docker stops the proof before its first check

    def test_a_run_signalled_during_its_stage_exits_2_and_a_preflight_signalled_exits_130(self):
        for output_format in ('text', 'json'):
            with self.subTest(format=output_format):
                harness = own_harness(self)
                run = harness.start('run', '--format', output_format, '--project', harness.root / 'project', '--plan',
                                    harness.plan, '--results-dir', harness.results, *harness.common(),
                                    env={'WRAP_MODE': 'agent_sleep'})
                try:
                    wait_for(lambda: (harness.state / 'agent.started').exists(), 'the agent stage to start')
                    self.assertIsNone(run.poll())
                    run.send_signal(signal.SIGINT)
                    out, err = run.communicate(timeout=120)
                finally:
                    if run.poll() is None:
                        run.kill()
                        run.communicate(timeout=60)
                signalled = self.assert_sealed_exit(subprocess.CompletedProcess(run.args, run.returncode, out, err),
                                                    EXIT_BY_SIGNAL)
                self.assertEqual(signalled['status'], 'INTERRUPTED')
                self.assertEqual(signalled['verdict']['outcome'], 'cancelled')
                self.assertEqual(signalled['verdict']['attribution'], 'operator')
                self.assertEqual(signalled['termination']['process_exit_code'], 130)
        preflight = self.harness.start('preflight', '--format', 'json', '--results-dir', self.harness.results,
                                       *self.harness.common(), env={'WRAP_MODE': 'preflight_sleep'})
        try:
            stand_in(self.harness, 'preflight')
            preflight.send_signal(signal.SIGINT)
            out, _ = preflight.communicate(timeout=120)
        finally:
            if preflight.poll() is None:
                preflight.kill()
        self.assertEqual(preflight.returncode, 130)
        interrupted = json.loads(out)
        self.assertEqual((interrupted['status'], interrupted['reason'], interrupted['exit_code']),
                         ('INTERRUPTED', 'interrupted', 130))

    def test_a_signalled_ensure_image_or_doctor_exits_130(self):
        commands = {'ensure-image': ['ensure-image', '--image', 'pi-agent-tests:core-1.11.0', '--lock-file'],
                    'doctor': ['doctor', '--probe-image', '--skip-network', '--lock-file']}
        for name, arguments in commands.items():
            with self.subTest(command=name):
                harness = own_harness(self)
                run = harness.start(*arguments, harness.lease, '--format', 'json', env={'WRAP_MODE': 'probe_sleep'})
                try:
                    stand_in(harness, 'probe')
                    run.send_signal(signal.SIGINT)
                    out, _ = run.communicate(timeout=120)
                finally:
                    if run.poll() is None:
                        run.kill()
                        run.communicate(timeout=60)
                self.assertEqual(run.returncode, 130)
                self.assertEqual(json.loads(out)['status'], 'INTERRUPTED')

    def start_waiting_run(self, results):
        """A run that waits for the host lease, which a process of this test holds; returns the holder, the run and
        its run directory once the run has created it."""
        holder = subprocess.Popen([sys.executable, '-c', HOLD_FLOCK, str(self.harness.lease)], stdout=subprocess.PIPE,
                                  text=True, env=self.harness.environment_for(), start_new_session=True)
        self.assertEqual(holder.stdout.readline().strip(), 'held')
        before = set(os.listdir(results))
        run = self.harness.start('run', '--format', 'json', '--project', self.harness.root / 'project', '--plan',
                                 self.harness.plan, '--results-dir', results, '--lock-wait-seconds', '30',
                                 *self.harness.common())
        run_dir = wait_for(lambda: new_directory(results, before), 'the run to create its directory')
        return holder, run, run_dir

    def test_a_run_killed_while_waiting_for_the_lease_leaves_latest_on_the_earlier_run_in_a_shared_directory(self):
        # Another run of this directory is admitted first, so that it is the one `latest` names.
        earlier = document(self.harness.run())['run_dir']
        self.assertEqual(os.path.realpath(self.harness.results / 'latest'), os.path.realpath(earlier))
        holder, run, _ = self.start_waiting_run(self.harness.results)
        try:
            self.assertIsNone(run.poll())
            run.kill()
            run.wait(timeout=30)
        finally:
            holder.kill()
            holder.wait(timeout=30)
        self.assertEqual(os.path.realpath(self.harness.results / 'latest'), os.path.realpath(earlier))
        self.assertEqual(json.loads((Path(earlier) / 'result.json').read_text())['status'], 'PASS')

    def test_in_a_new_directory_a_run_killed_while_waiting_leaves_no_latest(self):
        results = self.harness.root / 'results-waiting'
        results.mkdir()
        holder, run, run_dir = self.start_waiting_run(results)
        try:
            self.assertIsNone(run.poll())
            run.kill()
            run.wait(timeout=30)
        finally:
            holder.kill()
            holder.wait(timeout=30)
        self.assertFalse(os.path.lexists(results / 'latest'))
        self.assertFalse((results / run_dir / 'result.json').exists())

    def test_an_interrupted_stage_is_cancelled_by_the_operator(self):
        record = copy.deepcopy(self.pass_document)
        record['termination']['reason'] = 'interrupted'
        record['invocation']['status'] = 'not_verified'
        record['agents'][0]['process'].update(interrupts_applied=['command'], segments=[],
                                              evidence={'completion_verified': False})
        verdict = outcomes.verdict(record)
        self.assertEqual((verdict['outcome'], verdict['attribution'], verdict['reason']),
                         ('cancelled', 'operator', 'interrupted'))


class KilledSupervisor(unittest.TestCase):
    """The steps of the page after a lost supervisor, run with its own command lines against what the runner left."""

    def setUp(self):
        self.harness = own_harness(self)
        self.results = self.harness.results

    def run_arguments(self):
        return ['run', '--format', 'json', '--project', self.harness.root / 'project', '--plan', self.harness.plan,
                '--results-dir', self.results, *self.harness.common()]

    def kill_in(self, stage):
        """Kill the supervisor of a run while `stage` runs, then end the stand-in it leaves behind."""
        run = self.harness.start(*self.run_arguments(), env={'WRAP_MODE': stage + '_sleep'})
        try:
            pid = stand_in(self.harness, stage)
            self.assertIsNone(run.poll())
            run.kill()
            run.wait(timeout=30)
            os.kill(pid, signal.SIGKILL)
        finally:
            if run.poll() is None:
                run.kill()
            run.communicate(timeout=60)
        return Path(os.path.realpath(self.results / 'latest'))

    def values(self, run_dir):
        return {'RUN_DIR': str(run_dir), 'RESULTS_DIR': str(self.results), 'LOCK_FILE': str(self.harness.lease)}

    def cleanup_line(self, run_dir):
        return page_words('cleanup', ['--run', '--json'], self.values(run_dir))

    def follow_the_page(self):
        """Steps 1 to 4: returns what step 3 makes of the run, its directory and the end of `cleanup --yes`.

        The rule of step 3 is read from the page."""
        run_dir = Path(os.path.realpath(self.results / 'latest'))
        listed = self.harness.command(*page_words('leftovers', ['--results-dir', '--json'], self.values(run_dir)))
        self.assertEqual(listed.returncode, 0, listed.stderr)
        decision = rule_of_step_3()(run_dir)
        preview = self.harness.command(*self.cleanup_line(run_dir))
        self.assertEqual(document(preview)['status'], 'DRY_RUN', preview.stdout)
        cleaned = self.harness.command(*self.cleanup_line(run_dir), '--yes')
        return decision, run_dir, cleaned

    def assert_lost_and_stays_lost(self, outcome, verdict):
        """The first pass and a second one call the run lost, although cleanup has written a verdict by then."""
        decision, run_dir, cleaned = self.follow_the_page()
        self.assertEqual((decision, document(cleaned)['status'], cleaned.returncode), ('lost', 'CLEANED', 0))
        sealed = json.loads((run_dir / 'result.json').read_text())
        self.assertEqual((sealed['status'], sealed['verdict']['outcome']), (outcome, verdict))
        self.assertEqual(sealed['infrastructure']['reason'], LOST)
        self.assertEqual(self.follow_the_page()[0], 'lost')

    def test_the_listing_of_step_2_keeps_a_run_that_has_no_stage_yet_as_active(self):
        before = set(os.listdir(self.results))
        run = self.harness.start(*self.run_arguments(), env={'WRAP_MODE': 'probe_sleep'})
        pid = None
        try:
            pid = stand_in(self.harness, 'probe')
            run_dir = self.results / wait_for(lambda: new_directory(self.results, before), 'the run directory')
            (self.harness.state / 'leftover').write_text(json.loads((run_dir / 'identity.json').read_text())['run_id'])
            listed = document(self.harness.command(*page_words('leftovers', ['--results-dir', '--json'],
                                                               self.values(run_dir))))
            self.assertIsNone(run.poll())
            self.assertEqual((listed['leftovers'], listed['active_resources']), ([], 1))
        finally:
            run.kill()
            run.wait(timeout=30)
            if pid:
                os.kill(pid, signal.SIGKILL)
            run.communicate(timeout=60)

    def test_a_run_killed_in_preflight_is_lost_although_cleanup_writes_an_endpoint_error(self):
        self.kill_in('preflight')
        # The decision table would answer this outcome with a new preflight: the page says not to act on it.
        self.assert_lost_and_stays_lost('BLOCKED', 'endpoint_error')

    def test_a_run_killed_in_the_agent_stage_is_lost_although_cleanup_writes_fail(self):
        run_dir = self.kill_in('agent')
        self.assertFalse((run_dir / 'result.json').exists())
        report = self.harness.command('report', '--run', run_dir, '--results-dir', self.results)
        self.assertEqual(report.returncode, 2)
        self.assertIn('no sealed result', report.stderr)
        mismatch = document(self.harness.command('cleanup', '--run', run_dir, '--results-dir', self.results,
                                                 '--lock-file', self.harness.root / 'other-lease', '--json'))
        self.assertEqual(mismatch['reason'], 'cleanup-lease-mismatch')
        self.assertIn(str(self.harness.lease), mismatch['remedy'])
        self.assert_lost_and_stays_lost('FAIL', 'infrastructure_fault')
        self.assertEqual(self.harness.command('report', '--run', run_dir, '--results-dir', self.results).returncode, 0)

    def test_a_run_killed_after_its_seal_is_judged_as_any_other_and_cleanup_keeps_its_result(self):
        marker = self.harness.root / 'sealed'
        run = subprocess.Popen([sys.executable, '-c', SEALED_THEN_WAIT, str(marker),
                                *map(str, self.run_arguments())], env=self.harness.environment_for(),
                               cwd=str(self.harness.root / 'home'), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
        try:
            wait_for(marker.exists, 'the supervisor to seal its record')
            self.assertIsNone(run.poll())
        finally:
            run.kill()
            run.communicate(timeout=60)
        run_dir = Path(os.path.realpath(self.results / 'latest'))
        sealed = (run_dir / 'result.json').read_bytes()
        (self.harness.state / 'leftover').write_text(json.loads(sealed)['run_id'])
        listed = document(self.harness.command(*page_words('leftovers', ['--results-dir', '--json'],
                                                           self.values(run_dir))))
        self.assertEqual([row['run_state'] for row in listed['leftovers']], ['sealed'])
        decision, _, cleaned = self.follow_the_page()
        self.assertEqual((decision, document(cleaned)['status'], cleaned.returncode), ('finished', 'CLEANED', 0),
                         cleaned.stdout)
        self.assertEqual(document(cleaned)['finalization'], {'action': 'already_sealed'})
        self.assertFalse((self.harness.state / 'leftover').exists())
        self.assertEqual((run_dir / 'result.json').read_bytes(), sealed)
        self.assertEqual(json.loads(sealed)['verdict']['outcome'], 'pass')

    def test_without_docker_a_run_after_a_lost_one_names_the_registry_and_the_page_says_so(self):
        self.kill_in('agent')
        nothing = self.harness.root / 'no-docker'
        nothing.mkdir()
        blocked = document(self.harness.command(*self.run_arguments(), env={'PATH': str(nothing)}))
        self.assertEqual(blocked['infrastructure']['reason'], 'host-registry-unsafe')
        page = (SCRIPTS.parent / 'references' / 'AUTOMATION.md').read_text(encoding='utf-8')
        row = next(line for line in page.splitlines() if line.startswith('| Host lease and runner state'))
        self.assertRegex(row.strip('| ').split('|')[-1], r'`host-registry-unsafe`[^.]*\bDocker\b')

    def test_cleanup_ends_as_the_table_of_the_page_says(self):
        run_dir = self.kill_in('agent')
        (self.harness.state / 'leftover').write_text(json.loads((run_dir / 'identity.json').read_text())['run_id'])
        line = self.cleanup_line(run_dir)
        seen = []

        def note(returncode, out):
            report = json.loads(out)
            seen.append((returncode, report['status']))
            return report

        preview = self.harness.command(*line)
        note(preview.returncode, preview.stdout)
        release = hold_lease(self, self.harness)
        busy = self.harness.command(*line, '--yes')
        self.assertEqual(note(busy.returncode, busy.stdout)['reason'], 'host-admission-busy')
        release()
        stuck = self.harness.command(*line, '--yes', env={'WRAP_MODE': 'rm_fail'})
        self.assertNotIn('reason', note(stuck.returncode, stuck.stdout))
        self.assertFalse((run_dir / 'result.json').exists())
        removal = self.harness.start(*line, '--yes', env={'WRAP_MODE': 'rm_sleep'})
        try:
            stand_in(self.harness, 'rm')
            removal.send_signal(signal.SIGINT)
            out, _ = removal.communicate(timeout=120)
        finally:
            if removal.poll() is None:
                removal.kill()
                removal.communicate(timeout=60)
        self.assertNotIn('reason', note(removal.returncode, out))
        cleaned = self.harness.command(*line, '--yes')
        note(cleaned.returncode, cleaned.stdout)
        refused = self.harness.command('cleanup', '--nope', '--json')
        self.assertEqual((refused.returncode, refused.stdout), (2, ''))
        page = (SCRIPTS.parent / 'references' / 'AUTOMATION.md').read_text(encoding='utf-8')
        rows = [(int(code), status) for code, status in re.findall(r'^\| (\d+), `status` `([A-Z_]+)`', page, re.M)]
        self.assertEqual(sorted(rows), sorted(seen))
        self.assertIn('\n| no document |', page)


def _remove(harness):
    import shutil
    shutil.rmtree(str(harness.root), ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
