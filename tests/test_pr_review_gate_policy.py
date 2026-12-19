"""The review gate gives one answer for one input at every entry point, and its receipts say what was asked for.

The entry points are the gate script, the `pr-review-gate` command of the runner and
a direct call of the shared evaluation. The snapshot used here is fully green, so
only the policy input can decide the outcome. No network access.
"""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tests'), str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime')]
import pi_lab
import pr_review_gate as gate
import test_pr_review_gate as fixtures

HEAD = fixtures.HEAD
RECORD = 'accepted by the reviewer in the pull request'
SECRET = 'ghp_' + 'FakeSecretForThisTest0123456789'
PASS, BLOCKED, REFUSED = 'PASS', 'BLOCKED', 'REFUSED'
CONTROLS = {'script': gate.main, 'runner': lambda argv: pi_lab.cli(['pr-review-gate', *argv])}


def green():
    """Everything passes, even for check names that a padded request would match."""
    state = fixtures.snapshot()
    state['reviews'][0].update(user={'login': 'Some-Reviewer'}, state='APPROVED', body='')
    names = ('ci-ok', ' ci-ok', 'ci-ok ', 'ci-ok\n', 'ci-ok\u00a0', '\x1fci-ok', '', ' ', 'two words')
    state['checks'] = [{'id': number, 'name': name, 'head_sha': HEAD, 'status': 'completed', 'conclusion': 'success'}
                       for number, name in enumerate(names, 1)]
    return state


# label: (expected reviewers, required checks, review of record, outcome)
CASES = {
    'review of record': ([], ['ci-ok'], RECORD, PASS),
    'review of record with surrounding space': ([], ['ci-ok'], '  ' + RECORD + '\n', PASS),
    'very long review of record': ([], ['ci-ok'], 'x' * 100000, PASS),
    'reviewer': (['Some-Reviewer'], ['ci-ok'], None, PASS),
    'reviewer and review of record': (['Some-Reviewer'], ['ci-ok'], RECORD, PASS),
    'reviewer in other letter case': (['sOME-rEVIEWER'], [], None, PASS),
    'one reviewer in two letter cases': (['Some-Reviewer', 'some-reviewer'], [], None, PASS),
    'duplicate check': ([], ['ci-ok', 'ci-ok'], RECORD, PASS),
    'check with inner space': ([], ['two words'], RECORD, PASS),
    'reviewer who did not review': (['Other'], ['ci-ok'], RECORD, BLOCKED),
    'absent check': ([], ['other'], RECORD, BLOCKED),
    'check in other letter case': ([], ['CI-OK'], RECORD, BLOCKED),
    'check with zero-width space': ([], ['ci-ok\u200b'], RECORD, BLOCKED),
    'check with control character': ([], ['ci\x07-ok'], RECORD, BLOCKED),
    'check with leading space': ([], [' ci-ok'], RECORD, REFUSED),
    'check with trailing space': ([], ['ci-ok '], RECORD, REFUSED),
    'check with trailing newline': ([], ['ci-ok\n'], RECORD, REFUSED),
    'check with no-break space': ([], ['ci-ok\u00a0'], RECORD, REFUSED),
    'check with leading separator control': ([], ['\x1fci-ok'], RECORD, REFUSED),
    'padded check after a valid one': ([], ['ci-ok', ' ci-ok'], RECORD, REFUSED),
    'empty check': ([], [''], RECORD, REFUSED),
    'blank check': ([], [' '], RECORD, REFUSED),
    'reviewer and empty review text': (['Some-Reviewer'], ['ci-ok'], '', REFUSED),
    'reviewer and blank review text': (['Some-Reviewer'], ['ci-ok'], ' \t\n', REFUSED),
    'reviewer and Unicode blank review text': (['Some-Reviewer'], ['ci-ok'], '\u00a0\u2003\u3000', REFUSED),
    'nobody named': ([], ['ci-ok'], None, REFUSED),
    'nobody named, empty review text': ([], ['ci-ok'], '', REFUSED),
    'nobody named, blank review text': ([], ['ci-ok'], ' \t\n\u2003', REFUSED),
    'empty reviewer': ([''], ['ci-ok'], RECORD, REFUSED),
    'padded reviewer': (['Some-Reviewer '], ['ci-ok'], RECORD, REFUSED),
    'reviewer with a look-alike letter': (['S\u043eme-Reviewer'], ['ci-ok'], RECORD, REFUSED),
}


def arguments(reviewers, checks, record):
    return ['--repo', 'owner/repository', '--pr', '3', '--head', HEAD,
            *('--expect-reviewer=' + name for name in reviewers), *('--require-check=' + name for name in checks),
            *(['--independent-review=' + record] if record is not None else [])]


def run(control, argv):
    """(exit code, standard output, standard error) of one command-line control."""
    output, error = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
        try:
            code = control(argv)
        except SystemExit as exc:
            code = exc.code
    return code, output.getvalue(), error.getvalue()


class SameAnswerTests(unittest.TestCase):
    def test_each_input_has_one_outcome_at_every_entry_point(self):
        for label, (reviewers, checks, record, outcome) in CASES.items():
            for name, control in CONTROLS.items():
                with self.subTest(case=label, entry=name), mock.patch.object(gate, 'collect', return_value=green()) as collect:
                    code, output, _ = run(control, arguments(reviewers, checks, record))
                    self.assertEqual(code, 0 if outcome == PASS else 2)
                    self.assertEqual(collect.called, outcome != REFUSED)
                    if outcome != REFUSED:
                        self.assertEqual(json.loads(output)['status'], outcome)
                    else:
                        self.assertNotIn('"PASS"', output)
            with self.subTest(case=label, entry='evaluation'):
                def evaluate(state):
                    return gate.evaluate(state, 'owner/repository', 3, HEAD, reviewers, checks, record)
                if outcome == REFUSED:
                    # The evidence is unusable on purpose: the input is refused before it is read.
                    with self.assertRaises(ValueError):
                        evaluate(None)
                else:
                    self.assertEqual(evaluate(green())['status'], outcome)

    def test_a_malformed_target_is_refused_at_every_entry_point(self):
        for repo, number, head in (('owner', 3, HEAD), ('owner/repository', 0, HEAD), ('owner/repository', -3, HEAD),
                                   ('owner/repository', 3, HEAD[1:]), ('owner/repository', 3, HEAD.upper()),
                                   ('owner/repository', 3, HEAD + '\n')):
            argv = ['--repo', repo, '--pr=' + str(number), '--head', head, '--independent-review', RECORD]
            for name, control in CONTROLS.items():
                with self.subTest(target=(repo, number, head), entry=name), mock.patch.object(gate, 'collect') as collect:
                    self.assertEqual(run(control, argv)[0], 2)
                    collect.assert_not_called()
            with self.subTest(target=(repo, number, head), entry='evaluation'), self.assertRaises(ValueError):
                gate.evaluate(None, repo, number, head, [], [], RECORD)

    def test_the_evaluation_refuses_values_a_command_line_cannot_pass(self):
        # An iterator could be consumed before the checks are evaluated, which would require nothing.
        for label, reviewers, checks, record in (
                ('checks as text', [], '', RECORD), ('checks as iterator', [], iter(['absent']), RECORD),
                ('checks missing', [], None, RECORD), ('check that is not text', [], [1], RECORD),
                ('reviewers as text', 'Some-Reviewer', [], RECORD), ('reviewers as iterator', iter(['Other']), [], RECORD),
                ('review that is not text', ['Some-Reviewer'], [], True)):
            with self.subTest(label), self.assertRaises(ValueError):
                gate.evaluate(green(), 'owner/repository', 3, HEAD, reviewers, checks, record)


class AttributionTests(unittest.TestCase):
    def test_named_reviewers_and_review_text_reach_the_evaluation_unchanged(self):
        reviewers, record = ['Some-Reviewer', 'second-Bot[bot]', 'some-reviewer'], '  ' + RECORD + ' \u2013 round 2\n'
        for name, control in CONTROLS.items():
            with self.subTest(entry=name), mock.patch.object(gate, 'collect', return_value=green()), \
                    mock.patch.object(gate, 'evaluate', wraps=gate.evaluate) as evaluate:
                _, output, _ = run(control, arguments(reviewers, ['ci-ok'], record))
                call = evaluate.call_args
                self.assertEqual(call.args[4], reviewers)
                self.assertEqual(call.kwargs, {'required_checks': ['ci-ok'], 'review_of_record': record})
                self.assertEqual(json.loads(output)['expected_reviewers'], reviewers)
                self.assertEqual(json.loads(output)['review_of_record'], record)


class BlockedReceiptTests(unittest.TestCase):
    def assert_policy(self, receipt, reviewers, checks, record):
        self.assertEqual(receipt['status'], 'BLOCKED')
        self.assertEqual(receipt['expected_reviewers'], reviewers)
        self.assertEqual(receipt['required_checks'], [{'name': name, 'state': 'unknown'} for name in checks])
        self.assertEqual(receipt['review_of_record'], record)

    def test_unavailable_evidence_keeps_the_requested_policy(self):
        for reviewers, checks, record in ((['Some-Reviewer', 'Other'], ['ci-ok', 'two words'], RECORD),
                                          (['Some-Reviewer'], [], None), ([], ['ci-ok'], RECORD)):
            for name, control in CONTROLS.items():
                with self.subTest(entry=name, reviewers=reviewers), \
                        mock.patch.object(gate, 'collect', side_effect=ValueError('unavailable')):
                    code, output, _ = run(control, arguments(reviewers, checks, record))
                    self.assertEqual(code, 2)
                    self.assert_policy(json.loads(output), reviewers, checks, record)

    def test_a_request_that_names_nobody_keeps_the_requested_policy(self):
        for name, control in CONTROLS.items():
            with self.subTest(entry=name):
                code, output, _ = run(control, arguments([], ['ci-ok'], None))
                self.assertEqual(code, 2)
                self.assert_policy(json.loads(output), [], ['ci-ok'], None)

    def test_no_output_repeats_a_diagnostic_a_token_or_a_response_body(self):
        def answer(code, output, error=''):
            return {'return_value': subprocess.CompletedProcess(['gh'], code, output, error)}
        failures = {
            'command failure': answer(1, '{"message": "%s"}' % SECRET, 'gh: token %s refused' % SECRET),
            'response that is not JSON': answer(0, 'proxy page ' + SECRET),
            'response with errors': answer(0, json.dumps({'errors': [{'message': SECRET}]})),
            'response of another shape': answer(0, json.dumps({'head': SECRET})),
            'response for another head': answer(0, json.dumps({'head': {'sha': SECRET}})),
            'missing program': {'side_effect': FileNotFoundError(2, SECRET, SECRET)},
            'timeout': {'side_effect': subprocess.TimeoutExpired(['gh', SECRET], 30, SECRET, SECRET)},
            'unknown key': {'side_effect': KeyError(SECRET)},
        }
        for label, behaviour in failures.items():
            for name, control in CONTROLS.items():
                with self.subTest(failure=label, entry=name), mock.patch.object(gate.subprocess, 'run', **behaviour) as called:
                    code, output, error = run(control, arguments(['Some-Reviewer'], ['ci-ok'], RECORD))
                    self.assertTrue(called.called)
                    self.assertEqual(code, 2)
                    self.assert_policy(json.loads(output), ['Some-Reviewer'], ['ci-ok'], RECORD)
                    self.assertNotIn(SECRET, output + error)


if __name__ == '__main__':
    unittest.main()
