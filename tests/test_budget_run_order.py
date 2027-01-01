"""The run after a run with an application helper starts, because the run is sealed before its owner proof is published.

A native tool budget and a compiled application use such a helper. The proof lists every file of the run directory, and
the next admission under the lease refuses to start when one was added or changed. Here the real `run_suite`, admission,
registry, seal and proof work in their real order; Docker, the image and the model are fixtures.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest import mock
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runs_fixture as fixtures
import test_application_dispatch as dispatch_fixtures
import test_application_parallel_execution as application_fixtures
import test_experiments as experiment_fixtures
import test_indexed_experiments as indexed_fixtures
import test_parallel_contract as contract_fixtures
import test_parallel_engine as engine_fixtures
import test_results as results
import test_run_advice as advice
import application_owner_cleanup as proofs
import experiments
import indexed_execution
import inference_broker
import outcomes
import ownership_registry as registry
import parallel_engine
import parallel_execution
import pi_lab as lab
import release_contracts
import resources
import run_store
import stage_control as controls

ADMISSION = resources.admission_lock


def docker(argv, *unused, **unused_options):
    """The only Docker call of an admission here: which daemon is it."""
    if list(argv[:2]) == ['docker', 'info']:
        return argparse.Namespace(returncode=0, stdout='fixture-daemon\n', stderr='')
    return argparse.Namespace(returncode=1, stdout='', stderr='No such object')


def without_docker(case, top):
    """No real Docker for `case`: the runner gets the answers of `docker`, a `docker` on PATH refuses."""
    tools = top / 'bin'
    tools.mkdir()
    (tools / 'docker').write_text(advice.REFUSING_DOCKER)
    (tools / 'docker').chmod(0o755)
    for patcher in (mock.patch.object(lab, 'command', side_effect=docker),
                    mock.patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ.get('PATH', '/usr/bin:/bin')})):
        patcher.start()
        case.addCleanup(patcher.stop)


class Lease(unittest.TestCase):
    """What the lease at `self.lease` says after a run."""

    def admitted(self):
        """Whether the next operation under the lease starts."""
        try:
            with resources.admission_lock(str(self.lease), 0):
                return True
        except resources.AdmissionError as exc:
            self.assertEqual(exc.reason, 'host-registry-unsafe')
            return False

    def proofs(self):
        lease = Path(self.lease)
        return sorted(lease.parent.glob(lease.name + '.registry*/custody/*/finalized/recovery.json'))


class Runs(Lease):
    """One lease with its registry, and runs of the real `run_suite` one after another under it."""

    def setUp(self):
        self.top = fixtures.isolate(self)
        self.args = results.fixture(self.top)
        self.args.format = 'json'
        self.lease = Path(self.args.lock_file)
        self.results = Path(self.args.results_dir)
        without_docker(self, self.top)

    def run_once(self, stage=lambda: None, helpers=1, released=True):
        """(exit code, run directory) of one run whose agent stage uses `helpers` application helpers, then does `stage`."""
        def fake(args, image, run, workspace, label, operation, **unused):
            self.stages.append(label)
            (run / label).mkdir()
            if operation[0] == 'agent':
                self.launched = True
                owner = registry.CURRENT.get()
                for number in range(helpers):
                    advice.finished_helper(owner, run, f'pi-application-{number}', dict(owner.binding), released)
                stage()
            if operation[0] == 'check':  # what says under which lease the run was admitted
                stage_id = str(uuid.uuid4())
                control = self.top / 'controls' / stage_id
                control.mkdir(parents=True, mode=0o700)
                controls.create(run, workspace, label, 'check', None, control, self.top / 'children' / stage_id, stage_id,
                                'pi-lab-fixture', args.lock_file)
            lab.save(run / label / 'process.json', {'exit_code': 0, 'cleanup_confirmed': True})
            return {'exit_code': 0, 'cleanup_confirmed': True}
        self.launched = False
        self.stages = []
        with contextlib.ExitStack() as stack:
            results.mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=fake))
            self.stdout, self.stderr = io.StringIO(), io.StringIO()
            stack.enter_context(contextlib.redirect_stdout(self.stdout))
            stack.enter_context(contextlib.redirect_stderr(self.stderr))
            stack.enter_context(mock.patch.dict(lab.OUTPUT, format='json'))
            code = lab.run_suite(self.args)
            self.image_probes = lab.probe_image.call_count
        return code, (self.results / 'latest').resolve()

    def result(self, root):
        return json.loads((root / 'result.json').read_text())


class OrderTests(Runs):
    def test_runs_with_a_helper_follow_each_other_however_each_ended(self):
        def interrupted():
            raise KeyboardInterrupt

        def failed():
            raise lab.LabError('Synthetic failure', 'fixture')
        for number, (name, stage, code, status) in enumerate((
                ('passed', lambda: None, 0, 'PASS'), ('interrupted', interrupted, 2, 'INTERRUPTED'),
                ('failed', failed, 1, 'FAIL'), ('passed again', lambda: None, 0, 'PASS')), 1):
            with self.subTest(name):
                ended, root = self.run_once(stage)
                self.assertTrue(self.launched, 'the run was admitted and reached its agent')
                self.assertEqual((ended, self.result(root)['status']), (code, status))
                self.assertEqual(len(self.proofs()), number)
                self.assertTrue(self.admitted())

    def test_nothing_is_written_into_the_run_after_the_proof(self):
        seen = []
        publish = proofs.finalize_current

        def noted(owner):
            seen.append((owner.runroot / 'result.json').is_file())
            before = {path: path.stat().st_mtime_ns for path in owner.runroot.rglob('*') if path.is_file()}
            publish(owner)
            seen.append(before)
        with mock.patch.object(proofs, 'finalize_current', side_effect=noted):
            code, root = self.run_once()
        self.assertEqual(code, 0)
        self.assertIs(seen[0], True, 'the run was sealed before its proof')
        self.assertEqual({path: path.stat().st_mtime_ns for path in root.rglob('*') if path.is_file()}, seen[1])

    def test_a_run_counts_as_covered_by_a_published_proof_only_once_it_is_over(self):
        seen = []

        def interrupted():
            seen.append(run_store.proof_published(registry.CURRENT.get().runroot, self.lease))
            raise KeyboardInterrupt
        code, root = self.run_once(interrupted)
        self.assertEqual(seen, [False])
        self.assertTrue(run_store.proof_published(root, self.lease))

    def test_a_run_with_two_helpers_publishes_both_proofs(self):
        code, root = self.run_once(helpers=2)
        self.assertEqual((code, len(self.proofs())), (0, 2))
        self.assertTrue(self.admitted())

    def test_a_run_without_a_helper_publishes_none(self):
        code, root = self.run_once(helpers=0)
        self.assertEqual((code, self.proofs()), (0, []))
        self.assertTrue(self.admitted())

    def test_a_run_that_was_changed_after_its_proof_is_refused(self):
        for change in ('added', 'changed', 'removed'):
            with self.subTest(change):
                self.setUp()
                code, root = self.run_once()
                self.assertTrue(self.admitted())
                if change == 'added':
                    (root / 'note.txt').write_text('text')
                elif change == 'changed':
                    (root / 'result.json').write_text((root / 'result.json').read_text() + ' ')
                else:
                    (root / 'summary.json').unlink()
                self.assertFalse(self.admitted())

    def test_scoring_after_a_cancel_is_not_tried_once_the_proof_covers_the_run(self):
        def interrupted():
            raise KeyboardInterrupt
        self.args.score_after_cancel = True
        with mock.patch.object(lab, 'score_artifacts') as score:
            code, root = self.run_once(interrupted)
        score.assert_not_called()
        self.assertEqual(self.result(root)['scoring']['reason'], 'post_cancellation_scoring_unavailable')
        self.assertTrue(self.admitted())

    def test_an_interrupt_while_the_lease_closes_waits_for_the_proof(self):
        publish = proofs.finalize_current

        def interrupted(owner):
            os.kill(os.getpid(), signal.SIGINT)
            publish(owner)
        with mock.patch.object(proofs, 'finalize_current', side_effect=interrupted), \
                self.assertRaises(KeyboardInterrupt):
            self.run_once()
        self.assertEqual(self.result((self.results / 'latest').resolve())['status'], 'PASS')
        self.assertEqual(json.loads(self.stdout.getvalue())['status'], 'PASS', 'the caller learns how the run ended')
        self.assertTrue(self.admitted())


    def test_a_held_interrupt_is_delivered_after_the_lease_has_closed(self):
        close, publish, events = registry.Registry.close, proofs.finalize_current, []

        def closing(owner):
            close(owner)
            events.append('closed')

        def interrupted(owner):
            os.kill(os.getpid(), signal.SIGINT)
            publish(owner)

        def handler(*unused):
            events.append('interrupt')
            raise KeyboardInterrupt
        previous = signal.signal(signal.SIGINT, handler)
        try:
            with mock.patch.object(proofs, 'finalize_current', side_effect=interrupted), \
                    mock.patch.object(registry.Registry, 'close', closing), self.assertRaises(KeyboardInterrupt):
                self.run_once()
        finally:
            signal.signal(signal.SIGINT, previous)
        self.assertEqual(events, ['closed', 'interrupt'])


class UnpublishedProofTests(Runs):
    """A proof that is not published is no pass, for the caller and for everything that reads the run afterwards."""

    def command(self, *argv):
        out = io.TextIOWrapper(io.BytesIO(), encoding='utf-8')
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()) as err, mock.patch.dict(lab.OUTPUT), \
                mock.patch.object(sys, 'stdin', io.StringIO('')):
            code = lab.cli([*argv, '--results-dir', str(self.results)])
        out.flush()
        return code, out.buffer.getvalue().decode() + err.getvalue()

    def refused(self, code, root):
        self.assertEqual((code, self.result(root)['exit_code'], self.result(root)['status']), (1, 1, 'FAIL'))
        self.assertEqual(self.result(root)['verdict']['outcome'], 'infrastructure_fault')
        self.assertEqual(self.result(root)['infrastructure']['reason'], 'host-registry-unsafe')
        self.assertEqual(json.loads((root / 'summary.json').read_text())['status'], 'FAIL')
        for words in (['runs', 'list'], ['status', '--run', str(root)], ['report', '--run', str(root)]):
            text = self.command(*words)[1]
            self.assertIn('FAIL', text, words)
            self.assertNotIn('PASS', text, words)
        project = {path: path.read_bytes() for path in Path(self.args.project).rglob('*') if path.is_file()}
        self.assertNotEqual(self.command('apply', '--run', str(root), '--project', self.args.project, '--yes')[0], 0)
        self.assertEqual({path: path.read_bytes() for path in Path(self.args.project).rglob('*') if path.is_file()}, project)
        self.assertFalse(self.admitted())
        self.assertEqual(self.run_once()[0], 2)
        self.assertFalse(self.launched, 'the next run stays refused')

    def test_a_failure_at_each_step_up_to_the_proof_is_no_pass(self):
        for name, target, attribute in (('the check before the seal', proofs, 'ready_for_proof'),
                                        ('the basis of the proof', proofs, '_runtime_basis'),
                                        ('the publication', proofs, 'finalize_current')):
            with self.subTest(name):
                self.setUp()
                with mock.patch.object(target, attribute, side_effect=registry.RegistryError('synthetic')):
                    code, root = self.run_once()
                self.refused(code, root)

    def test_a_disk_that_refuses_the_proof_is_no_pass(self):
        import registry_maintenance as maintenance
        full = OSError(28, 'No space left on device')
        for name, target, attribute in (('its directory', maintenance._Receipt, 'create'),
                                        ('its text', maintenance._Receipt, 'publish'),
                                        ('its entry in the index', proofs, '_publish_index')):
            with self.subTest(name):
                self.setUp()
                launch = advice.finished_helper

                def helper(*words):
                    record = launch(*words)  # which uses the same functions for the custody of the helper
                    patcher = mock.patch.object(target, attribute, side_effect=full)
                    patcher.start()
                    self.addCleanup(patcher.stop)
                    self.full = patcher
                    return record
                with mock.patch.object(advice, 'finished_helper', side_effect=helper):
                    code, root = self.run_once()
                self.full.stop()
                self.refused(code, root)

    def ended(self):
        """(exit code of the command, run directory, document) of a run that a signal may end, as the command line ends it."""
        previous = {kind: signal.getsignal(kind) for kind in resources.INTERRUPT_SIGNALS}
        resources.install_interrupt_handlers()
        try:
            code, _ = self.run_once()
        except KeyboardInterrupt:
            code = 130
        finally:
            for kind, handler in previous.items():
                signal.signal(kind, handler)
        return code, (self.results / 'latest').resolve(), json.loads(self.stdout.getvalue())

    def full(self, *unused, **unused_options):
        raise OSError(28, 'No space left on device')

    def test_a_signal_does_not_hide_that_the_proof_was_not_published(self):
        withdraw = outcomes.Attempt.withdraw
        for kind in (signal.SIGINT, signal.SIGTERM):
            def send():
                os.kill(os.getpid(), kind)

            def publication(*unused):
                send()
                self.full()

            def before(attempt):
                send()
                withdraw(attempt)

            def during(attempt):
                (attempt.root / 'summary.json').unlink()
                send()
                withdraw(attempt)

            def after(attempt):
                withdraw(attempt)
                send()
            for name, publish, taken_back in (
                    ('while it is published', publication, withdraw), ('before the result is taken back', self.full, before),
                    ('while it is taken back', self.full, during), ('after it was taken back', self.full, after)):
                with self.subTest(signal=kind.name, when=name):
                    self.setUp()
                    with mock.patch.object(proofs, 'finalize_current', side_effect=publish), \
                            mock.patch.object(outcomes.Attempt, 'withdraw', taken_back):
                        code, root, document = self.ended()
                    self.assertEqual((document['status'], document['exit_code']), ('FAIL', 1))
                    self.assertEqual(json.loads(self.stderr.getvalue())['reason'], 'host-registry-unsafe')
                    self.refused(code, root)

    def test_a_signal_that_the_mask_does_not_hold_waits_as_well(self):
        # A signal can arrive just before it is blocked, or in another thread: Python then runs the handler inside the section.
        def publication(*unused):
            signal.raise_signal(signal.SIGINT)
            resources.raise_interrupt(signal.SIGINT, None)
            self.full()
        with mock.patch.object(proofs, 'finalize_current', side_effect=publication):
            code, root, document = self.ended()
        self.assertEqual(document['status'], 'FAIL')
        self.refused(code, root)

    def not_complete(self, root):
        """No view shows the pass that result.json still says."""
        self.assertEqual(self.result(root)['status'], 'PASS')
        self.assertTrue(run_store.proof_missing(root))
        for words in (['runs', 'list'], ['status', '--run', str(root)], ['runs', 'show', root.name], ['status'],
                      ['runs', 'list', '--format', 'json'], ['status', '--run', str(root), '--format', 'json']):
            code, text = self.command(*words)
            self.assertEqual(code, 0, text)
            self.assertIn('RUNNING', text, words)
            self.assertNotIn('PASS', text, words)
        self.assertIn(f'REGISTRY-RECOVERY.md, "{run_store.BLOCKED_LEASE}"', self.command('status', '--run', str(root))[1])
        project = ['--project', self.args.project]
        for words in (['report'], ['diff', *project], ['apply', *project, '--check'], ['apply', *project, '--yes'],
                      ['apply', *project, '--yes', '--allow-failed']):
            code, text = self.command(*words, '--run', str(root))
            self.assertEqual(code, 2, words)
            self.assertIn('[run-not-sealed]', text, words)
        self.assertFalse(self.admitted())

    def test_a_result_that_cannot_be_taken_back_is_no_pass_anywhere(self):
        def interrupted(*unused):
            os.kill(os.getpid(), signal.SIGINT)
            self.full()
        for name, publish in (('no signal', self.full), ('a signal', interrupted)):
            with self.subTest(name):
                self.setUp()
                with mock.patch.object(proofs, 'finalize_current', side_effect=publish), \
                        mock.patch.object(outcomes.Attempt, 'withdraw', side_effect=PermissionError(13, 'Permission denied')):
                    code, root, document = self.ended()
                self.assertEqual((code, document['status'], document['exit_code']), (2, 'BLOCKED', 2))
                self.assertEqual(document['infrastructure']['reason'], 'evidence_finalization_failed')
                failure = json.loads(self.stderr.getvalue())
                self.assertIn(str(root), failure['message'])
                self.not_complete(root)

    def test_a_runner_that_was_killed_before_the_proof_leaves_no_pass(self):
        child = os.fork()
        if not child:
            with mock.patch.object(proofs, 'finalize_current', side_effect=lambda *unused: os.kill(os.getpid(), signal.SIGKILL)):
                self.run_once()
            os._exit(0)
        self.assertEqual(os.WTERMSIG(os.waitpid(child, 0)[1]), signal.SIGKILL)
        self.not_complete((self.results / 'latest').resolve())

    def test_an_index_that_is_empty_or_cannot_be_read_is_no_proof(self):
        code, root = self.run_once()
        self.assertEqual((code, run_store.proof_missing(root)), (0, False))
        (record,) = [value for value in registry.Registry(Path(str(self.lease) + '.registry'), create=False).load(observe=True)
                     if value.get('application_helper') is True]
        index = proofs._index(registry.Registry(Path(str(self.lease) + '.registry'), create=False), record)
        whole = index.read_bytes()
        for name, body in (('empty', b''), ('cut', whole[:20]), ('no document', b'[]'), ('no text', b'\xff\xfe')):
            with self.subTest(name):
                index.write_bytes(body)
                self.not_complete(root)
        index.write_bytes(whole)
        self.assertFalse(run_store.proof_missing(root))
        index.unlink()
        index.mkdir()
        self.assertTrue(run_store.proof_missing(root))

    def test_a_result_that_is_taken_back_goes_with_its_summary(self):
        finalize, calls = outcomes.Attempt.finalize, []

        def once(attempt):
            calls.append(1)
            return finalize(attempt) if len(calls) == 1 else self.full()
        with mock.patch.object(proofs, 'finalize_current', side_effect=self.full), \
                mock.patch.object(outcomes.Attempt, 'finalize', once):
            code, root, document = self.ended()
        self.assertEqual((code, document['status']), (2, 'BLOCKED'))
        self.assertEqual([name for name in ('summary.json', 'result.json') if (root / name).exists()], [])
        self.assertFalse(self.admitted())

    def test_a_signal_does_not_take_the_place_of_the_failure_when_the_disk_is_full_for_a_moment(self):
        finalize, calls = outcomes.Attempt.finalize, []

        def publication(*unused):
            os.kill(os.getpid(), signal.SIGINT)
            self.full()

        def second_fails(attempt):
            calls.append(1)
            return self.full() if len(calls) == 2 else finalize(attempt)
        with mock.patch.object(proofs, 'finalize_current', side_effect=publication), \
                mock.patch.object(outcomes.Attempt, 'finalize', second_fails):
            code, root, document = self.ended()
        self.assertEqual(document['status'], 'FAIL')
        self.refused(code, root)

    def test_a_lease_that_fails_after_the_proof_leaves_the_proven_run_as_it_is(self):
        close = registry.Registry.close

        def closed(owner, error=None):
            close(owner, error)
            raise registry.RegistryError('synthetic')
        with mock.patch.object(registry.Registry, 'close', closed):
            code, root, document = self.ended()
        self.assertEqual((code, document['status'], document['infrastructure']['reason']), (2, 'BLOCKED', 'host-registry-unsafe'))
        self.assertEqual(self.result(root)['status'], 'PASS')
        self.assertTrue(self.admitted())

    def test_a_stage_command_that_was_stopped_with_the_lock_does_not_hold_the_run(self):
        waits = []
        lock = controls._flock

        def busy(fd, operation):
            waits.append(controls._lock_wait.get())
            if registry.CURRENT.get() is not None and registry.CURRENT.get().seal is not None and self.sealing:
                raise controls.LockBusy('control_lock_busy')
            return lock(fd, operation)
        check = proofs.ready_for_proof

        def ready(owner):
            answer = check(owner)
            self.sealing = True
            waits.clear()
            return answer
        self.sealing = False
        with mock.patch.object(controls, '_flock', side_effect=busy), mock.patch.object(proofs, 'ready_for_proof', side_effect=ready):
            code, root, document = self.ended()
        self.assertEqual(waits[0], controls.LOCK_WAIT_SECONDS)
        self.assertNotEqual(document['status'], 'PASS')
        self.assertEqual(self.proofs(), [])

    def test_a_secret_in_the_error_that_ends_a_run_stays_hidden(self):
        secret = 'synthetic-application-secret-123456'
        self.args._application_values = (secret,)

        def failed():
            raise lab.LabError('The application said ' + secret, 'fixture')
        code, root = self.run_once(failed)
        self.assertIn('The application said', self.stderr.getvalue())
        self.assertNotIn(secret, self.stderr.getvalue() + self.stdout.getvalue())
        self.assertNotIn(secret, (root / 'result.json').read_text())

    def test_a_run_that_cannot_be_sealed_publishes_no_proof(self):
        seal = outcomes.Attempt.finalize
        calls = []

        def once(attempt):
            calls.append(1)
            if len(calls) == 1:
                raise OSError(28, 'No space left on device')
            return seal(attempt)
        with mock.patch.object(outcomes.Attempt, 'finalize', once):
            code, root = self.run_once()
        self.assertEqual((code, self.result(root)['status'], self.proofs()), (1, 'FAIL', []))
        self.assertFalse(self.admitted())

    def test_a_helper_whose_cleanup_is_not_confirmed_gets_no_proof(self):
        def interrupted():
            raise KeyboardInterrupt
        for name, stage, expected, status in (('passed', lambda: None, 1, 'FAIL'), ('interrupted', interrupted, 2, 'INTERRUPTED')):
            with self.subTest(name):
                self.setUp()
                with mock.patch.object(outcomes.Attempt, 'withdraw', autospec=True) as withdraw:
                    code, root = self.run_once(stage, released=False)
                withdraw.assert_not_called()  # it was never sealed as a pass, not even for a moment
                self.assertEqual((code, self.result(root)['status'], self.proofs()), (expected, status, []))
                self.assertFalse(self.admitted())


class PathTests(Lease):
    """Every way to start runs that can have a helper: none of them stops the next run by itself."""

    def fixture(self, module, name, method='runTest'):
        """Another test's prepared inputs, below a directory of their own."""
        case = getattr(module, name)(method)
        folder = mock.patch.object(tempfile, 'tempdir', str(Path(tempfile.gettempdir()).resolve()))  # /var is a link on macOS
        folder.start()
        self.addCleanup(folder.stop)
        case.setUp()
        self.addCleanup(case.doCleanups)
        without_docker(self, Path(case.root))
        return case

    def body(self, args, attempt, smoke=False):
        """A run that used one helper and passed."""
        (attempt.root / 'workspace').mkdir()
        owner = registry.CURRENT.get()
        advice.finished_helper(owner, attempt.root, 'pi-application-fixture', dict(owner.binding))
        record = attempt.record
        record['infrastructure'].update(status='ready', phase='agents')
        record['invocation'].update(status='verified', attempted_stages=1)
        record['termination'].update(reason='completed', process_exit_code=0)
        record['protected_inputs']['status'] = 'unchanged'
        record['scoring']['status'] = 'completed'
        record['task_result'].update(status='pass', score=1)

    def runner(self, args, initial_record):
        args.lock_file = str(self.lease)
        with mock.patch.object(lab, '_execute_suite', side_effect=self.body):
            return lab.run_suite(args, initial_record=initial_record)

    def test_serial_experiment(self):
        case = self.fixture(experiment_fixtures, 'ExperimentFixture')
        case.prepare()
        self.lease = case.root / 'lease'
        result = experiments.execute(case.root / 'prepared', lab, runner=self.runner)
        self.assertEqual((result['status'], result['completed_this_call'], len(self.proofs())), ('completed', 4, 4))
        self.assertTrue(self.admitted())

    def test_serial_experiment_with_indexed_environments(self):
        case = self.fixture(indexed_fixtures, 'IndexedSetup')
        experiments.prepare(case.root / 'experiment.json', case.root / 'prepared', lab, session='fixture', catalog=case.catalog)
        self.lease = case.root / 'lease'
        with mock.patch.object(indexed_execution, 'admission', side_effect=lambda *unused: contextlib.nullcontext()) as admission:
            result = experiments.execute(case.root / 'prepared', lab, session='fixture', runner=self.runner)
        self.assertEqual(admission.call_count, 4)
        self.assertEqual((result['status'], result['completed_this_call'], len(self.proofs())), ('completed', 4, 4))
        self.assertTrue(self.admitted())

    def test_compiled_application(self):
        case = self.fixture(dispatch_fixtures, 'DispatchTests')
        self.lease = case.root / 'lease'

        def stage(args, image, run, workspace, label, operation, **options):
            if operation[0] == 'agent':
                owner = registry.CURRENT.get()
                advice.finished_helper(owner, run, 'pi-application-fixture', dict(owner.binding))
            return case.stage(args, image, run, workspace, label, operation, **options)
        case.build()
        for number in (1, 2):
            args, _ = case.attempt()
            with mock.patch.object(lab, 'run_stage', side_effect=stage), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(lab.run_suite(args), 1)  # its report is missing, which is a result as any other
            self.assertEqual((case.score_calls, len(self.proofs())), (number, number))
            self.assertTrue(self.admitted())

    def parallel(self, broken=False):
        """Two workers at a time that seal their own runs, while the parent holds the lease and the helpers."""
        case = self.fixture(engine_fixtures, 'EngineTests', 'setup_parallel')
        root, metadata, matrix = case.setup_parallel()
        self.lease = case.root / 'lease'
        with resources.admission_lock(str(self.lease), 0) as owner:
            def finished(network):
                cell = next(cell for cell in matrix['cells'] if network.endswith(cell['trial_id']))
                intent = experiments.attempt_intents(root, cell)[0]
                advice.finished_helper(owner, root / 'runs' / intent['run_id'], 'pi-application-' + cell['trial_id'],
                                       {key: intent[key] for key in ('run_id', 'attempt_id', 'trial_id')})
                if broken:
                    raise RuntimeError('Synthetic failure of the parent')
            with contextlib.redirect_stderr(io.StringIO()):
                return case.collect(root, metadata, matrix, store=owner, network_cleanup=finished)

    def test_parallel_experiment(self):
        result = self.parallel()
        self.assertEqual((result['status'], result['completed_this_call'], len(self.proofs())), ('completed', 4, 4))
        self.assertTrue(self.admitted())

    def test_parallel_experiment_that_ends_with_an_error(self):
        # The engine asks the registry once more on its way out, which can name the missing proof instead.
        with self.assertRaises((RuntimeError, registry.RegistryError)):
            self.parallel(broken=True)
        self.assertEqual(len(self.proofs()), 1)
        self.assertTrue(self.admitted())

    def test_a_run_of_a_worker_that_is_not_sealed_gets_no_proof_after_an_error(self):
        # Its worker may still be at work, and a proof says that the run is over.
        top = fixtures.isolate(self)
        without_docker(self, top)
        self.lease = top / 'lease'
        (top / 'run/workspace').mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError, 'Synthetic'), resources.admission_lock(str(self.lease), 0) as owner:
            advice.finished_helper(owner, top / 'run')
            raise RuntimeError('Synthetic failure of the parent')
        self.assertEqual(self.proofs(), [])
        self.assertFalse(run_store.proof_published(top / 'run', self.lease))
        self.assertFalse(self.admitted())

    def collected(self, root, *unused):
        """Stands for the workers of a parallel controller: one finished run that used a helper."""
        run = Path(root) / 'runs' / str(uuid.uuid4())
        (run / 'workspace').mkdir(parents=True)
        (run / 'result.json').write_text('{}')
        advice.finished_helper(registry.CURRENT.get(), run)
        if self.broken:
            raise RuntimeError('Synthetic failure of the workers')
        return {'status': 'completed', 'exit_code': 0}

    def test_the_parallel_controllers_of_applications(self):
        for indexed in (False, True):
            for self.broken in (False, True):
                with self.subTest(indexed=indexed, broken=self.broken):
                    case = self.fixture(application_fixtures, 'ParallelApplicationTests')
                    case.prepare(indexed=indexed)
                    self.lease = case.root / 'lease'

                    @contextlib.contextmanager
                    def lease(*unused):
                        with ADMISSION(str(self.lease), 0) as case.registry:
                            case.registry.daemon = 'fixture-daemon'
                            yield case.registry
                    case.lease = lease
                    with case.boundaries(), mock.patch.object(parallel_engine, 'collect', side_effect=self.collected), \
                            (self.assertRaisesRegex(RuntimeError, 'Synthetic') if self.broken else contextlib.nullcontext()):
                        experiments.execute(case.exp, lab, session='fixture')
                    self.assertEqual(len(self.proofs()), 1)
                    self.assertTrue(self.admitted())

    def test_the_parallel_controllers_of_experiments(self):
        release = next(iter(release_contracts.RELEASES))
        probed = {'id': 'sha256:' + 'a' * 64, 'platform': 'linux/arm64', 'capabilities': {'pi': release}}
        worker = {'cpu_millis': 1000, 'memory_mib': 128, 'pids_limit': 64}
        inference = {'base_url': 'http://pi-inference:8080/v1', 'host_base_url': 'http://127.0.0.1:1/v1',
                     'admit': lambda: None, 'activate': lambda values: None}

        def host(args):
            policy = resources.requested_policy(args)
            args.resource_report = {'requested': policy, 'effective': policy}

        def gateway(*unused):
            return contextlib.nullcontext((dict(inference), None, None))
        for indexed, self.broken, linked in ((False, False, False), (False, True, False), (True, False, False), (True, True, False),
                                             (False, False, True), (True, False, True)):
            with self.subTest(indexed=indexed, broken=self.broken, linked=linked):
                if indexed:
                    case = self.fixture(indexed_fixtures, 'IndexedSetup')
                    concurrency = contract_fixtures.selected()
                    concurrency['gateway']['queue_wait_seconds'] = 180
                    concurrency.update(scheduler='parallel-trials-v2', host_generation=2)
                    case.definition.update(mode='parallel', concurrency=concurrency)
                    case.definition['indexed_execution']['max_workers'] = 2
                    case.write('experiment.json', case.definition)
                    root = case.root / 'prepared'
                    experiments.prepare(case.root / 'experiment.json', root, lab, session='fixture', catalog=case.catalog)
                else:
                    case = self.fixture(engine_fixtures, 'EngineTests', 'setup_parallel')
                    root = case.setup_parallel()[0]
                self.lease = case.root / 'lease'
                if linked:  # the user reaches the experiment and the lease through a link, as /tmp and /var are on macOS
                    link = fixtures.isolate(self) / 'link'
                    link.symlink_to(case.root)
                    root, self.lease = link / 'prepared', link / 'lease'
                metadata = experiments.verify(root, lab)[0]
                frozen = experiments.trial_args

                def trial_args(*words):
                    args = frozen(*words)
                    args.lock_file = str(self.lease)
                    return args
                with contextlib.ExitStack() as stack:
                    for target, name, value in (
                            (experiments, 'trial_args', mock.Mock(side_effect=trial_args)),
                            (experiments.platform, 'machine', lambda: 'arm64'), (lab, 'require_host', host),
                            (lab, 'docker_info', lambda: {'NCPU': 32, 'MemTotal': 64 * 1024**3}),
                            (lab, 'endpoint_secret', lambda *unused: 'synthetic-key-for-the-gateway'),
                            (lab, 'probe_image', lambda *unused: probed),
                            (parallel_execution, 'gateway_owner', gateway), (inference_broker, 'owner', gateway),
                            (indexed_execution, 'capacity', lambda *unused, **options: (metadata['indexed_execution'], worker)),
                            (parallel_engine, 'collect', self.collected)):
                        stack.enter_context(mock.patch.object(target, name, value))
                    if self.broken:
                        stack.enter_context(self.assertRaisesRegex(RuntimeError, 'Synthetic failure of the workers'))
                    experiments.execute(root, lab, session='fixture')
                self.assertEqual(len(self.proofs()), 1)
                self.assertTrue(self.admitted())


if __name__ == '__main__':
    unittest.main()
