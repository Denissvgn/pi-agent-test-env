"""`report`: a Markdown account of one sealed run, for a pull request or for a user.

The report is built from result.json of the run (sealed), from changes.json when the run has one, from the text that
each agent stage wrote, and from plan.json for each agent's access, but only when plan.json matches plan_sha256 of the
sealed result. It shows the fields that render() names and nothing else; nothing is recomputed from traces.

Every value and every name is written as a Markdown code span, so text from an agent, a file name or a check name is
shown as text: it cannot be a link, an image, a mention or a table break. The agent's text is quoted in a fence, which
is literal too. The text is then filtered by the patterns below; they are described in NOTES, which the report prints.
"""
from pathlib import Path
import ipaddress
import os
import re
import sys
from urllib.parse import urlsplit

from diagnostics import LabError
from input_rules import CREDENTIAL_WORDS, EXPANDED_SUFFIXES
import provenance
import run_changes

QUOTE_LINES = 200  # Lines of an agent's text that the report quotes; the rest is named by its path.
TEXT_LIMIT = 16 * 1024 * 1024  # An agent's text is read up to this many bytes; the rest is counted and left out.
CELL_LIMIT = 300  # Characters of one value in a table.
LINE_LIMIT = 2000  # Characters of one quoted line.
CREDENTIAL = '<credential removed>'
PATH = '<path removed>'
ADDRESS = '<address removed>'
NOT_APPLICABLE = 'not applicable'
# Hosts that may stay in a report: the loopback names and the one the containers use for the host.
KEPT_HOSTS = frozenset(('localhost', 'host.docker.internal'))
# The runner's own rule for web addresses (diagnostics.failure_text).
URL = re.compile(r'https?://[^\s]+', re.IGNORECASE)
PEM = re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)', re.DOTALL)
# Everything after the name Authorization to the end of the line, whatever the scheme.
AUTHORIZATION = re.compile(r'(?im)(\bauthorization\b[ \t]*[:=])[^\n]*')
# The value after the schemes Basic and Bearer, when it is one token of at least 8 characters.
SCHEME = re.compile(r'(?i)\b(bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}')
VALUE = r'"[^"\n]*"?|\'[^\'\n]*\'?|[^\s"\'\n]+'
# NAME=value, NAME: value, "name": "value", export NAME="value"; the name may be quoted.
ASSIGN = re.compile(r'(?<![\w.-])(?P<name>[A-Za-z][A-Za-z0-9_.-]{0,127})(?P<quote>["\']?)[ \t]*(?P<sep>[:=])[ \t]*'
                    r'(?P<value>' + VALUE + ')')
# --name value and --name=value.
FLAG = re.compile(r'(?<![\w-])--(?P<name>[A-Za-z][A-Za-z0-9_.-]{0,127})(?P<sep>=|[ \t]+)(?P<value>' + VALUE + ')')
KEY_SHAPE = re.compile(r'\bsk-[A-Za-z0-9_-]{8,}')
# Bounded: an unbounded name runs from every word of a long run of `a=`, which is quadratic.
USER_INFO = re.compile(r'(?<![\w.+-])[^\s/:@<>]{1,64}:[^\s/@<>]{1,128}@(?=[\w.\[-])')
# The project inside a container is /workspace; a path there is shown relative to the project.
WORKSPACE = re.compile(r'(?<![\w~.<>/-])/workspace((?:/[^\s\'"`<>|()\[\]{},;]*)?)(?![\w.-])')
# Addresses: a dotted quad (leading zeros allowed) and a colon-separated IPv6 literal (with a dotted tail allowed).
IPV4 = re.compile(r'(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])')
IPV6 = re.compile(r'(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}(?:[0-9A-Fa-f]{0,4}|(?:\d{1,3}\.){3}\d{1,3})(?![\w:.])')
# Paths: a slash that does not follow a word, so `and/or`, `a/b` and `1/2` stay. A path with up to three spaced words
# is taken whole when a second slash comes after the spaces. The bounds keep the search linear.
PATH_CHARS = r"[^\s'\"`<>|()\[\]{},;]"
PATH_RE = re.compile(r'(?<![\w~./])(?:/' + PATH_CHARS + r'{1,200}(?: +' + PATH_CHARS + r'{1,200}){0,3}/' + PATH_CHARS
                     + r'{0,200}|/' + PATH_CHARS + r'+|~[A-Za-z_][\w.-]{0,63}/' + PATH_CHARS + '*)')
# A closing tag such as </div>: its slash after `<` is not a path.
TAG = re.compile(r'/[A-Za-z][\w:.-]*[ \t]*>')
TICKS = re.compile(r'`+')
SENTENCE_TEXT = "Reviewer findings are the reviewer agent's text; they are not parsed into approval."
FILTER_SENTENCE = 'The text below is filtered by patterns; read it before you post it.'

NOTES = (
    'Read: result.json of the run (sealed), changes.json, the text each agent stage wrote, and plan.json for each '
    'agent\'s access, but only when plan.json matches plan_sha256 of the sealed result. No trace, log or endpoint file '
    'is read.',
    'Not shown at all: the check commands, environment values, the project path and the run directory path. The model '
    'server is shown by its model id only.',
    'Filtered, in this order: web addresses (shown as `<REDACTED>`); a PRIVATE KEY block, whole; the whole line after '
    'the name Authorization; the value after Basic or Bearer, when it is one token of 8 or more characters; the value of '
    'a name that has a credential word of `input_rules.CREDENTIAL_WORDS` as one of its parts (split at `_`, `-`, `.` and '
    'at a change from lower to upper case), when the value is not only digits and the name is written as NAME=value, '
    'as a flag, as a quoted name, or with a colon when it is compound or upper case; user information in an address; a '
    'token that starts with sk-; the endpoint\'s host names, with any subdomain or longer name, and every private or '
    'link-local address in any spelling (leading zeros, IPv4-mapped IPv6), shown as `<address removed>`; loopback stays.',
    'Paths: `/workspace` is shown relative to the project; a path after a character that is not a word, such as `<`, '
    '`>`, `=`, `(`, `[`, quote, backtick, colon or space, is shown as `<path removed>`, and so is a path with spaces, '
    'taken to its second slash; `~name/...` is shown as `<path removed>`; a closing tag such as `</div>` and `<br/>` '
    'stay; `and/or`, `a/b` and `1/2` stay. The home directory is shown as `~`, the run directory as `.`.',
    'Not recognised: a credential under a name without a credential word; a name with a colon that is a single lower-case '
    'word (`password: x`); a value that is only digits; a value on the line after its name; an address in another form '
    '(a decimal integer, a host name that the endpoint does not name); a path with more than three spaced words. Control '
    'and invisible characters are shown as escapes such as `\\x1b`.',
    'The run removes the key values it knows from the output it captures, before its final text is written: the agent '
    'text here comes from that cleaned stream. A key shorter than 8 characters is not removed there (key_rules), and this '
    'report cannot know a key value that the run did not write into its record.',
    'Not removed: the rest of the agent text, file names and check names. They are code spans or fenced text, so markup '
    'in them is shown as text, links do not work and nobody is mentioned.',
    'The sealed record does not mark a reviewer, so the report does not identify one by name; the access of each stage '
    'is shown.',
    'A value the record does not hold is shown as `unknown`. Older runs have no change summary, so their counts and '
    'omitted-path counts are unknown; they are not counted as zero.',
    'Cut: a table value after 300 characters, a quoted line after 2000 characters and the agent text after 200 lines, and '
    'the text after 16 MiB. Each cut says how much was left out.',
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
    for key in ('agents', 'checks'):
        rows = result.get(key, [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise LabError(f'The {key} of the run in result.json are not a list of stage records: '
                           f'{lab.printable(str(root))}', 'change-record-invalid',
                           'The sealed result of this run is damaged; report the run and do not use this report.')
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


def name_parts(name: str) -> set:
    """The parts of a name, upper case, split at _ - . and at a change from lower to upper case."""
    spaced = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name)
    return {part.upper() for part in re.split(r'[_.\- ]+', spaced) if part}


# A part that ends with one of these is a credential too, as APIKEY ends with KEY: the words of the list above, not
# the short ones (PAT would match FLAT).
CREDENTIAL_SUFFIXES = tuple(sorted(word for word in CREDENTIAL_WORDS if len(word) >= 4 or word == 'KEY'))


def credential_parts(parts) -> bool:
    return any(part in CREDENTIAL_WORDS or part.endswith(CREDENTIAL_SUFFIXES) for part in parts)


def numeric(value: str) -> bool:
    return re.fullmatch(r'["\']?\d+(?:\.\d+)?["\']?', value) is not None


def credential_assignment(name: str, quoted: bool, sep: str, value: str) -> bool:
    """Whether NAME=value or NAME: value gives a credential: a credential word, and a form that is not prose."""
    parts = name_parts(name)
    if not credential_parts(parts) or name.upper().endswith(EXPANDED_SUFFIXES) or numeric(value):
        return False
    return sep == '=' or quoted or len(parts) > 1 or name.isupper()


def canonical_address(token: str):
    """The IP address that a spelling names (leading zeros, IPv4-mapped IPv6 included); None when it is no address."""
    try:
        if ':' in token:
            address = ipaddress.IPv6Address(token)
            return address.ipv4_mapped or address
        numbers = [int(part) for part in token.split('.')]
        if any(number > 255 for number in numbers):
            return None
        return ipaddress.IPv4Address('.'.join(str(number) for number in numbers))
    except ValueError:
        return None


def endpoint_names(result: dict):
    """The host names and the addresses of the endpoint routes in the sealed result, without the ones that may stay."""
    names, addresses = set(), set()
    for route in (get(result, 'endpoint', 'routes', default={}) or {}).values():
        url = route.get('url') if isinstance(route, dict) else None
        try:
            host = urlsplit(url).hostname if isinstance(url, str) else None
        except ValueError:
            host = None
        if not host or host.lower() in KEPT_HOSTS:
            continue
        address = canonical_address(host)
        if address is None:
            names.add(host.lower())
        elif not address.is_loopback:
            addresses.add(str(address))
    return sorted(names, key=len, reverse=True), addresses


def endpoint_name_patterns(names) -> list:
    # Up to three labels before the name: a subdomain of it, and the name as part of a longer one.
    return [re.compile(r'(?:[\w-]{1,63}\.){0,3}' + re.escape(name), re.IGNORECASE) for name in names]


def agent_text(lab, root: Path, label):
    """(text, bytes left out) of the text an agent stage wrote, read without following a link; None when there is none."""
    if not isinstance(label, str) or label in ('', '.', '..') or '/' in label or '\x00' in label:
        return None
    try:
        with run_changes.Tree(root) as tree, tree.directory((label,)) as fd, \
                run_changes.opened(fd, 'final.txt') as file:
            size = os.fstat(file.fileno()).st_size
            body = file.read(TEXT_LIMIT)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LabError(f'The text of stage {lab.printable(label)} cannot be read: {run_changes.cause(exc)}',
                       'change-record-invalid') from exc
    return body.decode('utf-8', 'backslashreplace'), max(0, size - TEXT_LIMIT)


def _assign(match) -> str:
    if not credential_assignment(match.group('name'), bool(match.group('quote')), match.group('sep'),
                                 match.group('value')):
        return match.group(0)
    return match.string[match.start():match.start('value')] + CREDENTIAL


def _flag(match) -> str:
    if not credential_parts(name_parts(match.group('name'))) or numeric(match.group('value')):
        return match.group(0)
    return match.string[match.start():match.start('value')] + CREDENTIAL


def _workspace(match) -> str:
    parts = [part for part in match.group(1).split('/') if part]
    if any(part in ('.', '..') for part in parts):
        return PATH
    return '/'.join(parts) or '.'


def _path(match) -> str:
    text, start = match.string, match.start()
    if text[start:start + 1] == '/' and start > 0 and text[start - 1] == '<' and TAG.match(text, start):
        return match.group(0)  # a closing tag, such as </div>
    return PATH


class Report:
    def __init__(self, lab, root: Path, result: dict, entries, omitted):
        self.lab, self.root, self.result = lab, root, result
        self.entries, self.omitted = entries, omitted
        self.summary = result.get('changes') if isinstance(result.get('changes'), dict) else None
        self.access = plan_access(lab, root, result)
        self.names, self.addresses = endpoint_names(result)
        self.name_patterns = endpoint_name_patterns(self.names)
        self.homes = sorted({str(Path.home()), os.path.expanduser('~')} - {'', '/'}, key=len, reverse=True)

    def address(self, match) -> str:
        """A private or link-local address, or an address of the endpoint, in any spelling, is removed."""
        address = canonical_address(match.group(0))
        if address is None or address.is_loopback:
            return match.group(0)
        if str(address) in self.addresses or address.is_private or address.is_link_local:
            return ADDRESS
        return match.group(0)

    def scrub(self, text: str) -> str:
        text = URL.sub('<REDACTED>', text)
        text = PEM.sub(CREDENTIAL, text)
        text = AUTHORIZATION.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        text = SCHEME.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        text = ASSIGN.sub(_assign, text)
        text = FLAG.sub(_flag, text)
        text = WORKSPACE.sub(_workspace, text)
        text = text.replace(str(self.root) + '/', '').replace(str(self.root), '.')
        for home in self.homes:
            text = text.replace(home + '/', '~/').replace(home, '~')
        for pattern in self.name_patterns:
            text = pattern.sub(ADDRESS, text)
        text = IPV6.sub(self.address, text)
        text = IPV4.sub(self.address, text)
        text = USER_INFO.sub(CREDENTIAL + '@', text)
        text = KEY_SHAPE.sub(CREDENTIAL, text)
        return PATH_RE.sub(_path, text)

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
        out += self.limits()
        out += self.environment()
        out += ['## What this report leaves out', '']
        out += [f'- {note}' for note in NOTES] + ['']
        return '\n'.join(out) + '\n'

    def outcome(self) -> list[str]:
        result, code = self.result, self.code
        verdict = result.get('verdict') if isinstance(result.get('verdict'), dict) else {}
        interventions = get(result, 'assistance', 'intervention_ids')
        rows = [
            ['Run', code(result.get('run_id'))],
            ['Status', code(result.get('status'))],
            ['Assistance', code(get(result, 'assistance', 'status'))],
            ['Interventions', code(len(interventions) if isinstance(interventions, list) else None)],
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
        out = ['## What the agents wrote', '', SENTENCE_TEXT + ' The sealed record does not mark a reviewer; '
               'the access of each stage is shown. ' + FILTER_SENTENCE, '']
        agents = rows_of(self.result.get('agents'))
        if not agents:
            return out + ['No agent stage is recorded.', '']
        for agent in agents:
            label = agent.get('logs')
            access = self.access.get(agent.get('name')) if self.access is not None else None
            out += [f'### {code(agent.get("name"))}', '', f'Access in the sealed plan: {code(access)}.', '']
            read = agent_text(self.lab, self.root, label)
            if read is None:
                out += ['The log directory of this stage holds no `final.txt`.', '']
                continue
            text, left = read
            if left:
                out += [f'The text was cut at 16 MiB: {left} bytes of it were not read.', '']
            lines = [self.clean(line) for line in text.splitlines()]
            shown = [line[:LINE_LIMIT] + (f' [line cut: {len(line) - LINE_LIMIT} more characters]'
                                          if len(line) > LINE_LIMIT else '') for line in lines[:QUOTE_LINES]]
            out += quote(shown) + ['']
            if len(lines) > QUOTE_LINES:
                out += [f'Only the first {QUOTE_LINES} of the {len(lines)} lines read are quoted; the rest is in '
                        f'{code(f"{label}/final.txt")}.', '']
        return out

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
