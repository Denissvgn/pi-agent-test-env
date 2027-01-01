"""Initial workspace admission through the real lease, registry and proof with offline stage fixtures."""
import contextlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest import mock

import test_budget_run_order as order
from test_budget_run_order import advice, lab, proofs, registry


MIB = 1024 * 1024
MODES = ('native-budget', 'compiled-application')
REASON = 'owner-proof-workspace-unsupported'


def sparse(path, size):
    with path.open('wb') as stream:
        stream.truncate(size)


def file_count(workspace, count):
    folder = workspace / 'files'
    folder.mkdir()
    # The fixture has one original file. The folder itself also counts.
    for index in range(count - 2):
        (folder / f'{index:04d}').touch()


def total_size(workspace, size):
    for path in workspace.iterdir():
        sparse(path, 0)
    for index in range(16):
        chunk = min(size, 16 * MIB)
        sparse(workspace / f'part-{index:02d}', chunk)
        size -= chunk
    if size:
        sparse(workspace / 'remainder', size)


class WorkspacePreflightTests(order.Lease):
    @contextlib.contextmanager
    def fixture(self, mode):
        case = order.Runs() if mode == 'native-budget' else order.PathTests()
        try:
            if mode == 'native-budget':
                case.setUp()
                case.args.native_platform = 'linux/arm64'
                plan = lab.controls.read(case.args.plan)
                plan['agents'][0].update(max_tool_calls=8, reporting_reserve_calls=2, reporting_reserve_seconds=10)
                lab.save(Path(case.args.plan), plan)
                self.lease = case.lease
                yield self.native_run(case), Path(case.args.project), case.args.exclude
            else:
                compiled = case.fixture(order.dispatch_fixtures, 'DispatchTests')
                compiled.build()
                self.lease = compiled.root / 'lease'
                excludes = []
                yield self.compiled_run(compiled, excludes), compiled.project, excludes
        finally:
            case.doCleanups()

    def native_run(self, case):
        snapshot = lab.snapshot

        def run(edit=None, during=None):
            def copied(src, dst, *args, **kwargs):
                result = snapshot(src, dst, *args, **kwargs)
                if dst.name == 'workspace' and edit is not None:
                    edit(dst)
                return result

            def stage():
                if during is not None:
                    during(registry.CURRENT.get().runroot / 'workspace')

            with mock.patch.object(lab, 'snapshot', side_effect=copied):
                code, root = case.run_once(stage)
            return code, case.result(root), case.stderr.getvalue(), case.stages, case.image_probes

        return run

    def compiled_run(self, case, excludes):
        authority = order.dispatch_fixtures.dispatch.Authority
        scan = authority.ensure_snapshot_clean

        def run(edit=None, during=None):
            def inspected(owner):
                # Exercise the proof check on the actual copy after the separate credential scan.
                result = scan(owner)
                if edit is not None:
                    edit(owner.runroot / 'workspace')
                return result

            def stage(args, image, root, workspace, label, operation, **options):
                if operation[0] == 'agent':
                    owner = registry.CURRENT.get()
                    advice.finished_helper(owner, root, 'pi-application-fixture', dict(owner.binding))
                    if during is not None:
                        during(workspace)
                return case.stage(args, image, root, workspace, label, operation, **options)

            args, _ = case.attempt()
            args.exclude = excludes
            case.calls.clear()
            case.probe.reset_mock()
            with mock.patch.object(authority, 'ensure_snapshot_clean', inspected), \
                    mock.patch.object(lab, 'run_stage', side_effect=stage), \
                    mock.patch.dict(lab.OUTPUT, format='json'), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = lab.run_suite(args)
            return code, json.loads(stdout.getvalue()), stderr.getvalue(), case.calls, case.probe.call_count

        return run

    def assert_refused(self, result, detail):
        code, record, stderr, stages, probes = result
        self.assertEqual((code, record['status'], record['infrastructure']['reason']), (2, 'BLOCKED', REASON))
        self.assertEqual(record['invocation']['attempted_stages'], 0)
        self.assertEqual((stages, probes, self.proofs()), ([], 0, []))
        self.assertIn(detail, stderr)
        with order.ADMISSION(str(self.lease), 0) as owner:
            self.assertEqual(owner.load(), [])
        return Path(record['run_dir']) / 'workspace'

    def assert_dispatched(self, result):
        _, record, _, stages, probes = result
        self.assertGreater(record['invocation']['attempted_stages'], 0)
        self.assertTrue(stages)
        self.assertEqual(probes, 1)
        self.assertEqual(len(self.proofs()), 1)
        self.assertTrue(self.admitted())
        return Path(record['workspace'])

    def test_refused_copy_leaves_same_lease_usable(self):
        def relative_link(workspace):
            target = next(workspace.iterdir())
            (workspace / 'alias').symlink_to(target.name)

        def hard_link(workspace):
            os.link(next(workspace.iterdir()), workspace / 'alias')

        def writable(workspace):
            file = workspace / 'shared.txt'
            file.touch()
            file.chmod(0o622)

        for mode in MODES:
            for name, edit, detail in (
                    ('symbolic link', relative_link, 'symbolic links'),
                    ('hard link', hard_link, 'hard links'),
                    ('writable mode', writable, 'writable by group or others')):
                with self.subTest(mode=mode, shape=name), self.fixture(mode) as (run, _, _):
                    workspace = self.assert_refused(run(edit), detail)
                    self.assertTrue(workspace.exists())
                    self.assert_dispatched(run())

    def test_copy_below_at_and_above_each_proof_limit(self):
        def per_file(workspace, size):
            sparse(workspace / 'payload.bin', size)

        for mode in MODES:
            for edit, limit, detail in ((per_file, 16 * MIB, '16 MiB'),
                                        (file_count, 4096, '4,096 entries'),
                                        (total_size, 256 * MIB, '256 MiB')):
                for offset in (-1, 0, 1):
                    with self.subTest(mode=mode, limit=detail, offset=offset), self.fixture(mode) as (run, _, _):
                        result = run(lambda workspace: edit(workspace, limit + offset))
                        if offset <= 0:
                            self.assert_dispatched(result)
                        else:
                            self.assert_refused(result, detail)
                            self.assert_dispatched(run())

    def test_excluded_source_paths_do_not_count_toward_the_proof(self):
        for mode in MODES:
            with self.subTest(mode=mode), self.fixture(mode) as (run, project, excludes):
                excludes.append('skip-me')
                skipped = project / 'skip-me'
                if mode == 'native-budget':
                    skipped.symlink_to(next(project.iterdir()).name)
                else:
                    sparse(skipped, 16 * MIB + 1)
                workspace = self.assert_dispatched(run())
                self.assertFalse(os.path.lexists(workspace / skipped.name))

    def test_native_copy_keeps_portable_symlinks_and_normalizes_source_hard_links(self):
        with self.fixture('native-budget') as (run, project, _):
            original = next(project.iterdir())
            alias = project / 'alias'
            alias.symlink_to(original.name)
            workspace = self.assert_refused(run(), 'symbolic links')
            self.assertTrue((workspace / alias.name).is_symlink())
            alias.unlink()
            os.link(original, alias)
            workspace = self.assert_dispatched(run())
            self.assertEqual((workspace / alias.name).stat().st_nlink, 1)
            self.assertNotEqual((workspace / original.name).stat().st_ino, (workspace / alias.name).stat().st_ino)

    def test_copy_interruption_and_post_start_growth_have_distinct_custody(self):
        def stop(workspace):
            raise KeyboardInterrupt

        def growth(workspace):
            sparse(workspace / 'grown.bin', 16 * MIB + 1)

        for mode in MODES:
            with self.subTest(mode=mode), self.fixture(mode) as (run, _, _):
                code, record, _, stages, probes = run(stop)
                self.assertEqual((code, record['status'], stages, probes, self.proofs()), (2, 'INTERRUPTED', [], 0, []))
                self.assertTrue(self.admitted())
                self.assert_dispatched(run())
                _, record, _, stages, _ = run(during=growth)
                self.assertTrue(stages)
                self.assertEqual(record['status'], 'FAIL')
                self.assertEqual(record['infrastructure']['reason'], 'host-registry-unsafe')
                self.assertEqual(len(self.proofs()), 1)
                self.assertFalse(self.admitted())
                self.assertTrue((Path(record['workspace']) / 'grown.bin').is_file())

    def test_diagnostic_redacts_names_and_reports_no_link_target_or_absolute_path(self):
        def relative_link(workspace):
            (workspace / 'candidate-target.txt').touch()
            (workspace / 'synthetic-key\nother').symlink_to('candidate-target.txt')

        with self.fixture('native-budget') as (run, project, _):
            result = run(relative_link)
            self.assert_refused(result, 'symbolic links')
            failure = json.loads(next(line for line in result[2].splitlines() if line.startswith('{')))
            message = failure['message']
            self.assertIn('<REDACTED>', message)
            for private in ('synthetic-key', 'candidate-target.txt', str(project.parent), '\n'):
                self.assertNotIn(private, message)

    def test_entry_budget_stops_enumeration_at_the_first_excess_entry(self):
        sandbox = order.fixtures.isolate(self)
        workspace = sandbox / 'workspace'
        workspace.mkdir()
        (workspace / 'original').touch()
        file_count(workspace, 4200)
        real_scan = os.scandir
        seen = []

        @contextlib.contextmanager
        def scan(fd):
            with real_scan(fd) as entries:
                def counted():
                    for entry in entries:
                        seen.append(entry.name)
                        yield entry
                yield counted()

        with mock.patch.object(proofs.os, 'scandir', side_effect=scan):
            with self.assertRaisesRegex(lab.LabError, '4,096 entries'):
                proofs.check_initial_workspace(workspace)
        self.assertEqual(len(seen), 4097)
