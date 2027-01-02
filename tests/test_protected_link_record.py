"""The limit on the link targets of the protected paths, at the size of the run's records.

Every record is read back only up to 1 MiB. The targets are listed in protected-links.json and again
in summary.json and result.json, which keep 128 KiB for the rest of the run; their hashes go into
protected-before.json, which is read after the agents. Targets that fill a record exactly still run;
one more stops the run with too-many-links before the first stage."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import pi_lab as lab
import reasons

RECORD = lab.controls.RECORD_LIMIT
LIST_LIMIT = RECORD - lab.LINK_RECORD_RESERVE
PLAN = {'schema': 1, 'agents': [{'name': 'dev', 'prompt': 'Synthetic task', 'require_tools': []}],
        'checks': [{'name': 'oracle', 'argv': ['true']}], 'protected_paths': ['tests']}


def saved_size(value):
    """The bytes of `value` as a record file, measured here independently of the runner."""
    return len((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def row(number, pad=0):
    return {'path': f'files/f{number:05d}' + 'x' * 200, 'link': f'tests/l{number:05d}' + 'y' * pad}


def make(root, rows, files=False):
    (root / 'tests').mkdir(parents=True, exist_ok=True)
    (root / 'files').mkdir(exist_ok=True)
    for entry in rows:
        os.symlink('../' + entry['path'], root / entry['link'])
        if files:
            (root / entry['path']).write_text('')


def filling(size_of, limit):
    """Rows whose `size_of` is exactly `limit`: as many as fit, then longer link names for the rest."""
    first = size_of([row(0)])
    step = size_of([row(0), row(1)]) - first
    count = 1 + (limit - first) // step
    rows = [row(number) for number in range(count)]
    missing, number = limit - (first + (count - 1) * step), count - 1
    while missing:
        pad = min(missing, 200)
        rows[number] = row(number, pad)
        missing -= pad
        number -= 1
    assert size_of(rows) == limit
    return rows


def listed_size(rows):
    """The lists as summary.json and result.json hold them: every row leads through the folder `files`."""
    return saved_size({'protected_inputs': {'link_targets': rows,
                                            'link_passages': [{'path': 'files', 'state': 'directory'}]}})


def hashed_size(rows):
    """protected-before.json for these targets of empty files."""
    with tempfile.TemporaryDirectory() as td:
        make(Path(td), rows, files=True)
        return saved_size(lab.protected_hashes(Path(td), ['tests'] + [entry['path'] for entry in rows]))


class ListLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = filling(listed_size, LIST_LIMIT)

    def test_the_list_may_take_a_record_less_room_for_the_rest_of_the_run(self):
        self.assertEqual((RECORD, LIST_LIMIT), (1024 * 1024, 1024 * 1024 - 128 * 1024))

    def test_targets_that_fill_the_list_exactly_are_kept_and_one_more_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            make(workspace, self.rows, files=True)
            self.assertEqual(lab.protected_link_targets(workspace, ['tests'], []), self.rows)
            make(workspace, [{'path': 'files/zz', 'link': 'tests/zz'}], files=True)
            with self.assertRaises(lab.LabError) as stopped:
                lab.protected_link_targets(workspace, ['tests'], [])
        self.assertEqual(stopped.exception.reason, 'too-many-links')
        self.assertEqual(reasons.attribution('too-many-links'), 'configuration')
        message = str(stopped.exception)
        for part in (f'{len(self.rows)} targets', f'{LIST_LIMIT} bytes', '1 MiB', 'protect fewer paths'):
            self.assertIn(part, message)

    def test_the_links_are_not_read_far_past_the_limit(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            make(workspace, self.rows + [{'path': f'files/zz{n}', 'link': f'tests/zz{n:03d}'} for n in range(200)],
                 files=True)
            real, reads = os.readlink, []

            def counting(path, *a, **k):
                reads.append(path)
                return real(path, *a, **k)
            with mock.patch.object(lab.os, 'readlink', side_effect=counting), self.assertRaises(lab.LabError):
                lab.protected_link_targets(workspace, ['tests'])
        self.assertLessEqual(len(reads), len(self.rows) + 1)


class HashRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = filling(hashed_size, RECORD)
        assert listed_size(cls.rows) < LIST_LIMIT  # Here the hashes reach their limit first.

    def run_with(self, rows, stage):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            from test_results import fixture, mocked_suite
            top = Path(td)
            args = fixture(top)
            make(top / 'project', rows, files=True)
            lab.save(Path(args.plan), PLAN)
            args.include, args.exclude = [], []
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            code = lab.run_suite(args)
            run = (top / 'results' / 'latest').resolve()
            # Every record that holds the targets is read back through the record reader.
            names = ('summary.json', 'result.json', 'protected-links.json', 'protected-before.json')
            records = {name: lab.controls.read(run / name) for name in names if (run / name).exists()}
            if 'protected-before.json' in records:
                self.assertEqual(lab.read_protected_record(run / 'protected-before.json'), records['protected-before.json'])
            sizes = {name: (run / name).stat().st_size for name in records}
        return code, records, sizes

    def test_a_run_whose_hashes_fill_the_record_exactly_runs_to_its_checks(self):
        stages = []

        def stage(a, image, run, workspace, label, operation, **kw):
            (run / label).mkdir(exist_ok=True)
            stages.append(label)
            return {'exit_code': 0, 'cleanup_confirmed': True}
        code, records, sizes = self.run_with(self.rows, stage)
        self.assertEqual(sizes['protected-before.json'], RECORD)
        self.assertEqual(code, 0)
        self.assertTrue([label for label in stages if label.startswith('agent')], stages)
        self.assertEqual(records['protected-links.json']['added'], self.rows)
        self.assertEqual(records['result.json']['protected_inputs']['link_targets'], self.rows)
        self.assertEqual(records['result.json']['protected_inputs']['status'], 'unchanged')
        self.assertEqual(records['result.json']['status'], 'PASS')

    def test_a_run_with_one_target_more_stops_before_the_first_stage(self):
        more = self.rows + [{'path': 'files/zz', 'link': 'tests/zz'}]
        code, records, _ = self.run_with(more, AssertionError('a stage started'))
        self.assertEqual(code, 2)
        self.assertEqual(records['summary.json']['infrastructure']['reason'], 'too-many-links')
        self.assertEqual(records['summary.json']['agents'], [])
        self.assertNotIn('protected-before.json', records)

    def test_the_refusal_names_the_size_and_the_limit(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            make(workspace, self.rows, files=True)
            added = lab.protected_link_targets(workspace, ['tests'])
            self.assertEqual(saved_size(lab.protected_before(workspace, ['tests'], added)), RECORD)
            more = self.rows + [{'path': 'files/zz', 'link': 'tests/zz'}]
            make(workspace, more[-1:], files=True)
            added = lab.protected_link_targets(workspace, ['tests'])
            with self.assertRaises(lab.LabError) as stopped:
                lab.protected_before(workspace, ['tests'], added)
        self.assertEqual(stopped.exception.reason, 'too-many-links')
        message = str(stopped.exception)
        for part in (f'{len(more)} other paths', 'protected-before.json', f'{RECORD} bytes (1 MiB)', 'protect fewer paths'):
            self.assertIn(part, message)

    def test_declared_paths_too_large_by_themselves_are_not_blamed_on_their_links(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            make(workspace, [row(0)], files=True)
            added = lab.protected_link_targets(workspace, ['tests'])
            alone = saved_size(lab.protected_hashes(workspace, ['tests']))
            with mock.patch.object(lab.controls, 'RECORD_LIMIT', alone - 1):
                with self.assertRaises(lab.LabError) as stopped:
                    lab.protected_before(workspace, ['tests'], added)
                self.assertEqual(stopped.exception.reason, 'protected-record-too-large')
            with mock.patch.object(lab.controls, 'RECORD_LIMIT', alone):
                with self.assertRaises(lab.LabError) as stopped:
                    lab.protected_before(workspace, ['tests'], added)
                self.assertEqual(stopped.exception.reason, 'too-many-links')


if __name__ == '__main__':
    unittest.main()
