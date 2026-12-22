#!/usr/bin/env python3
"""Open one review issue when upstream has published a newer Pi release.

`check` compares npm's `latest` Pi with the newest reviewed release and looks for an
issue titled `Review Pi <version>`. It prints `release=` and `base=` for
tools/pi_release_intake.py when a review is due, and an empty `release=` otherwise.
`open` looks for the issue again and opens it with a summary of the intake's packet.

An open issue with that title counts whoever opened it. A closed one counts only when
the watch opened it: closing it does not bring a second one, and nobody else can
silence the watch with an issue of their own that is closed again.

Everything read from npm, GitHub and the packet is untrusted. An answer that cannot be
fetched or is not what was expected ends with exit 1, and no issue is opened. The
watch adopts nothing and edits no file.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

sys.dont_write_bytecode = True
import pi_release_intake as intake  # noqa: E402

AUTHOR = 'github-actions[bot]'
ARTIFACT = 'pi-review-packet'
MAX_PAGES = 100
MAX_FINDINGS, MAX_FINDING = 50, 300


class _RefusedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *arguments):
        return None  # A redirected POST would be repeated as a GET, whose answer opens nothing.


class Repository(intake.Upstream):
    """The repository that holds the review issues."""

    def __init__(self, repository, *, token=None, proxies=None, **options):
        if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+', repository or ''):
            raise intake.IntakeError('GITHUB_REPOSITORY must name OWNER/REPOSITORY')
        super().__init__(repository=repository, token=token, proxies=proxies, **options)
        handlers = [] if proxies is None else [urllib.request.ProxyHandler(proxies)]
        self._poster = urllib.request.build_opener(_RefusedRedirects(), *handlers)

    def existing_issue(self, title):
        """The number of the issue that already asks for this review, or None after reading all of them."""
        for page in range(1, MAX_PAGES + 1):
            batch = self.api(f'issues?state=all&sort=created&direction=asc&per_page=100&page={page}')
            if not isinstance(batch, list):
                raise intake.IntakeError('Unexpected GitHub issue listing')
            if not batch:
                if page == 1:
                    # Pull requests are listed too, so an empty first page is a wrong answer here.
                    raise intake.IntakeError('GitHub lists neither an issue nor a pull request')
                return None
            for item in batch:
                if not (isinstance(item, dict) and isinstance(item.get('title'), str)
                        and type(item.get('number')) is int and item.get('state') in ('open', 'closed')):
                    raise intake.IntakeError('Unexpected entry in the GitHub issue listing')
                if 'pull_request' in item or item['title'] != title:
                    continue
                author = item['user'].get('login') if isinstance(item.get('user'), dict) else None
                if item['state'] == 'open' or author == AUTHOR:
                    return item['number']
        raise intake.IntakeError(f'The GitHub issue listing did not end within {MAX_PAGES} pages')

    def create_issue(self, title, body):
        """Open the issue with one request that is never repeated here."""
        if not self._token:
            raise intake.IntakeError('Opening an issue needs GITHUB_TOKEN')
        request = urllib.request.Request(
            f'{self.github_api}/repos/{self.repository}/issues', method='POST',
            data=json.dumps({'title': title, 'body': body}).encode(),
            headers={'User-Agent': intake.USER_AGENT, 'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json'})
        request.add_unredirected_header('Authorization', 'Bearer ' + self._token)
        try:
            with self._poster.open(request, timeout=self.timeout) as response:
                status, answer = response.status, json.loads(response.read(intake.MAX_METADATA))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise intake.IntakeError(f'GitHub refused the issue with HTTP {exc.code}') from None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise intake.IntakeError(f'GitHub gave no readable answer to the new issue ({type(exc).__name__}); '
                                     'the next run looks for it first') from None
        number = answer.get('number') if isinstance(answer, dict) else None
        if status != 201 or type(number) is not int:
            raise intake.IntakeError(f'Unexpected answer to the new issue (HTTP {status}); the next run looks for it first')
        return number


def title_for(release):
    intake.parse_version(release)
    return f'Review Pi {release}'


def latest_release(upstream):
    manifest = upstream.npm_manifest('latest')
    if not isinstance(manifest, dict) or manifest.get('name') != upstream.package:
        raise intake.IntakeError(f'npm metadata does not describe {upstream.package}')
    intake.parse_version(manifest.get('version'))
    return manifest['version']


def base_for(reviewed):
    """The newest reviewed release that is not newer than `reviewed`; the intake compares with it."""
    limit = intake.parse_version(reviewed)
    known = [release for release in intake.release_contracts.RELEASES if intake.parse_version(release) <= limit]
    if not known:
        raise intake.IntakeError(f'No reviewed release is as old as {reviewed}')
    return max(known, key=intake.parse_version)


def check(upstream, github, assumed=None):
    """(release, base) when a review issue is due, or None; says on stderr what was found."""
    reviewed = assumed or intake.newest_reviewed()
    base = base_for(reviewed)
    latest = latest_release(upstream)
    if intake.parse_version(latest) <= intake.parse_version(reviewed):
        say(f'Upstream Pi {latest} is not newer than {reviewed}; nothing to do.')
        return None
    number = github.existing_issue(title_for(latest))
    if number is not None:
        say(f'Issue #{number} already asks for the review of Pi {latest}; nothing to do.')
        return None
    say(f'Upstream Pi {latest} is newer than {reviewed} and has no review issue.')
    return latest, base


def _line(text):
    """One printable line without backticks, so that it cannot leave the code block it is shown in."""
    text = ' '.join(''.join(char if char.isprintable() else ' ' for char in str(text)).split()).replace('`', "'")
    return text if len(text) <= MAX_FINDING else text[:MAX_FINDING] + ' [...]'


def issue_body(report, release, run_url, assumed=None):
    """The packet's summary. Upstream text stays in a code block: no link, mention or markup of it takes effect."""
    try:
        if report['target']['release'] != release:
            raise intake.IntakeError(f'The packet does not describe Pi {release}')
        base = report['base']['release']
        intake.parse_version(base)
        findings = [(item['severity'], _line(item['text'])) for item in report['findings']]
        statuses = [item['status'] for item in report['pinned_files']]
    except (KeyError, TypeError):
        raise intake.IntakeError('The packet is not a readable intake report') from None
    counts = ', '.join(f'{sum(kind == severity for kind, _ in findings)} {severity}' for severity in intake.SEVERITIES)
    lines = [f'Upstream has published Pi {release}. The newest reviewed release it was compared with is {base}.', '']
    if assumed:
        lines += [f'This is a test of the watch: it was told to take {assumed} as the newest reviewed release.', '']
    lines += [f'- Pinned upstream files that changed or are missing: {sum(status != "unchanged" for status in statuses)} '
              f'of {len(statuses)}', f'- Findings: {counts}', '', '```text']
    lines += [f'{severity}: {text}' for severity, text in findings[:MAX_FINDINGS]]
    if len(findings) > MAX_FINDINGS:
        lines.append(f'{len(findings) - MAX_FINDINGS} more in the packet')
    lines += ['```', '', f'The packet is the artifact `{ARTIFACT}` of [this run]({run_url}), until it expires. '
              'To prepare it again:', '', '```bash',
              f'python3 tools/pi_release_intake.py --release {release} --output-dir /tmp/pi-intake-{release}', '```', '',
              'The next steps are in CONTRIBUTING.md, under "Adopting a new Pi release". Nothing has been adopted. '
              'The watch opens no second issue for this release, also after this one is closed.']
    return '\n'.join(lines) + '\n'


def open_issue(github, release, packet, run_url, assumed=None):
    title = title_for(release)
    try:
        report = json.loads((Path(packet) / 'intake.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise intake.IntakeError('The packet has no readable intake.json') from None
    body = issue_body(report, release, run_url, assumed)
    number = github.existing_issue(title)
    if number is not None:
        say(f'Issue #{number} already asks for the review of Pi {release}; nothing to do.')
        return None
    number = github.create_issue(title, body)
    say(f'Opened issue #{number}: {title}')
    return number


def say(text):
    print(text, file=sys.stderr)


def run_url(environment):
    server, repository, run = (environment.get('GITHUB_' + name, '') for name in ('SERVER_URL', 'REPOSITORY', 'RUN_ID'))
    if not re.fullmatch(r'[0-9]+', run):
        raise intake.IntakeError('GITHUB_RUN_ID must be a number')
    return intake.checked_url(f'{server}/{repository}/actions/runs/{run}')


def version(text):
    try:
        intake.parse_version(text)
    except intake.IntakeError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return text


def parser():
    result = argparse.ArgumentParser(description='Open one review issue for a newer upstream Pi release.')
    commands = result.add_subparsers(dest='command', required=True)
    look = commands.add_parser('check', help='print release= and base= for GITHUB_OUTPUT; release= is empty when nothing is due')
    write = commands.add_parser('open', help='open the review issue unless it exists')
    write.add_argument('--release', required=True, type=version, help='the release that `check` printed')
    write.add_argument('--packet', required=True, help='output directory of tools/pi_release_intake.py')
    for command in (look, write):
        command.add_argument('--assume-reviewed', type=lambda text: version(text) if text else None, metavar='X.Y.Z',
                             help='for a test: take this version as the newest reviewed one; empty means the real one')
    return result


def main(argv=None, *, upstream=None, github=None, environment=os.environ):
    arguments = parser().parse_args(argv)
    try:
        github = github or Repository(environment.get('GITHUB_REPOSITORY'), token=intake.token_from(environment))
        if arguments.command == 'open':
            open_issue(github, arguments.release, arguments.packet, run_url(environment), arguments.assume_reviewed)
            return 0
        due = check(upstream or intake.Upstream(), github, arguments.assume_reviewed)
    except (intake.IntakeError, OSError, http.client.HTTPException) as exc:
        say(f'pi_upstream_watch: {exc}')
        return 1
    print(f'release={due[0]}\nbase={due[1]}' if due else 'release=')
    return 0


if __name__ == '__main__':
    sys.exit(main())
