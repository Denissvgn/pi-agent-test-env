"""`report`: a Markdown account of one sealed run, for a pull request or for a user.

The report is built from result.json of the run (sealed), from changes.json when the run has one, from the text that
each agent stage wrote, and from plan.json for each agent's access, but only when plan.json matches plan_sha256 of the
sealed result. It shows the fields that render() names and nothing else; nothing is recomputed from traces.

Every value and every name is written as a Markdown code span, so text from an agent, a file name or a check name is
shown as text: it cannot be a link, an image, a mention or a table break. The agent's text is quoted in a fence, which
is literal too. Before anything is shown, the runner's own rule removes web addresses and the values of the secrets it
knows; this module adds the forms listed in NOTES.
"""
from pathlib import Path
import ipaddress
import os
import re
import sys

import application_credentials
from diagnostics import LabError, failure_text
import provenance
import run_changes
import secret_store

QUOTE_LINES = 200  # Lines of an agent's text that the report quotes; the rest is named by its path.
TEXT_LIMIT = 16 * 1024 * 1024  # An agent's text longer than this is not read.
CELL_LIMIT = 300  # Characters of one value in a table.
LINE_LIMIT = 2000  # Characters of one quoted line.
CREDENTIAL = '<credential removed>'
PATH = '<path removed>'
ADDRESS = '<address removed>'
NOT_APPLICABLE = 'not applicable'
# Hosts that may stay in a report: the loopback names and the one the containers use for the host.
KEPT_HOSTS = frozenset(('localhost', 'host.docker.internal'))
NAMED = re.compile(r'(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|authorization|password|passwd|secret|token|'
                   r'cookie)\b(\s*[:=]\s*)\S+')
BEARER = re.compile(r'(?i)\bbearer\s+\S+')
KEY_SHAPE = re.compile(r'\bsk-[A-Za-z0-9_-]{8,}')
USER_INFO = re.compile(r'(?<![\w.+-])[^\s/:@<>]+:[^\s/@<>]+@(?=[\w.\[-])')
# The project inside a container is /workspace; a path there is shown relative to the project.
WORKSPACE = re.compile(r'(?<![\w~.<>/-])/workspace((?:/[^\s\'"`<>|()\[\]{},;]*)?)(?![\w.-])')
IPV4 = re.compile(r'(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])')
IPV6 = re.compile(r'(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,}[0-9A-Fa-f]{0,4}(?![\w:.])')
# An absolute path: a slash that does not follow a word, so `and/or` and `a/b` are left alone.
ABSOLUTE = re.compile(r'(?<![\w~.<>])/[^\s\'"`<>|()\[\]{},;]+')
TICKS = re.compile(r'`+')
SENTENCE_TEXT = "Reviewer findings are the reviewer agent's text; they are not parsed into approval."

NOTES = (
    'Read: result.json of the run (sealed), changes.json, the text each agent stage wrote, and plan.json for each '
    'agent\'s access, but only when plan.json matches plan_sha256 of the sealed result. No trace, log or endpoint file '
    'is read.',
    'Never shown: the address of the model server, any other host name or address that the endpoint of the run names, '
    'environment values, check commands, the project path, the run directory path and any key.',
    'Removed from text that is shown: web addresses (shown as `<REDACTED>`); user information in an address; the value '
    'after a name such as key, token, secret, password or cookie, and after the word Bearer; a token that starts with '
    'sk-; the home directory (shown as `~`); the run directory (shown as `.`); a path under `/workspace`, which is the '
    'project in a container, is shown relative to the project; every other absolute path, such as a container path '
    'under `/opt` or `/tmp`, is shown as `<path removed>`; a private or link-local address, and an endpoint host name, '
    'are shown as `<address removed>`. Loopback addresses and `host.docker.internal` stay.',
    'Control and invisible characters are shown as escapes such as `\\x1b`, so a line break in a name shows as '
    '`\\x0a`.',
    'Not removed: the rest of the agent text, file names and check names. They are code spans or fenced text, so '
    'markup in them is shown as text, links do not work and nobody is mentioned.',
    'Not detected: a credential that appears without one of the names above, without the word Bearer and without the '
    'sk- form, and an address written in a form other than a dotted IPv4 or colon-separated IPv6 literal or an endpoint '
    'host name. The report cannot know a value it was not given.',
    'The sealed record does not mark which agent stage is a reviewer, so the report does not identify one by name.',
    'A value the record does not hold is shown as `unknown`. Older runs have no change summary, so their counts and '
    'omitted-path counts are unknown; they are not counted as zero.',
    'Cut: a table value after 300 characters, a quoted line after 2000 characters and the agent text after 200 lines. '
    'Each cut says how much was left out.',
)


def register(subparsers):
    report = subparsers.add_parser('report', help='Print a Markdown account of a sealed run')
    report.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    report.add_argument('--results-dir', default=_lab().default_runs_dir(),
                        help='Look up runs here (default: per-user runs directory)')
    report.add_argument('--output', metavar='FILE',
                        help='Write the Markdown to this new file (default: none, print it); an existing file is refused')
    report.set_defaults(handler=command)


def _lab():
    # pi_lab runs as __main__ from the command line; never import it a second time.
    for name in ('pi_lab', '__main__'):
        module = sys.modules.get(name)
        if callable(getattr(module, 'find_run_dir', None)):
            return module
    import pi_lab
    return pi_lab


def command(args) -> int:
    lab = _lab()
    root, markdown = render(lab, args)
    if args.output:
        target = write_output(lab, root, args.output, markdown)
        run_changes.write_out(f'Wrote {lab.printable(str(target))}\n'.encode('utf-8', 'backslashreplace'))
        return 0
    run_changes.write_out(markdown.encode('utf-8', 'backslashreplace'))
    return 0


def render(lab, args):
    """The run directory and the Markdown of its sealed record; raises LabError when the record cannot be used."""
    root, result = load(lab, args)
    entries, omitted = recorded_changes(lab, root, result)
    return root, Report(lab, root, result, entries, omitted).markdown()


def load(lab, args):
    root = lab.find_run_dir(args)
    if not root.is_dir():
        raise LabError('No run directory there: pass the directory that the run printed', 'run-not-found')
    if not os.path.lexists(root / 'result.json'):
        raise LabError(f'The run has no sealed result yet: {lab.printable(str(root))}', 'run-not-sealed')
    result = run_changes.read_record(root, 'result.json')
    if not isinstance(result, dict) or result.get('sealed') is not True:
        raise LabError(f'The result of the run is not sealed: {lab.printable(str(root))}', 'run-not-sealed')
    return root, result


def recorded_changes(lab, root: Path, result: dict):
    """(entries, omitted). Both None when the run has no change record; omitted None when the record has no summary."""
    summary = result.get('changes')
    if not os.path.lexists(root / 'changes.json'):
        if summary is None:
            return None, None
        raise LabError('The run records a change but has no changes.json', 'change-record-invalid')
    entries = run_changes.read_entries(lab, root)
    if summary is None:
        return entries, None
    omitted = run_changes.read_omitted(summary)
    run_changes.check_summary(run_changes.Run(root, result, entries, omitted))
    return entries, omitted


def plan_access(lab, root: Path, result: dict):
    """The access of each agent stage in plan.json; None when the plan is missing or does not match the sealed result."""
    try:
        plan = run_changes.read_record(root, 'plan.json')
    except LabError:
        return None
    facts = result.get('provenance')
    if not isinstance(plan, dict) or not isinstance(facts, dict) or provenance.digest(plan) != facts.get('plan_sha256'):
        return None
    return {task.get('name'): task.get('access') for task in rows_of(plan.get('agents'))}


def write_output(lab, root: Path, name: str, markdown: str) -> Path:
    path = Path(name).expanduser()
    path = path.parent.resolve() / path.name
    if path.is_relative_to(root.resolve()):
        raise LabError(f'The report file would be inside the run directory: {lab.printable(str(path))}', 'output-invalid',
                       'Choose a file outside the run directory.')
    try:
        file = open(path, 'x', encoding='utf-8')
    except FileExistsError:
        raise LabError(f'The report file already exists and is not overwritten: {lab.printable(str(path))}',
                       'output-exists', 'Choose another --output file or remove the existing one.') from None
    except (OSError, ValueError) as exc:
        raise LabError(f'The report file cannot be created: {run_changes.cause(exc)}', 'output-invalid',
                       'Choose an --output file in an existing, writable directory.') from None
    try:
        with file:
            file.write(markdown)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def span(text: str) -> str:
    """One Markdown code span: nothing in it is markup. A pipe is escaped, which a table needs and a span keeps."""
    if not text:
        return '(empty)'
    text = text.replace('|', '\\|')
    ticks = '`' * (max((len(run) for run in TICKS.findall(text)), default=0) + 1)
    pad = ' ' if text.startswith(('`', ' ')) or text.endswith(('`', ' ')) else ''
    return f'{ticks}{pad}{text}{pad}{ticks}'


def quote(lines: list[str]) -> list[str]:
    """A fenced block whose fence is longer than any run of backticks in it, so the text cannot close it."""
    longest = max((len(run) for line in lines for run in TICKS.findall(line)), default=0)
    fence = '`' * max(3, longest + 1)
    return [fence, *lines, fence]


def get(value, *path, default=None):
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return default
        value = value[key]
    return value


def rows_of(value) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def table(headers: list[str], rows: list[list[str]]) -> list[str]:
    lines = ['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join('---' for _ in headers) + ' |']
    return lines + ['| ' + ' | '.join(row) + ' |' for row in rows]


def endpoint_hosts(result: dict) -> list[str]:
    """The host names and addresses of the endpoint routes in the sealed result, without the ones that may stay."""
    from urllib.parse import urlsplit
    hosts = set()
    for route in (get(result, 'endpoint', 'routes', default={}) or {}).values():
        url = route.get('url') if isinstance(route, dict) else None
        try:
            host = urlsplit(url).hostname if isinstance(url, str) else None
        except ValueError:
            host = None
        if not host or host.lower() in KEPT_HOSTS:
            continue
        try:
            if ipaddress.ip_address(host).is_loopback:
                continue
        except ValueError:
            pass
        hosts.add(host.lower())
    return sorted(hosts, key=len, reverse=True)


def agent_text(lab, root: Path, label):
    """The text an agent stage wrote, read without following a link; None when its log directory holds none."""
    if not isinstance(label, str) or label in ('', '.', '..') or '/' in label or '\x00' in label:
        return None
    try:
        with run_changes.Tree(root) as tree, tree.directory((label,)) as fd, \
                run_changes.opened(fd, 'final.txt') as file:
            body = file.read(TEXT_LIMIT + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LabError(f'The text of stage {lab.printable(label)} cannot be read: {run_changes.cause(exc)}',
                       'change-record-invalid') from exc
    return body[:TEXT_LIMIT].decode('utf-8', 'backslashreplace')


def _workspace(match) -> str:
    parts = [part for part in match.group(1).split('/') if part]
    if any(part in ('.', '..') for part in parts):
        return PATH
    return '/'.join(parts) or '.'


def _address(match) -> str:
    """A private or link-local address is removed; loopback and public addresses are not."""
    token = match.group(0)
    try:
        address = ipaddress.ip_address(token)
    except ValueError:
        return token
    return ADDRESS if not address.is_loopback and (address.is_private or address.is_link_local) else token


class Report:
    def __init__(self, lab, root: Path, result: dict, entries, omitted):
        self.lab, self.root, self.result = lab, root, result
        self.entries, self.omitted = entries, omitted
        self.summary = result.get('changes') if isinstance(result.get('changes'), dict) else None
        self.access = plan_access(lab, root, result)
        self.hosts = endpoint_hosts(result)
        self.redactor = application_credentials.Redactor(secret_store.diagnostic_secrets())
        self.homes = sorted({str(Path.home()), os.path.expanduser('~')} - {'', '/'}, key=len, reverse=True)

    def scrub(self, text: str) -> str:
        text = failure_text(text, self.redactor)
        text = WORKSPACE.sub(_workspace, text)
        text = text.replace(str(self.root) + '/', '').replace(str(self.root), '.')
        for home in self.homes:
            text = text.replace(home + '/', '~/').replace(home, '~')
        for host in self.hosts:
            text = re.sub(r'(?<![\w.])' + re.escape(host) + r'(?!\w|\.\w)', ADDRESS, text, flags=re.IGNORECASE)
        text = IPV4.sub(_address, text)
        text = IPV6.sub(_address, text)
        text = BEARER.sub('Bearer ' + CREDENTIAL, text)
        text = NAMED.sub(lambda match: match.group(1) + match.group(2) + CREDENTIAL, text)
        text = KEY_SHAPE.sub(CREDENTIAL, text)
        text = USER_INFO.sub(CREDENTIAL + '@', text)
        return ABSOLUTE.sub(PATH, text)

    def clean(self, value) -> str:
        return self.lab.printable(self.scrub(str(value)))

    def code(self, value) -> str:
        """A value for a table: unknown when absent, a code span of at most CELL_LIMIT characters."""
        if value is None:
            return 'unknown'
        text = self.clean(value)
        if not text:
            return '(empty)'
        if len(text) <= CELL_LIMIT:
            return span(text)
        return f'{span(text[:CELL_LIMIT])} ({len(text) - CELL_LIMIT} more characters cut)'

    def markdown(self) -> str:
        result = self.result
        out = [f'# Run report: {self.code(result.get("status", "UNKNOWN"))}, '
               f'exit code {self.code(result.get("exit_code"))}', '']
        out += self.outcome()
        out += self.stages()
        out += self.checks()
        out += self.changed_files()
        out += self.agents_wrote()
        out += self.reviewer()
        out += self.limits()
        out += self.environment()
        out += ['## What this report leaves out', '']
        out += [f'- {note}' for note in NOTES] + ['']
        return '\n'.join(out) + '\n'

    def outcome(self) -> list[str]:
        result, code = self.result, self.code
        verdict = result.get('verdict') if isinstance(result.get('verdict'), dict) else {}
        rows = [
            ['Run', code(result.get('run_id'))],
            ['Status', code(result.get('status'))],
            ['Verdict', code(verdict.get('outcome'))],
            ['Reason', code(verdict.get('reason'))],
            ['Infrastructure', code(get(result, 'infrastructure', 'status'))],
            ['Started', code(result.get('started_at'))],
            ['Finished', code(result.get('finished_at'))],
            ['Termination', code(get(result, 'termination', 'reason'))],
            ['Process exit code', code(get(result, 'termination', 'process_exit_code'))],
            ['Workspace', code(result.get('workspace_mode'))],
            ['Protected paths unchanged', code(result.get('protected_paths_unchanged'))],
            ['Scope', code(result.get('scope'))],
        ]
        return ['## Outcome', '', *table(['Field', 'Value'], rows), '']

    def usage(self) -> dict:
        return {row.get('stage'): row for row in rows_of(get(self.result, 'usage_summary', 'stages'))}

    def stages(self) -> list[str]:
        code = self.code
        usage = self.usage()
        agents = rows_of(self.result.get('agents'))
        checks = {row.get('logs') for row in rows_of(self.result.get('checks'))}
        labels = {agent.get('logs') for agent in agents}
        rows = []
        for agent in agents:
            stats = usage.get(agent.get('logs'), {})
            access = code(self.access.get(agent.get('name'))) if self.access is not None else 'unknown'
            rows.append([code(agent.get('name')), code(stats.get('kind', 'agent')),
                         code(get(self.result, 'endpoint', 'model')), access, code(stats.get('turns')),
                         code(get(stats, 'tokens', 'input')), code(get(stats, 'tokens', 'output')),
                         code(stats.get('wall_seconds')), code(get(agent, 'process', 'exit_code')),
                         code(get(agent, 'process', 'termination_reason')),
                         code('verified' if agent.get('invocation_verified') is True else 'not verified')])
        for label, stats in usage.items():
            if label not in checks and label not in labels:
                rows.append([code(label), code(stats.get('kind')), NOT_APPLICABLE, NOT_APPLICABLE,
                             code(stats.get('turns')), code(get(stats, 'tokens', 'input')),
                             code(get(stats, 'tokens', 'output')), code(stats.get('wall_seconds')), 'unknown',
                             'unknown', NOT_APPLICABLE])
        headers = ['Stage', 'Kind', 'Model', 'Access', 'Turns', 'Input tokens', 'Output tokens', 'Wall seconds',
                   'Exit code', 'Termination', 'Invocation']
        return ['## Stages', '', *table(headers, rows), '',
                'Access is the access the stage had in the sealed plan: `ro` or `rw`. Termination is the reason its '
                'process record gives. A value the record does not hold is shown as unknown.', '']

    def checks(self) -> list[str]:
        code = self.code
        usage = self.usage()
        rows = []
        for check in rows_of(self.result.get('checks')):
            scorer = check.get('scorer') if isinstance(check.get('scorer'), dict) else {}
            status = scorer.get('status')
            outcome = scorer.get('task_status') if status == 'completed' and scorer.get('task_status') else status
            rows.append([code(check.get('name')), code(outcome), code(get(check, 'process', 'exit_code')),
                         code(usage.get(check.get('logs'), {}).get('wall_seconds')),
                         code(get(check, 'process', 'termination_reason')),
                         code(f'{check.get("logs")}/') if isinstance(check.get('logs'), str) else code(None)])
        headers = ['Check', 'Result', 'Exit code', 'Wall seconds', 'Termination', 'Log']
        return ['## Checks', '', *table(headers, rows), '']

    def changed_files(self) -> list[str]:
        code = self.code
        out = ['## Changed files', '']
        if self.entries is None:
            out += ['This run has no change record: changes.json is absent '
                    f'(workspace mode {code(self.result.get("workspace_mode"))}).', '']
            return out
        rows = [[code(entry.path), code(self.label(entry))] for entry in self.entries]
        out += table(['Path', 'Change'], rows)
        if self.summary is None:
            out += ['', 'Recorded counts: unknown. This run has no change summary in its result, so no counts are '
                    'recorded for it.', '']
        else:
            counts = self.summary
            out += ['', 'Recorded counts: ' + ', '.join(f'{name} {code(counts.get(key))}' for name, key in (
                ('added', 'added'), ('modified', 'modified'), ('deleted', 'deleted'), ('mode only', 'mode_only'),
                ('type changed', 'type_changed'), ('links', 'links'))) + '.', '']
        if self.summary is None:
            out += ['Omitted paths: unknown, because this run has no change summary.', '']
        elif self.omitted and self.omitted.get('total'):
            rules = ', '.join(f'{code(rule)} {code(count)}' for rule, count in self.omitted['rules'].items())
            out += [f'The change record leaves out {code(self.omitted["total"])} path(s) by rule: '
                    f'{rules or "none named"}.', '']
        return out

    @staticmethod
    def label(entry) -> str:
        if entry.before is None:
            return 'added'
        if entry.after is None:
            return 'deleted'
        if run_changes.is_link(entry.before) != run_changes.is_link(entry.after):
            return 'type changed'
        if entry.before[5:] == entry.after[5:] and entry.before[:4] != entry.after[:4]:
            return 'mode only'
        return 'modified'

    def agents_wrote(self) -> list[str]:
        code = self.code
        out = ['## What the agents wrote', '']
        agents = rows_of(self.result.get('agents'))
        if not agents:
            return out + ['No agent stage is recorded.', '']
        for agent in agents:
            label = agent.get('logs')
            access = self.access.get(agent.get('name')) if self.access is not None else None
            out += [f'### {code(agent.get("name"))}', '', f'Access in the sealed plan: {code(access)}.', '']
            text = agent_text(self.lab, self.root, label)
            if text is None:
                out += ['The log directory of this stage holds no `final.txt`.', '']
                continue
            lines = [self.clean(line) for line in text.splitlines()]
            shown = [line[:LINE_LIMIT] + (f' [line cut: {len(line) - LINE_LIMIT} more characters]'
                                          if len(line) > LINE_LIMIT else '') for line in lines[:QUOTE_LINES]]
            out += quote(shown) + ['']
            if len(lines) > QUOTE_LINES:
                out += [f'Only the first {QUOTE_LINES} of {len(lines)} lines are quoted; the rest is in '
                        f'{code(f"{label}/final.txt")}.', '']
        return out

    def reviewer(self) -> list[str]:
        out = ['## Reviewer findings', '', SENTENCE_TEXT, '']
        if self.access is None:
            return out + ['The plan of this run does not match the sealed result, so the access of each stage is '
                          'unknown. No reviewer is named here.', '']
        return out + ['The sealed record does not mark which agent stage, if any, is a reviewer, and the report does '
                      'not guess one from a name. Nothing is placed here; the text of every agent stage is under '
                      'What the agents wrote.', '']

    def limits(self) -> list[str]:
        code = self.code
        usage = self.usage()
        rows = []
        for agent in rows_of(self.result.get('agents')):
            effective = get(usage.get(agent.get('logs'), {}), 'limits', 'effective', default={})
            rows.append([code(agent.get('name')), code(effective.get('timeout_seconds')),
                         code(effective.get('max_turns')), code(effective.get('max_total_tokens'))])
        out = ['## Limits and budgets', '', *table(['Stage', 'Timeout seconds', 'Max turns', 'Max tokens'], rows), '']
        measured = get(self.result, 'measurement', 'agent_process_seconds')
        return out + [f'Agent process seconds: {code(measured)}.', '']

    def environment(self) -> list[str]:
        code = self.code
        result = self.result
        rows = [
            ['Pi release', code(get(result, 'release_contract', 'release'))],
            ['Pi version', code(get(result, 'provenance', 'pi_version') or get(result, 'image', 'capabilities', 'pi'))],
            ['Image reference', code(get(result, 'image', 'reference'))],
            ['Image id', code(get(result, 'image', 'id'))],
            ['Model', code(get(result, 'endpoint', 'model'))],
            ['Context window', code(get(result, 'endpoint', 'context_window'))],
            ['Max output tokens', code(get(result, 'endpoint', 'max_tokens'))],
            ['Selected platform', code(get(result, 'host', 'selected_platform'))],
            ['Native platform', code(get(result, 'host', 'native_platform'))],
            ['Network mode', code(get(result, 'network', 'mode'))],
        ]
        return ['## Environment', '', *table(['Field', 'Value'], rows), '']

