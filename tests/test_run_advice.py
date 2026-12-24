"""Advice the tool prints after a run, and its cleanup and retention commands, never stop a later run.

An owner proof records every file of a run directory, and the next admission under its lease refuses to start
once one of them changed; a cleanup refused for another lease names its reason and remedy; `runs prune` touches
only what it hid itself and finishes that after a kill at any step. Real temporary leases, registries and run
directories; the only `docker` on PATH is a fixture that refuses and records. No daemon, image or model.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runs_fixture as fixtures
from runs_fixture import Store
import application_client
import application_owner_cleanup
import pi_lab as lab
import ownership_registry as registry
import registry_maintenance as maintenance
import resources
import run_store
import stage_control as controls
import test_run_changes as changes
import test_run_cleanup as cleanup_fixtures

REFUSING_DOCKER = '#!/bin/sh\necho "$@" >> "$(dirname "$0")/calls.log"\nexit 1\n'


def finished_helper(owner, run_dir, name='pi-application-fixture', binding=None, released=True):
    """The record of an application helper of the run that was launched under `owner` and cleaned up.

    Its owner proof is still to be published. With `released` false its removal was not confirmed."""
    api = application_owner_cleanup
    private = run_dir / 'application-helpers' / uuid.uuid4().hex
    record = {'schema': 3, 'registry': owner.registry_id, 'generation': owner.generation,
              'launch_id': str(uuid.uuid4()), 'status': 'intent', 'container': name, 'image': 'sha256:' + 'a' * 64,
              'mounts': [{'source': str(private / 'state'), 'target': '/pi-client/state', 'rw': True}],
              'application_helper': True, 'owner_cleanup_contract': 1, 'client_mode': 'budget-only',
              'private_store': str(private), 'runroot': str(run_dir), 'owner_pid': os.getpid(),
              'daemon': 'fixture-daemon',
              'binding': binding or {'run_id': str(uuid.uuid4()), 'attempt_id': str(uuid.uuid4())},
              'code_identity': {'runtime/application_client_service.py': 'c' * 64}}
    argv = ['docker', 'run', '--name', name, '--label', registry.LABEL + '=' + record['launch_id'],
            '--label', registry.REGISTRY_LABEL + '=' + owner.registry_id,
            '--mount', 'type=bind,src=' + str(private / 'state') + ',dst=/pi-client/state', record['image'],
            '/opt/pi-application/runtime/application_client_service.py', '--port', '8081']
    owner.write(record)
    helper = object.__new__(application_client.OwnedHelper)
    helper.registry, helper.record = owner, record
    helper._owner_custody = api.begin_custody(helper, argv)
    api.custody_event(helper, 'launch_attempted')
    helper.process = argparse.Namespace(pid=2147482999, returncode=0)
    api.custody_launched(helper)
    helper.container_id = 'b' * 64
    api.custody_identity(helper, helper.container_id)
    record['container_id'] = helper.container_id
    owner.write(record)
    api.custody_event(helper, 'container_bound')
    api.custody_event(helper, 'bootstrap_sent')
    helper.cleanup_receipt = {'status': 'removed' if released else 'unknown', 'workspace': 'clean',
                              'safe_to_continue': released}
    record['status'] = 'released' if released else 'quarantined'
    owner.write(record)
    api.custody_event(helper, 'helper_cleanup')
    return record


class CoveredRun(changes.Base):
    """A sealed run, a real lease with its registry, and the owner proof that `bind` publishes there for the run."""
    docker = REFUSING_DOCKER

    def setUp(self):
        super().setUp()
        top = fixtures.isolate(self)
        tools = top / 'bin'
        tools.mkdir()
        (tools / 'docker').write_text(self.docker)
        (tools / 'docker').chmod(0o755)
        self.docker_calls = tools / 'calls.log'
        patcher = mock.patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ.get('PATH', '/usr/bin:/bin')})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.lease = self.top / 'lease'
        self.make()
        # A stage admitted under the lease, as the run records it.
        stage_id = str(uuid.uuid4())
        control = self.top / 'controls' / stage_id
        control.mkdir(parents=True, mode=0o700)
        controls.create(self.run_dir, self.workspace, 'check-1-oracle', 'check', None, control,
                        self.top / 'children' / stage_id, stage_id, 'pi-lab-fixture', str(self.lease))

    @contextlib.contextmanager
    def held(self, owner):
        with maintenance.existing_lease(self.lease) as (fd, identity, path):
            owner.lease_fd = fd
            yield

    def bind(self, before_close=lambda: None):
        """An application helper of this run, cleaned up, whose owner proof the registry publishes at close."""
        def command(argv):
            if argv[:2] == ['docker', 'info']:
                return argparse.Namespace(returncode=0, stdout='fixture-daemon\n', stderr='')
            raise AssertionError('Unexpected Docker operation: ' + repr(argv))
        owner = registry.Registry(Path(str(self.lease) + '.registry'), command=command)
        owner.bind_daemon('fixture-daemon')
        with mock.patch.object(os, 'kill', side_effect=ProcessLookupError), self.held(owner):
            record = finished_helper(owner, self.run_dir)
            before_close()
            owner.close()
            self.assertTrue(application_owner_cleanup.validate_accepted(owner, record))

    def next_run_admitted(self):
        """Whether the next run under the lease passes admission, which reconciles the registry first."""
        try:
            with resources.admission_lock(self.lease, 0):
                return True
        except resources.AdmissionError as exc:
            self.assertEqual(exc.reason, 'host-registry-unsafe')
            return False


class OwnerProofAdviceTests(CoveredRun):
    """A run whose directory an owner proof covers: what the tool advises after it leaves the next run able to start."""

    def tearDown(self):
        self.assertFalse(self.docker_calls.exists(), 'no command may reach docker')

    def test_the_proof_covers_every_file_of_the_run_so_no_file_may_come_or_go(self):
        # Why the tool gives no advice that touches such a run: a file added to it, or removed from it, stops every
        # later run under the lease, and a proof that was recorded is never accepted changed.
        for change in ('add apply.json', 'remove a retained record'):
            with self.subTest(change):
                self.setUp()
                self.bind()
                self.assertTrue(self.next_run_admitted())
                if change == 'add apply.json':
                    (self.run_dir / 'apply.json').write_text('{}')
                else:
                    (self.run_dir / 'files-after.json').unlink()
                self.assertFalse(self.next_run_admitted())

    def test_apply_refuses_a_covered_run_before_it_writes_anything_and_the_next_run_starts(self):
        self.bind()
        self.assertTrue(self.next_run_admitted())
        before, project = changes.tree(self.run_dir), changes.tree(self.project)
        code, out, err = self.cli('apply', '--yes')
        self.assertTrue(self.next_run_admitted(), 'after `apply --yes`: ' + out + err)
        self.assertEqual(code, 2, out + err)
        self.assertEqual(err.splitlines()[0].split(':')[0], 'BLOCKED [run-owner-proof]')
        self.assertIn('`diff --patch FILE`', err)
        code, out, err = self.cli('apply', '--check', '--format', 'json')
        document = json.loads(out)
        self.assertEqual((code, document['reason'], document['exit_code']), (2, 'run-owner-proof', 2))
        self.assertEqual((changes.tree(self.run_dir), changes.tree(self.project)), (before, project))
        self.assertTrue(self.next_run_admitted())
        # The remedy works: the change is written to a file outside the run, and the run is left as it is.
        patch = self.top / 'change.patch'
        code, out, err = self.cli('diff', '--patch', str(patch))
        self.assertEqual(code, 0, err)
        self.assertIn('+++ b/', patch.read_text())
        self.assertEqual(changes.tree(self.run_dir), before)
        self.assertTrue(self.next_run_admitted())

    def test_apply_of_a_run_without_an_owner_proof_still_writes_its_record(self):
        self.assertTrue(self.next_run_admitted())
        code, out, err = self.cli('apply', '--yes')
        self.assertEqual(code, 0, err)
        self.assertTrue((self.run_dir / 'apply.json').exists())
        self.assertTrue(self.next_run_admitted())

    def drop_copy_that_stays(self):
        """A score copy whose removal fails during the run: the note that the run prints about it."""
        copy = self.run_dir / 'score-subject-0'
        copy.mkdir()
        (copy / 'code.py').write_text('pass')
        notes = []
        attempt = argparse.Namespace(root=self.run_dir, record={})
        with mock.patch.object(run_store, 'remove_below', side_effect=PermissionError(13, 'denied')):
            run_store.drop_score_copy(argparse.Namespace(), attempt, copy.name, notes.append)
        (note,) = notes
        self.assertIn('(EACCES)', note)
        return note

    def follow(self, note):
        """Do what the note says to the run directory."""
        for name in re.findall(r'remove (\S+) from the run directory yourself', note):
            shutil.rmtree(self.run_dir / name)

    def test_following_the_note_about_a_score_copy_leaves_the_next_run_able_to_start(self):
        notes = []
        self.bind(before_close=lambda: notes.append(self.drop_copy_that_stays()))
        (note,) = notes
        before = changes.tree(self.run_dir)
        self.follow(note)
        self.assertTrue(self.next_run_admitted(), 'after following: ' + note)
        self.assertEqual(changes.tree(self.run_dir), before)
        self.assertNotIn('yourself', note)
        self.assertIn('leave score-subject-0', note)

    def test_without_an_owner_proof_the_note_still_says_to_remove_the_copy(self):
        note = self.drop_copy_that_stays()
        self.assertIn('remove score-subject-0 from the run directory yourself', note)
        self.follow(note)
        self.assertFalse((self.run_dir / 'score-subject-0').exists())
        self.assertTrue(self.next_run_admitted())


class CleanupRefusalTests(cleanup_fixtures.FakeDockerCase):
    """A cleanup refused because the run was admitted under another lease says so in text and in JSON."""

    def setUp(self):
        super().setUp()
        self.attempt_record = self.attempt()
        self.run_id = self.attempt_record.record['run_id']
        self.other = self.top / 'other-lease'
        self.stage(self.attempt_record, self.other)
        self.docker(containers=[cleanup_fixtures.resource('pi-lab-elsewhere', self.run_id)])

    def command_line(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(lab.OUTPUT):
            code = lab.cli(['cleanup', '--run', self.run_id, '--yes', '--results-dir', str(self.results),
                            '--lock-file', str(self.lease), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_text_names_the_reason_and_the_lease_to_use(self):
        code, out, err = self.command_line()
        lines = err.splitlines()
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(lines[0].startswith('BLOCKED [cleanup-lease-mismatch]: This run was admitted under another'), err)
        self.assertEqual(lines[1], 'Remedy: Repeat with --lock-file ' + str(self.other))
        self.assertEqual(self.effects(), [])
        self.assertEqual(self.names(), ['pi-lab-elsewhere'])

    def test_json_is_one_document_on_stdout_and_one_record_on_stderr(self):
        code, out, err = self.command_line('--json')
        document, record = json.loads(out), json.loads(err)
        self.assertEqual(code, 2)
        self.assertEqual(document, {'schema': 1, 'document_type': 'run_cleanup', 'status': 'BLOCKED',
                                    'reason': 'cleanup-lease-mismatch',
                                    'remedy': 'Repeat with --lock-file ' + str(self.other), 'exit_code': 2})
        self.assertEqual({key: record[key] for key in ('status', 'reason', 'remedy', 'exit_code')},
                         {key: document[key] for key in ('status', 'reason', 'remedy', 'exit_code')})
        self.assertEqual(self.effects(), [])

    def test_the_real_command_line_does_the_same(self):
        for extra in ([], ['--json']):
            with self.subTest(extra):
                done = subprocess.run([sys.executable, str(cleanup_fixtures.ROOT / 'scripts' / 'pi_lab.py'), 'cleanup',
                                       '--run', self.run_id, '--yes', '--results-dir', str(self.results),
                                       '--lock-file', str(self.lease), *extra],
                                      env=self.environment, capture_output=True, text=True, timeout=120)
                self.assertEqual(done.returncode, 2, done.stderr)
                if extra:
                    self.assertEqual(json.loads(done.stdout)['reason'], 'cleanup-lease-mismatch')
                    self.assertEqual(json.loads(done.stderr)['reason'], 'cleanup-lease-mismatch')
                else:
                    self.assertTrue(done.stderr.startswith('BLOCKED [cleanup-lease-mismatch]'), done.stderr)
        self.assertEqual(self.effects(), [])


class Killed(BaseException):
    """The process ends here: nothing after this point runs, no handler sees it."""


class PruneMarkerTests(unittest.TestCase):
    """`runs prune --yes` finishes only what it hid itself, also after a kill at any step."""

    def setUp(self):
        self.top = fixtures.isolate(self)
        self.store = Store(self.top)
        self.runs = [self.store.make(age_days=20 - index) for index in range(2)]
        self.store.latest(self.runs[-1])
        # Directories that someone else gave the hidden name of a run: one whole, one without result.json.
        self.foreign = []
        for letter, files in (('a', {'notes.txt': 'mine'}), ('b', {'result.json': '{}', 'identity.json': '{}'})):
            folder = self.store.results / ('.pruning-' + letter * 32)
            folder.mkdir()
            for name, text in files.items():
                (folder / name).write_text(text)
            self.foreign.append(folder)

    def unchanged(self):
        return {folder.name: changes.tree(folder) for folder in [*self.foreign, self.runs[-1]]}

    def test_a_directory_that_prune_did_not_hide_is_left_alone(self):
        before = self.unchanged()
        code, out, err = self.store.cli('runs', 'list', '--format', 'json')
        self.assertEqual((code, json.loads(out)['partial_removals']), (0, []))
        code, document, out, err = self.store.prune('--keep', '0', '--yes')
        self.assertEqual((code, document['status'], document['failed']), (0, 'PRUNED', []), err)
        self.assertEqual((document['partial_finished'], document['partial_restored']), ([], []))
        self.assertEqual(sorted(row['id'] for row in document['removed']), [self.runs[0].name])
        self.assertEqual(self.unchanged(), before)
        self.assertEqual(sorted(self.store.names()),
                         sorted(['latest', self.runs[-1].name, *(folder.name for folder in self.foreign)]))

    def test_a_prune_killed_at_any_step_is_finished_by_the_next(self):
        steps = ('rename', 'unlink', 'rmdir', 'write', 'fsync', 'open')
        killed_at = 0
        while True:
            killed_at += 1
            self.assertLess(killed_at, 200, 'a prune of one run takes far fewer steps')
            with self.subTest(step=killed_at):
                self.setUp()
                before = self.unchanged()
                count = [0]

                def step(name, real):
                    def call(*args, **kw):
                        if name == 'open' and not (args[1] if len(args) > 1 else kw.get('flags', 0)) & os.O_CREAT:
                            return real(*args, **kw)
                        count[0] += 1
                        if count[0] == killed_at:
                            raise Killed
                        return real(*args, **kw)
                    return call
                with contextlib.ExitStack() as stack:
                    for name in steps:
                        stack.enter_context(mock.patch.object(run_store.os, name, side_effect=step(name, getattr(os, name))))
                    try:
                        self.store.prune('--keep', '0', '--yes')
                        finished = True
                    except Killed:
                        finished = False
                code, document, out, err = self.store.prune('--keep', '0', '--yes')
                self.assertEqual((code, document['failed']), (0, []), err)
                self.assertEqual(sorted(self.store.names()),
                                 sorted(['latest', self.runs[-1].name, *(folder.name for folder in self.foreign)]))
                self.assertEqual(self.unchanged(), before)
            if finished:
                break
        self.assertGreater(killed_at, 10)


if __name__ == '__main__':
    unittest.main()
