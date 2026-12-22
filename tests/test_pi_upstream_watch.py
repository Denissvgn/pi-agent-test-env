"""The watch for upstream Pi releases opens one issue per release, and none after any wrong answer.

GitHub and npm are two synthetic servers on loopback; no test contacts the real ones.
"""
from contextlib import redirect_stderr, redirect_stdout
import http.server
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / 'tools'))
import numeric_server  # noqa: E402
import pi_release_intake as intake  # noqa: E402
import pi_upstream_watch as watch  # noqa: E402
import test_pi_release_intake as intake_fixture  # noqa: E402

REVIEWED = intake.newest_reviewed()
MAJOR, MINOR, PATCH = intake.parse_version(REVIEWED)
NEWER = f'{MAJOR}.{MINOR + 1}.0'
OLDEST = min(intake.release_contracts.RELEASES, key=intake.parse_version)
TITLE = f'Review Pi {NEWER}'
TOKEN = 'synthetic-token'
NPM_PATH = '/@earendil-works%2Fpi-coding-agent/latest'
ISSUES_PATH = '/repos/example/project/issues'
ENVIRONMENT = {'GITHUB_REPOSITORY': 'example/project', 'GITHUB_SERVER_URL': 'https://github.example',
               'GITHUB_RUN_ID': '77', 'GITHUB_TOKEN': TOKEN}


class Service:
    """A loopback server that records its requests; `answer(method, path, body)` gives (status, headers, body)."""

    def __init__(self, answer):
        self.requests = []
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_any(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                service.requests.append((self.command, self.path, self.headers.get('Authorization'), body))
                status, headers, reply = answer(self.command, self.path, body)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            do_GET = do_POST = handle_any

            def log_message(self, *args):
                pass

        self.server = numeric_server.NumericThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.root = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def issue(title, state='open', login='someone', **extra):
    return {'title': title, 'state': state, 'user': {'login': login}, **extra}


def answer_json(value, status=200):
    return status, {'Content-Type': 'application/json'}, json.dumps(value).encode()


class WatchCase(unittest.TestCase):
    def setUp(self):
        self.manifest = {'name': intake.NPM_PACKAGE, 'version': NEWER}
        self.issues = [issue('Something else', 'closed')]
        self.overrides = {}
        self.npm, self.github = Service(self.answer_npm), Service(self.answer_github)
        self.addCleanup(self.npm.close)
        self.addCleanup(self.github.close)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.packet = Path(temporary.name)
        self.write_packet()

    def answer_npm(self, method, path, body):
        return self.overrides.get('npm') or (answer_json(self.manifest) if path == NPM_PATH else answer_json({}, 404))

    def answer_github(self, method, path, body):
        """The issue list in pages of the asked size, and a POST that adds to it, as GitHub does it."""
        parts = urllib.parse.urlsplit(path)
        if parts.path != ISSUES_PATH:
            return answer_json({}, 404)
        if method == 'POST':
            if 'post' in self.overrides:
                return self.overrides['post']
            self.issues.append(issue(json.loads(body)['title'], login=watch.AUTHOR))
            return answer_json({'number': len(self.issues)}, 201)
        query = {name: values[0] for name, values in urllib.parse.parse_qs(parts.query).items()}
        page, size = int(query['page']), int(query['per_page'])
        if page in self.overrides:
            return self.overrides[page]
        chosen = [dict(item, number=number) for number, item in enumerate(self.issues, 1)
                  if query.get('state') == 'all' or item['state'] == 'open']
        return answer_json(chosen[(page - 1) * size:page * size])

    def write_packet(self, release=NEWER, findings=(), files=('changed', 'missing', 'unchanged')):
        (self.packet / 'intake.json').write_text(json.dumps({
            'target': {'release': release}, 'base': {'release': REVIEWED},
            'findings': [{'severity': severity, 'text': text} for severity, text in findings],
            'pinned_files': [{'status': status} for status in files]}))

    def posts(self):
        return [json.loads(body) for method, _path, _token, body in self.github.requests if method == 'POST']

    def run_watch(self, *argv, environment=ENVIRONMENT):
        upstream = intake.Upstream(npm_registry=self.npm.root, github_api=self.github.root, proxies={})
        github = watch.Repository('example/project', token=environment.get('GITHUB_TOKEN'), github_api=self.github.root,
                                  proxies={})
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = watch.main(list(argv), upstream=upstream, github=github, environment=environment)
        self.message = stderr.getvalue()
        return code, stdout.getvalue()

    def check(self, *argv):
        return self.run_watch('check', *argv)

    def open(self, *argv):
        return self.run_watch('open', '--release', NEWER, '--packet', str(self.packet), *argv)

    DUE = (0, f'release={NEWER}\nbase={REVIEWED}\n')
    NOTHING = (0, 'release=\n')


class CheckTests(WatchCase):
    def test_a_newer_release_without_an_issue_is_due(self):
        self.assertEqual(self.check(), self.DUE)

    def test_versions_are_compared_as_numbers(self):
        self.manifest['version'] = f'{MAJOR}.{MINOR + 100}.0'
        self.assertEqual(self.check(f'--assume-reviewed={MAJOR}.{MINOR + 9}.0')[1],
                         f'release={MAJOR}.{MINOR + 100}.0\nbase={REVIEWED}\n')

    def test_an_equal_or_older_release_asks_for_nothing_and_reads_no_issue(self):
        for version in (REVIEWED, OLDEST, '0.0.1'):
            with self.subTest(version=version):
                self.manifest['version'] = version
                self.assertEqual(self.check(), self.NOTHING)
        self.assertEqual(self.github.requests, [])

    def test_a_pre_release_or_malformed_version_fails_before_any_issue_is_read(self):
        for version in (NEWER + '-rc.1', NEWER + '+build', 'v' + NEWER, '9.9', '09.1.0', NEWER + '\n', NEWER + ' $(id)',
                        '٩.9.9', '', None, 9, [NEWER]):
            with self.subTest(version=version):
                self.manifest['version'] = version
                self.assertEqual(self.check(), (1, ''))
                self.assertIn('Not an exact X.Y.Z release', self.message)
        self.assertEqual(self.github.requests, [])

    def test_a_wrong_npm_answer_fails_before_any_issue_is_read(self):
        for reply in (answer_json({}, 500), answer_json({}, 404), (200, {}, b'<html>'), answer_json([]), answer_json({}),
                      answer_json({'name': 'other', 'version': NEWER})):
            with self.subTest(reply=reply):
                self.overrides['npm'] = reply
                self.assertEqual(self.check(), (1, ''))
        self.assertEqual(self.github.requests, [])

    def test_an_open_issue_counts_whoever_opened_it(self):
        self.issues.append(issue(TITLE))
        self.assertEqual(self.check(), self.NOTHING)
        self.assertIn('Issue #2', self.message)

    def test_a_closed_issue_counts_only_when_the_watch_opened_it(self):
        self.issues.append(issue(TITLE, 'closed', watch.AUTHOR))
        self.assertEqual(self.check(), self.NOTHING)
        self.issues[-1] = issue(TITLE, 'closed')
        self.assertEqual(self.check(), self.DUE)
        self.issues[-1] = dict(issue(TITLE, 'closed'), user=None)
        self.assertEqual(self.check(), self.DUE)

    def test_only_the_exact_title_of_an_issue_counts(self):
        self.issues += [issue(TITLE + '.1'), issue(TITLE + ' again'), issue('Review Pi ' + REVIEWED), issue(TITLE.lower()),
                        issue(TITLE, pull_request={'url': 'x'})]
        self.assertEqual(self.check(), self.DUE)

    def test_every_page_is_read_until_an_empty_one(self):
        self.issues = [issue(f'Issue {number}', 'closed') for number in range(250)] + [issue(TITLE)]
        self.assertEqual(self.check(), self.NOTHING)
        self.issues.pop()
        self.github.requests.clear()
        self.assertEqual(self.check(), self.DUE)
        self.assertEqual(len(self.github.requests), 4)

    def test_a_wrong_issue_listing_fails_on_any_page(self):
        self.issues = [issue(f'Issue {number}', 'closed') for number in range(150)]
        limited = (403, {'X-RateLimit-Remaining': '0'}, b'{}')
        for page in (1, 2, 3):
            for reply in (limited, answer_json({}, 500), answer_json({}, 404), (200, {}, b''), (200, {}, b'[{"title"'),
                          answer_json({'message': 'odd'}), answer_json(None), answer_json([None]),
                          answer_json([{'number': 1, 'state': 'open'}]), answer_json([issue('x', 'merged', number=1)]),
                          answer_json([issue('x')])):
                with self.subTest(page=page, reply=reply):
                    self.overrides = {page: reply}
                    self.assertEqual(self.check(), (1, ''))
                    self.assertEqual(self.open(), (1, ''))
        self.assertEqual(self.posts(), [])

    def test_a_listing_that_is_empty_or_never_ends_fails(self):
        self.issues = []
        self.assertEqual(self.check(), (1, ''))
        self.issues = [issue('x')]
        with mock.patch.object(watch, 'MAX_PAGES', 1):
            self.assertEqual(self.check(), (1, ''))
        self.assertIn('did not end within', self.message)

    def test_an_assumed_version_replaces_the_reviewed_one(self):
        self.manifest['version'] = REVIEWED
        self.assertEqual(self.check('--assume-reviewed='), self.NOTHING)
        self.assertEqual(self.check('--assume-reviewed=' + OLDEST), (0, f'release={REVIEWED}\nbase={OLDEST}\n'))
        self.manifest['version'] = NEWER
        self.assertEqual(self.check('--assume-reviewed=' + NEWER), self.NOTHING)
        self.assertEqual(self.check('--assume-reviewed=0.0.1'), (1, ''))
        self.assertIn('No reviewed release is as old as', self.message)

    def test_a_malformed_assumed_version_is_refused_before_any_request(self):
        for text in ('latest', NEWER + '-rc.1', '$(id)', NEWER + '\nrelease=9.9.9'):
            with self.subTest(text=text), self.assertRaises(SystemExit) as stopped:
                self.check('--assume-reviewed=' + text)
            self.assertEqual(stopped.exception.code, 2)
        self.assertEqual(self.npm.requests + self.github.requests, [])

    def test_npm_never_sees_the_token(self):
        self.check()
        self.assertEqual([token for _method, _path, token, _body in self.npm.requests], [None])
        self.assertEqual({token for _method, _path, token, _body in self.github.requests}, {'Bearer ' + TOKEN})


class OpenTests(WatchCase):
    def test_the_second_run_opens_no_second_issue(self):
        self.assertEqual(self.open()[0], 0)
        self.assertEqual(self.open()[0], 0)
        self.assertEqual([post['title'] for post in self.posts()], [TITLE])
        self.issues[-1]['state'] = 'closed'
        self.assertEqual(self.open()[0], 0)
        self.assertEqual(len(self.posts()), 1)

    def test_an_issue_that_appeared_after_the_check_is_seen(self):
        self.assertEqual(self.check(), self.DUE)
        self.issues.append(issue(TITLE))
        self.assertEqual(self.open()[0], 0)
        self.assertEqual(self.posts(), [])

    def test_a_refused_or_unclear_post_fails_and_is_not_repeated(self):
        moved = (302, {'Location': self.github.root + ISSUES_PATH + '?state=all&per_page=100&page=1'}, b'')
        for reply in (answer_json({}, 403), answer_json({}, 500), moved, answer_json({'number': 5}), (201, {}, b'x'),
                      answer_json({}, 201), answer_json([], 201)):
            with self.subTest(reply=reply):
                self.github.requests.clear()
                self.overrides = {'post': reply}
                self.assertEqual(self.open(), (1, ''))
                self.assertEqual(len(self.posts()), 1)
                self.assertEqual(self.github.requests[-1][0], 'POST')

    def test_without_a_token_or_a_readable_packet_nothing_is_sent(self):
        self.assertEqual(self.run_watch('open', '--release', NEWER, '--packet', str(self.packet),
                                        environment={**ENVIRONMENT, 'GITHUB_TOKEN': ''})[0], 1)
        self.write_packet(release=REVIEWED)
        self.assertEqual(self.open()[0], 1)
        for text in ('{', '[]', '{}', json.dumps({'target': {'release': NEWER}})):
            (self.packet / 'intake.json').write_text(text)
            self.assertEqual(self.open()[0], 1, text)
        (self.packet / 'intake.json').unlink()
        self.assertEqual(self.open()[0], 1)
        self.assertEqual(self.posts(), [])

    def test_the_body_summarizes_the_packet_and_names_the_run(self):
        self.write_packet(findings=[('blocking', 'One.'), ('review', 'Two.')])
        self.open()
        body = self.posts()[0]['body']
        for expected in ('changed or are missing: 2 of 3', '1 blocking, 0 contract, 1 review', 'blocking: One.\nreview: Two.',
                         'https://github.example/example/project/actions/runs/77', f'compared with is {REVIEWED}'):
            self.assertIn(expected, body)
        self.assertNotIn('test of the watch', body)
        self.issues.pop()
        self.open('--assume-reviewed=' + OLDEST)
        self.assertIn(f'test of the watch: it was told to take {OLDEST}', self.posts()[1]['body'])

    def test_upstream_text_cannot_leave_its_code_block(self):
        hostile = ('```\n@everyone ![x](https://example.invalid/x.png)', '~~~\r\n# Title', 'a\u202eb\u0000c\u2028d', 'x' * 100000)
        self.write_packet(findings=[('review', text) for text in hostile] * 30)
        self.open()
        body = self.posts()[0]['body']
        self.assertLess(len(body), 30000)
        block = re.search(r'(?ms)^```text\n(.*?)^```$', body).group(1)
        self.assertEqual(len(block.splitlines()), watch.MAX_FINDINGS + 1)
        for line in block.splitlines()[:-1]:
            self.assertTrue(line.startswith('review: ') and line.isprintable() and '`' not in line, line[:80])
        self.assertIn('@everyone', block)
        self.assertNotIn('@everyone', body.replace(block, ''))
        self.assertEqual(body.count('```'), 4)

    def test_a_packet_of_the_intake_becomes_an_issue(self):
        world = intake_fixture.World()
        self.addCleanup(world.close)
        world.populate()
        release = intake_fixture.TARGET
        output = self.packet / 'packet'
        with mock.patch.object(intake, 'reviewed_baseline', return_value=intake_fixture.baseline()), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(intake.main(['--release', release, '--output-dir', str(output), '--skip-tarball'],
                                         upstream=world.upstream()), 0)
        self.assertEqual(self.run_watch('open', '--release', release, '--packet', str(output))[0], 0, self.message)
        post = self.posts()[0]
        self.assertEqual(post['title'], f'Review Pi {release}')
        self.assertIn('0 blocking, 2 contract', post['body'])

    def test_the_repository_and_the_run_are_checked(self):
        for name in ('', 'project', 'a/b/c', 'a/b?x', '../x y'):
            with self.subTest(name=name), self.assertRaises(intake.IntakeError):
                watch.Repository(name)
        with self.assertRaises(intake.IntakeError):
            watch.run_url({**ENVIRONMENT, 'GITHUB_RUN_ID': '1)'})


if __name__ == '__main__':
    unittest.main()
