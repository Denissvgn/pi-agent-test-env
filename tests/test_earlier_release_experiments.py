"""An application experiment prepared before a later Pi release was adopted stays readable and stays not runnable.

The earlier runner is this one with the newest releases taken out of the reviewed set.
No Docker, helper, Pi, model, network or scorer process is executed.
"""
import argparse
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime')]
import application_experiments as app
import experiments
import pi_lab as lab
import provenance
import release_contracts
import test_application_experiment_integration as integration
import test_application_experiments as experiment_fixture

EARLIER = release_contracts.RELEASES[:-1]
EARLIER_SETS = (EARLIER, EARLIER[:-1])  # before the last adoption, and before the one before it


def before_the_newest_release(reviewed=EARLIER):
    return mock.patch.object(release_contracts, 'RELEASES', reviewed)


class FinishedExperimentTests(unittest.TestCase):
    def test_it_is_reported_and_exported_and_not_resumed(self):
        for reviewed in EARLIER_SETS:
            with self.subTest(newest=reviewed[-1]):
                self.reported_and_exported_and_not_resumed(reviewed)

    def reported_and_exported_and_not_resumed(self, reviewed):
        fixture = integration.ApplicationExperimentIntegrationTests(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.prepared
        with before_the_newest_release(reviewed):
            fixture.prepare()
            self.assertEqual(experiments.execute(root, lab, session='fixture')['status'], 'completed')

        metadata, _ = experiments.verify(root, lab)
        self.assertEqual(set(metadata['release_contracts']), set(reviewed))
        for op in ('experiment-report', 'experiment-export'):
            with self.subTest(op), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(experiments.command(argparse.Namespace(op=op, experiment=str(root)), lab), 0)
        counts = json.loads((root / 'comparison.json').read_text())['counts_totals']
        self.assertEqual((counts['planned'], counts['eligible'], counts['successful']), (4, 4, 4))
        self.assertEqual(len((root / 'trials.jsonl').read_text().splitlines()), 4)

        observed = len(fixture.observed)
        with self.assertRaisesRegex(experiments.ExperimentError, 'release contracts'):
            experiments.execute(root, lab, session='fixture', resume=True)
        self.assertEqual(len(fixture.observed), observed)


class SavedReleaseSetTests(unittest.TestCase):
    def setUp(self):
        self.case = experiment_fixture.ApplicationExperimentTests(methodName='runTest')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        with before_the_newest_release():
            self.case.prepare()
        self.root = self.case.root / 'prepared'
        self.metadata = self.case.json(self.root / 'experiment.json')
        self.used = self.case.source['runtime']['pi_release']

    def save(self, bindings):
        self.case.rehash(self.root, {'experiment.json': {**self.metadata, 'release_contracts': bindings}})

    def refused(self):
        with self.assertRaises(app.ApplicationExperimentError):
            app.verify(self.root, lab)

    def test_the_set_it_was_prepared_with_is_read_but_not_run(self):
        app.verify(self.root, lab)
        with mock.patch.object(experiments, 'platform', mock.Mock(machine=lambda: 'arm64')), \
                self.assertRaisesRegex(experiments.ExperimentError, 'release contracts'):
            experiments.execute(self.root, lab, session='fixture', runner=mock.Mock())
        self.assertFalse((self.root / 'attempts').exists())

    def test_only_reviewed_releases_with_their_identities_are_read(self):
        saved = self.metadata['release_contracts']
        one = saved[self.used]
        unused = next(release for release in saved if release != self.used)
        # A release the plans do not use may be absent: the check is not for one fixed set.
        self.save({release: value for release, value in saved.items() if release != unused})
        app.verify(self.root, lab)
        cases = {
            'empty set': {},
            'not an object': list(saved),
            'unknown release': {**saved, '9.9.9': {**one, 'release': '9.9.9'}},
            'release of the plans absent': {release: value for release, value in saved.items() if release != self.used},
            'other digest': {**saved, self.used: {**one, 'sha256': '0' * 64}},
            'other revision': {**saved, self.used: {**one, 'revision': one['revision'] + 1}},
            'other id': {**saved, unused: {**saved[unused], 'id': one['id']}},
            'other release inside': {**saved, unused: one},
            'field missing': {**saved, unused: {key: value for key, value in saved[unused].items() if key != 'id'}},
            'field added': {**saved, unused: {**saved[unused], 'note': 'x'}},
            'boolean revision': {**saved, unused: {**saved[unused], 'revision': True}},
        }
        for name, bindings in cases.items():
            with self.subTest(name):
                self.save(copy.deepcopy(bindings))
                self.refused()

    def test_a_release_written_twice_is_refused(self):
        entry = json.dumps(self.used) + ':' + json.dumps(self.metadata['release_contracts'][self.used],
                                                          sort_keys=True, separators=(',', ':'))
        path = self.root / 'experiment.json'
        body = path.read_text()
        self.assertEqual(body.count(entry), 1)
        path.chmod(0o600)
        path.write_text(body.replace(entry, entry + ',' + entry))
        path.chmod(0o444)
        integrity = self.case.json(self.root / 'integrity.json')
        integrity['files']['experiment.json'] = '0444:' + hashlib.sha256(path.read_bytes()).hexdigest()
        integrity['fingerprint'] = provenance.digest(integrity['files'])
        self.case.put(self.root / 'integrity.json', integrity)
        self.refused()


if __name__ == '__main__':
    unittest.main()
