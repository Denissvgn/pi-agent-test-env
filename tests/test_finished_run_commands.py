"""Commands about a finished run add nothing to a run directory that an owner proof covers.

An owner proof records every file of a run directory, and a later run under the same lease refuses to start once one of
them was added or changed. Real leases, registries, proofs and command lines; the only `docker` on PATH is a fixture.
"""
import contextlib
import fcntl
import io
import itertools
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
import test_run_advice as advice
import test_run_changes as changes
import test_run_cleanup as cleanup_fixtures
from test_controls import prepare
import ownership_registry as registry
import pi_lab as lab
import run_cleanup
import run_store

# Terminal controls, and a space and a joiner that only a strictly written name shows.
ODD_NAME = 'a\x1b[2J\x9b1A\u202e\xa0\u200db'


class FinishedRun(advice.CoveredRun):
    """A sealed run with one container that carries its labels."""
    docker = cleanup_fixtures.FAKE_DOCKER % {'python': sys.executable}

    def setUp(self):
        super().setUp()
        self.results = self.run_dir.parent
        self.run_id = json.loads((self.run_dir / 'identity.json').read_text())['run_id']
        self.beside = self.results / (self.run_dir.name + '.cleanup.json')
        self.inside = self.run_dir / 'cleanup.json'
        self.state = self.top / 'docker-state.json'
        patcher = mock.patch.dict(os.environ, {'FAKE_DOCKER_STATE': str(self.state)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.containers(cleanup_fixtures.resource('pi-lab-left', self.run_id))

    def containers(self, *rows):
        self.state.write_text(json.dumps({'log': [], 'containers': list(rows), 'networks': []}))

    def left(self):
        return [row['name'] for row in json.loads(self.state.read_text())['containers']]

    def command(self, *argv):
        """The real command line: (exit code, stdout, stderr)."""
        out, err = io.TextIOWrapper(io.BytesIO(), encoding='utf-8'), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(lab.OUTPUT), \
                mock.patch.object(sys, 'stdin', io.StringIO('')):
            code = lab.cli([*argv, '--results-dir', str(self.results)])
        out.flush()
        return code, out.buffer.getvalue().decode(), err.getvalue()

    def cleanup(self, *options):
        return self.command('cleanup', '--run', str(self.run_dir), '--lock-file', str(self.lease), *options)

    def unseal(self):
        """The run as a killed supervisor leaves it."""
        (self.run_dir / 'result.json').unlink()
        self.edit('summary.json', lambda value: value.update(status='RUNNING', sealed=False))


class NextRunTests(FinishedRun):
    def commands(self):
        run, project, lease = ['--run', str(self.run_dir)], ['--project', str(self.project)], ['--lock-file', str(self.lease)]
        stage = ['--stage', 'check-1-oracle']
        source = self.top / 'patch-source'
        source.write_text('text')
        # name: (words, exit code when a proof covers the run, exit code when none does)
        return {
            'leftovers': (['leftovers', *run, *lease], 0, 0),
            'cleanup, report only': (['cleanup', *run, *lease], 0, 0),
            'cleanup': (['cleanup', *run, *lease, '--yes'], 0, 0),
            'cleanup in JSON': (['cleanup', *run, *lease, '--yes', '--json'], 0, 0),
            'diff': (['diff', *run, *project], 0, 0),
            'diff --patch': (['diff', *run, *project, '--patch', str(self.top / 'change.patch')], 0, 0),
            'diff --patch in the run': (['diff', *run, *project, '--patch', str(self.run_dir / 'change.patch')], 2, 2),
            'report': (['report', *run], 0, 0),
            'report --output': (['report', *run, '--output', str(self.top / 'report.md')], 0, 0),
            'report --output in the run': (['report', *run, '--output', str(self.run_dir / 'report.md')], 2, 2),
            'apply --check': (['apply', *run, *project, '--check'], 2, 0),
            'apply': (['apply', *run, *project, '--yes'], 2, 0),
            'status': (['status', *run], 0, 0),
            'runs show': (['runs', 'show', self.run_dir.name], 0, 0),
            'runs list': (['runs', 'list'], 0, 0),
            'runs prune': (['runs', 'prune', '--keep', '0', '--yes', *lease], 0, 0),
            'steer': (['steer', *run, *stage, '--message', 'text'], 2, 2),
            'extend-budget': (['extend-budget', *run, *stage, '--turns', '+1'], 2, 2),
            'patch-session': (['patch-session', *run, *stage, '--file', str(source)], 2, 2),
        }

    def test_the_next_run_starts_after_each_command(self):
        for name in self.commands():
            for covered in (True, False):
                with self.subTest(command=name, covered=covered):
                    self.setUp()
                    (self.results / 'latest').unlink()
                    if covered:
                        self.bind()
                    self.assertTrue(self.next_run_admitted())
                    before = changes.tree(self.run_dir)
                    words, *codes = self.commands()[name]
                    code, out, err = self.command(*words)
                    self.assertEqual(code, codes[not covered], out + err)
                    self.assertTrue(self.next_run_admitted(), out + err)
                    if covered:
                        self.assertEqual(changes.tree(self.run_dir), before)
                    if words[0] == 'cleanup' and '--yes' in words:
                        self.assertEqual(self.left(), [])
                        self.assertEqual((self.beside.exists(), self.inside.exists()), (covered, not covered))

    def test_a_receipt_in_a_covered_run_stops_the_next_run(self):
        # The control of the test above: what happens when the question about the proof is not asked.
        self.bind()
        with mock.patch.object(run_store, 'proof_binds', return_value=False):
            self.assertEqual(self.cleanup('--yes')[0], 0)
        self.assertTrue(self.inside.exists())
        self.assertFalse(self.next_run_admitted())

    def test_a_covered_run_that_was_changed_by_hand_is_still_refused(self):
        def edit(path):
            path.write_text(path.read_text() + ' ')
        for name, change in {'a record': lambda: edit(self.run_dir / 'plan.json'),
                             'a file of the copy': lambda: edit(self.workspace / 'keep.txt'),
                             'the receipt moved into the run': lambda: self.beside.rename(self.inside)}.items():
            with self.subTest(change=name):
                self.setUp()
                self.bind()
                self.assertEqual(self.cleanup('--yes')[0], 0)
                self.assertTrue(self.next_run_admitted())
                change()
                self.assertFalse(self.next_run_admitted())
                self.containers(cleanup_fixtures.resource('pi-lab-later', self.run_id))
                code, _, err = self.cleanup('--yes')
                self.assertEqual((code, 'host-registry-unsafe' in err), (2, True), err)
                self.assertEqual(self.left(), ['pi-lab-later'])


@contextlib.contextmanager
def held(lease):
    """Another process of the tool holds the lease: a run that works, this one or a later one."""
    with open(lease, 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class StageCommandTests(FinishedRun):
    """`steer`, `extend-budget` and `patch-session` record their request in the run directory, so they ask first."""

    def stage_commands(self, run, stage):
        source = self.top / 'patch-source'
        source.write_text('text')
        words = ['--run', str(run), '--stage', stage]
        return [['steer', *words, '--message', 'text'], ['extend-budget', *words, '--turns', '+1'],
                ['patch-session', *words, '--file', str(source)]]

    def refused(self, run, stage):
        before = changes.tree(run)
        for words in self.stage_commands(run, stage):
            with self.subTest(command=words[0]):
                code, out, err = self.command(*words)
                self.assertEqual((code, err.split('. ')[0].splitlines()[0]), (
                    2, 'BLOCKED [invalid-stage-control]: The run has ended, so none of its stages takes a command'), out)
                self.assertEqual(changes.tree(run), before)

    def test_a_covered_run_that_ended_without_a_result_takes_no_command(self):
        self.unseal()
        self.bind()
        self.refused(self.run_dir, 'check-1-oracle')
        with held(self.lease):  # a later run works under the same lease
            self.refused(self.run_dir, 'check-1-oracle')
        self.assertTrue(self.next_run_admitted())
        self.assertEqual(self.cleanup('--yes')[0], 0)
        self.refused(self.run_dir, 'check-1-oracle')
        self.assertTrue(self.next_run_admitted())

    def test_a_covered_run_without_a_stage_is_found_under_the_lease_of_the_command(self):
        for sealed in (True, False):
            with self.subTest(sealed=sealed):
                self.setUp()
                shutil.rmtree(self.run_dir / 'stages')
                if not sealed:
                    self.unseal()
                self.bind()
                with mock.patch.dict(os.environ, {'PI_LAB_LOCK_FILE': str(self.lease)}):
                    self.refused(self.run_dir, 'check-1-oracle')
                    self.assertTrue(self.next_run_admitted())
                    if sealed:  # and when it cannot be told
                        (Path(str(self.lease) + '.registry') / 'unknown').write_text('')
                        self.refused(self.run_dir, 'check-1-oracle')

    def test_subprocess_checks_the_finished_run_before_a_missing_stage(self):
        shutil.rmtree(self.run_dir / 'stages')
        self.bind()
        before = changes.tree(self.run_dir)
        for words in self.stage_commands(self.run_dir, 'check-1-oracle')[:2]:
            for output_format in ('text', 'json'):
                with self.subTest(command=words[0], format=output_format):
                    done = subprocess.run(
                        [sys.executable, str(cleanup_fixtures.ROOT / 'scripts' / 'pi_lab.py'),
                         *words, '--format', output_format],
                        env={**os.environ, 'PI_LAB_LOCK_FILE': str(self.lease)}, stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual((done.returncode, done.stdout), (2, ''), done.stderr)
                    if output_format == 'json':
                        failure = json.loads(done.stderr)
                        self.assertEqual(failure['reason'], 'invalid-stage-control')
                    self.assertIn('The run has ended, so none of its stages takes a command', done.stderr)
                    self.assertEqual(changes.tree(self.run_dir), before)

    def test_a_damaged_stage_record_does_not_hide_the_proof_that_another_stage_leads_to(self):
        self.unseal()
        self.bind()
        (self.run_dir / 'stages' / str(uuid.uuid4())).mkdir()
        self.assertTrue(run_store.proof_published(self.run_dir))
        with held(self.lease):  # so the run could be one that still works
            self.refused(self.run_dir, 'check-1-oracle')

    def working_run(self, readable):
        """A run with a running agent stage and the record of its helper, for which there is no proof yet."""
        run, stage = prepare(self.top, 'dev')
        lease = Path(stage['admission_lock_file'])
        lease.touch()
        owner = registry.Registry(Path(str(lease) + '.registry'))
        owner.write({'schema': 1, 'launch_id': str(uuid.uuid4()), 'generation': owner.generation, 'registry': owner.registry_id,
                     'status': 'running', 'container': 'pi-application-fixture', 'image': cleanup_fixtures.IMAGE, 'mounts': [],
                     'binding': {}, 'runroot': str(run), 'daemon': 'fixture-daemon', 'application_helper': True})
        self.assertIs(run_store.proof_binds(run), True)
        if not readable:
            (owner.root / 'unknown').write_text('')
            self.assertIsNone(run_store.proof_binds(run))
        return run, lease

    def test_a_working_run_with_a_helper_takes_commands_until_it_ends(self):
        for readable in (True, False):
            with self.subTest(registry_can_be_read=readable):
                self.setUp()
                run, lease = self.working_run(readable)
                steer, extend, _ = self.stage_commands(run, 'dev')
                with held(lease):
                    for words in (steer, extend):
                        code, out, err = self.command(*words)
                        self.assertEqual((code, json.loads(out)['status']), (0, 'queued'), err)
                self.refused(run, 'dev')

    def test_a_run_without_a_helper_still_records_a_refused_command(self):
        for sealed in (True, False):
            with self.subTest(sealed=sealed):
                self.setUp()
                if not sealed:
                    self.unseal()
                code, _, err = self.command(*self.stage_commands(self.run_dir, 'check-1-oracle')[0])
                self.assertEqual((code, 'The run has ended' in err), (2, False), err)
                self.assertIn('"rejected"', (self.run_dir / 'interventions.jsonl').read_text())


class ReceiptTests(FinishedRun):
    def receipt(self, path):
        """Cleanup in both forms: each says where the receipt is, and it is there with the same content."""
        code, out, err = self.cleanup('--yes')
        self.assertEqual(code, 0, err)
        self.assertIn(f'\nReceipt: {path}\n', out)
        self.assertEqual(json.loads(path.read_text())['receipt'], str(path))
        code, out, err = self.cleanup('--yes', '--json')
        document = json.loads(out)
        self.assertEqual((code, document['status'], document['receipt']), (0, 'CLEANED', str(path)), err)
        self.assertEqual(json.loads(path.read_text()), document)
        self.assertEqual(self.beside.exists() + self.inside.exists(), 1)
        self.assertEqual(self.left(), [])
        return document

    def test_a_report_only_cleanup_has_no_receipt(self):
        self.assertIsNone(json.loads(self.cleanup('--json')[1])['receipt'])
        self.assertFalse(self.beside.exists() or self.inside.exists())

    def test_the_command_says_where_the_receipt_is(self):
        self.receipt(self.inside)
        self.setUp()
        self.bind()
        self.receipt(self.beside)

    def test_a_link_at_the_path_of_the_receipt_is_not_followed(self):
        for covered in (False, True):
            with self.subTest(covered=covered):
                self.setUp()
                if covered:
                    self.bind()
                elsewhere = self.top / 'elsewhere'
                elsewhere.write_text('keep')
                path = self.beside if covered else self.inside
                path.symlink_to(elsewhere)
                code, out, err = self.cleanup('--yes')
                self.assertEqual((code, self.left()), (2, []), out + err)
                self.assertIn('output-invalid', err)
                self.assertTrue(path.is_symlink())
                self.assertEqual(elsewhere.read_text(), 'keep')

    def test_an_interrupted_cleanup_without_a_receipt_stays_interrupted(self):
        self.inside.mkdir()
        with mock.patch.object(run_cleanup, '_remove', side_effect=KeyboardInterrupt):
            code, out, err = self.cleanup('--yes', '--json')
        document = json.loads(out)
        self.assertEqual((code, document['status'], document['exit_code'], document['receipt']), (130, 'INTERRUPTED', 130, None))
        self.assertEqual(json.loads(err)['exit_code'], 130)

    def test_a_receipt_that_cannot_be_written_is_said_after_the_removal(self):
        for covered, form in itertools.product((False, True), ('text', 'json')):
            with self.subTest(covered=covered, form=form):
                self.setUp()
                if covered:
                    self.bind()
                path = self.beside if covered else self.inside
                path.mkdir()
                code, out, err = self.cleanup('--yes', *(['--json'] if form == 'json' else []))
                self.assertEqual((code, self.left()), (2, []), err)
                self.assertIn('output-invalid', err)
                self.assertIn(str(path), err)
                self.assertNotIn('internal', err.lower())
                if form == 'json':
                    document = json.loads(out)
                    self.assertEqual((document['status'], document['receipt'], document['cleanup_confirmed']),
                                     ('INCOMPLETE', None, True))
                    self.assertEqual([row['name'] for row in document['removed']], ['pi-lab-left'])
                    self.assertEqual(json.loads(err)['exit_code'], 2)
                else:
                    self.assertIn('Removed 1 by label, failed 0; absence confirmed.', out)
                    self.assertIn('\nReceipt: not written\n', out)
                path.rmdir()
                self.assertEqual(self.cleanup('--yes')[0], 0)
                self.assertTrue(path.is_file())

    def test_a_covered_run_without_a_stage(self):
        # No stage names the lease, so only the one that cleanup holds leads to the proof.
        shutil.rmtree(self.run_dir / 'stages')
        self.bind()
        before = changes.tree(self.run_dir)
        self.receipt(self.beside)
        self.assertEqual(changes.tree(self.run_dir), before)
        self.assertTrue(self.next_run_admitted())

    def test_a_covered_run_is_not_sealed(self):
        self.unseal()
        self.bind()
        before = changes.tree(self.run_dir)
        document = self.receipt(self.beside)
        self.assertEqual(document['finalization'], {'action': 'deferred', 'reason': 'run-owner-proof'})
        self.assertEqual(changes.tree(self.run_dir), before)
        self.assertTrue(self.next_run_admitted())

    def test_a_run_without_a_proof_is_sealed(self):
        self.unseal()
        self.cleanup('--yes')
        self.assertEqual(json.loads(self.inside.read_text())['finalization']['action'], 'sealed')
        self.assertTrue((self.run_dir / 'result.json').exists())

    def test_the_lines_of_leftovers_and_cleanup_write_odd_names_out(self):
        row = cleanup_fixtures.resource(ODD_NAME, self.run_id)
        other = cleanup_fixtures.resource(ODD_NAME, 'run' + ODD_NAME)
        foreign = cleanup_fixtures.resource(ODD_NAME, self.run_id, managed=False)
        shown = r'a\x1b[2J\x9b1A\u202e\xa0\u200db'
        texts = {}
        self.containers(row, other, foreign)
        texts['leftovers'] = self.command('leftovers', '--lock-file', str(self.lease))[1]
        texts['cleanup, report only'] = self.cleanup()[1]
        texts['cleanup'] = self.cleanup('--yes')[1]
        # A container that is gone after admission was removed by the registry.
        self.containers(row)
        with mock.patch.object(cleanup_fixtures.run_cleanup, '_resources', side_effect=[[{
                'kind': 'container', 'id': 'c', 'name': ODD_NAME, 'managed': True}], []]):
            texts['cleanup after reconciliation'] = self.cleanup('--yes')[1]
        counts = {'leftovers': 4, 'cleanup, report only': 2, 'cleanup': 2, 'cleanup after reconciliation': 1}
        for name, text in texts.items():
            with self.subTest(text=name):
                self.assertEqual(text.count(shown), counts[name], text)
                self.assertEqual([char for char in text if not char.isprintable() and char != '\n'], [], text)


class UnknownProofTests(FinishedRun):
    """Whether a proof covers the run cannot be told: every command treats the run as covered."""

    def damage(self):
        """A stage directory without its descriptor: the lease that the stage would name is not known."""
        (self.run_dir / 'stages/damaged').mkdir()

    def test_the_answer_is_neither_yes_nor_no(self):
        self.assertIs(run_store.proof_binds(self.run_dir), False)
        self.damage()
        self.assertIsNone(run_store.proof_binds(self.run_dir))
        self.setUp()
        self.assertTrue(self.next_run_admitted())
        (Path(str(self.lease) + '.registry') / 'unknown').write_text('')
        self.assertIsNone(run_store.proof_binds(self.run_dir))
        self.assertIsNone(run_store.proof_binds(self.top / 'nowhere'))

    def test_no_command_writes_into_the_run(self):
        self.damage()
        before = changes.tree(self.run_dir)
        code, out, err = self.cleanup('--yes')
        self.assertEqual((code, self.left()), (0, []), err)
        self.assertIn(f'\nReceipt: {self.beside}\n', out)
        self.assertIn('[run-owner-proof]', self.command('apply', '--run', str(self.run_dir), '--project', str(self.project), '--yes')[2])
        self.assertIn('[invalid-stage-control]', self.command('steer', '--run', str(self.run_dir), '--message', 'text')[2])
        note = advice.OwnerProofAdviceTests.drop_copy_that_stays(self)
        self.assertIn('leave score-subject-0', note)
        shutil.rmtree(self.run_dir / 'score-subject-0')
        self.assertEqual({path: row[:2] for path, row in changes.tree(self.run_dir).items()},
                         {path: row[:2] for path, row in before.items()})


class OutputPlaceTests(FinishedRun):
    """An output file of `diff` and `report` is never in a run directory."""

    def places(self):
        """name: (directory that is given, whether the file may go there)."""
        other = self.results / ('0' * 8 + self.run_dir.name[8:])
        shutil.copytree(self.run_dir, other, symlinks=True)
        hidden = self.results / ('.pruning-' + 'a' * 32)
        (hidden / 'deep').mkdir(parents=True)
        os.symlink(self.run_dir / 'stages', self.top / 'link')
        os.symlink(self.results, self.top / 'linked-results')
        (self.top / 'free').mkdir()
        (self.top / 'free/identity.json').write_text('{"name": "not a run"}')
        os.symlink(self.top / 'free', self.run_dir / 'link-out')
        return {'the run': (self.run_dir, False), 'below the run': (self.run_dir / 'stages', False),
                'dots': (self.top / 'free' / '..' / 'results' / self.run_dir.name, False),
                'a link into the run': (self.top / 'link', False),
                'the latest link': (self.results / 'latest', False),
                'linked results': (self.top / 'linked-results' / self.run_dir.name, False),
                'another run': (other, False), 'a hidden run': (hidden / 'deep', False),
                'elsewhere': (self.top / 'free', True), 'beside the runs': (self.top / 'linked-results', True),
                'a link out of the run': (self.run_dir / 'link-out', True)}

    def test_where_the_file_may_be(self):
        places = self.places()
        commands = {'patch': ['diff', '--project', str(self.project), '--patch'], 'report': ['report', '--output']}
        runs = {'directory': self.run_dir, 'link': self.top / 'linked-results' / self.run_dir.name}
        for number, (what, run, place) in enumerate(itertools.product(commands, runs, places)):
            folder, allowed = places[place]
            target = folder / f'new-{number}'
            with self.subTest(what=what, run=run, place=place):
                words = commands[what]
                code, out, err = self.command(words[0], '--run', str(runs[run]), *words[1:], str(target))
                self.assertEqual((code, target.exists()), (0, True) if allowed else (2, False), out + err)
                if not allowed:
                    self.assertTrue(err.startswith(f'BLOCKED [output-invalid]: The {what} file would be inside a run'), err)

    def test_a_run_without_its_identity_is_still_a_run_directory(self):
        (self.run_dir / 'identity.json').unlink()
        for words in (['diff', '--project', str(self.project), '--patch'], ['report', '--output']):
            with self.subTest(command=words[0]):
                code, _, err = self.command(words[0], '--run', str(self.run_dir), *words[1:], str(self.run_dir / 'new'))
                self.assertEqual((code, 'BLOCKED [output-invalid]' in err), (2, True), err)


class EarlierDirectoryTests(cleanup_fixtures.FakeDockerCase):
    """HARNESSES.md on a host with both state directories: its commands and the one they print, pasted into each shell."""

    def setUp(self):
        super().setUp()
        self.home = self.top / 'ho me'
        earlier, current = (self.home / '.local/state' / name for name in ('pi-agentic-development', 'pi-agent-test-env'))
        (current / 'runs').mkdir(parents=True)
        self.results, self.lease = earlier / 'runs', earlier / 'operation.lock'
        self.results.mkdir(parents=True)

    def killed(self, name, sealed):
        """A run that left its container and the record of it in the earlier registry; returns its directory."""
        attempt = self.attempt()
        self.stage(attempt, self.lease)
        run_id, launch = attempt.record['run_id'], str(uuid.uuid4())
        owner = registry.Registry(Path(str(self.lease) + '.registry'))
        owner.write({'schema': 1, 'launch_id': launch, 'generation': owner.generation, 'registry': owner.registry_id,
                     'status': 'running', 'container': name, 'image': cleanup_fixtures.IMAGE, 'mounts': [], 'binding': {},
                     'runroot': str(attempt.root), 'daemon': 'fixture-daemon'})
        self.docker(containers=[*self.observed()['containers'], cleanup_fixtures.resource(
            name, run_id, image=cleanup_fixtures.IMAGE,
            labels={registry.LABEL: launch, registry.REGISTRY_LABEL: owner.registry_id})])
        if sealed:
            attempt.finalize()
        return attempt.root

    def paste(self, shell, text):
        options = ['--noprofile', '--norc'] if shell.endswith('bash') else ['-f']
        environment = {name: value for name, value in self.environment.items() if not name.startswith(('PI_LAB_', 'XDG_'))}
        environment |= {'HOME': str(self.home), 'SKILL_DIR': str(cleanup_fixtures.ROOT),
                        'PATH': str(self.top / 'bin') + os.pathsep + environment['PATH']}
        return subprocess.run([shell, *options, '-c', text], env=environment, cwd=self.top, capture_output=True, text=True,
                              timeout=120)

    def test_the_page_leads_to_the_containers_of_earlier_runs(self):
        page = (cleanup_fixtures.ROOT / 'references/HARNESSES.md').read_text()
        block = re.search(r'```bash\n([^`]*leftovers[^`]*)```', page)[1]
        shells = [path for path in map(shutil.which, ('bash', 'zsh')) if path]
        for shell in shells:
            with self.subTest(shell=Path(shell).name):
                self.setUp()
                interpreter = self.top / 'bin/python3'
                interpreter.symlink_to(sys.executable)
                self.lease.touch()
                runs = {name: self.killed(name, name == 'sealed-run') for name in ('killed-run', 'sealed-run')}
                default = self.paste(shell, 'python3 "$SKILL_DIR/scripts/pi_lab.py" leftovers')
                self.assertIn('No leftovers', default.stdout)
                self.assertEqual(default.stdout.count('(run_directory_not_found)'), 2)
                listed = self.paste(shell, block)
                self.assertEqual((listed.returncode, listed.stderr), (0, ''))
                commands = dict(re.findall(r'(?m)^Clean up run (\S+): (.*)$', listed.stdout))
                self.assertEqual(sorted(commands), sorted(path.name for path in runs.values()), listed.stdout)
                self.assertEqual(self.names(), sorted(runs))
                for name in runs:
                    done = self.paste(shell, commands[runs[name].name])
                    self.assertEqual((done.returncode, done.stderr), (0, ''), done.stdout)
                    self.assertNotIn(name, self.names())
                    self.assertTrue((runs[name] / 'cleanup.json').exists())
                records = [json.loads(path.read_text()) for path in Path(str(self.lease) + '.registry').glob('*.json')]
                self.assertEqual([record['status'] for record in records], ['released'] * 2)
                self.assertFalse((self.home / '.local/state/pi-agent-test-env/operation.lock').exists())


class HiddenRunTests(unittest.TestCase):
    """`runs prune` finishes a hidden directory only when it is the very one that its marker names."""

    def test_another_directory_under_the_hidden_name_is_left_alone(self):
        for part in ('the marked directory', 'another device', 'another inode'):
            with self.subTest(part):
                store = advice.Store(advice.fixtures.isolate(self))
                store.latest(store.make())
                husk = store.results / ('.pruning-' + 'c' * 32)
                husk.mkdir()
                (husk / 'notes.txt').write_text('mine')
                info = husk.stat()
                marker = {'schema': 1, 'document_type': 'run_prune_marker', 'hidden_as': husk.name,
                          'device': info.st_dev + (part == 'another device'), 'inode': info.st_ino + (part == 'another inode')}
                Path(str(husk) + '.json').write_text(json.dumps(marker))
                code, document, _, err = store.prune('--keep', '0', '--yes')
                ours = part == 'the marked directory'
                self.assertEqual((code, document['partial_finished']), (0, [husk.name] if ours else []), err)
                self.assertEqual((husk / 'notes.txt').exists(), not ours)


if __name__ == '__main__':
    unittest.main()
