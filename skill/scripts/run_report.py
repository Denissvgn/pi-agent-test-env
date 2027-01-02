"""`report`: a Markdown account of one sealed run, for a pull request or for a user.

The report is built from result.json of the run (sealed), from changes.json when the run has one, and from plan.json for
each agent's access, but only when plan.json matches plan_sha256 of the sealed result. It shows the fields that render()
names and nothing else; nothing is recomputed from traces. What the agents wrote in their final text is left out unless
`--agent-text` asks for it, and then it is filtered by patterns (report_filter) and says so.

Every value and every name is written as a Markdown code span, so text from an agent, a file name or a check name is
shown as text: it cannot be a link, an image, a mention or a table break. Names (files, checks, stages, the model) are
shown whole by Filter.name; every other value of the record goes through the full filter. The contract lists each field.
"""
from pathlib import Path
import hashlib
import os
import re
import sys
from urllib.parse import urlsplit

from diagnostics import LabError
from report_filter import Filter, canonical_address
import provenance
import reply_diagnostics
import run_changes

QUOTE_LINES = 200  # Lines of an agent's text that the report quotes; the rest is named by its path.
TEXT_LIMIT = 16 * 1024 * 1024  # An agent's text is read up to this many bytes; the rest is counted and left out.
CELL_LIMIT = 300  # Characters of one value in a table.
LINE_LIMIT = 2000  # Characters of one quoted line.
NOT_APPLICABLE = 'not applicable'
# Hosts that may stay in a report: the loopback names and the one the containers use for the host.
KEPT_HOSTS = frozenset(('localhost', 'host.docker.internal'))
TICKS = re.compile(r'`+')
SENTENCE_TEXT = "Reviewer findings are the reviewer agent's text; they are not parsed into approval."
FILTER_SENTENCE = ("The text of the agents below is filtered by patterns, never understood: read it before you post it.")

# The default report says only what it needs to say about itself; the whole description is in EVALUATION-CONTRACT.md.
NOTES = (
    'Read: result.json, changes.json and plan.json (for each stage\'s access). The text of the agents is not read; traces and '
    'logs never are.',
    'Not shown at all: check commands, environment values, the project and run directory paths, the endpoint address (the '
    'model id is shown).',
    'Names (file, check, stage, model) are shown whole; only key shapes, `NAME=value` credentials, web and private '
    'addresses, this run\'s directories and the server host go. A secret used as a file name stays visible.',
    'A value the record does not hold is shown as `unknown`, never as zero. A table value over 300 characters is cut, with '
    'the number of characters left out.',
)
POINTER = 'The whole description is in `EVALUATION-CONTRACT.md`.'
# Added with --agent-text: how the text of the agents is filtered, and what the filter does not find.
AGENT_TEXT_NOTES = (
    "With `--agent-text` the text of the agents is filtered by patterns, never understood. A credential name is a name with a word such as password, secret, key, token, auth, cookie or session in it; its value goes after `=` or `:` (a weak name such as key or token keeps a number and, after a colon, a short plain word). Also removed: web addresses, private-key blocks, user information in front of an `@`, Authorization and cookie lines, Basic and Bearer values, known token shapes, `curl -u`, `sshpass -p`, `docker login -p` and `mysql -pVALUE`, the endpoint's host names with any subdomain, private addresses, the directories of this run, and absolute paths. A private-key header that is only quoted takes no line of prose behind it, unless that line starts with 8 or more base64 characters with a digit, `+`, `/` or `=` (a path can) or with a key header such as `Comment:` or `Version:`.",
    'Not recognised in that text: a credential under a name without such a word (a PIN, a code, a hash); a value after a space only (`password hunter2`, `passwd x`, `x is y`, a netrc line, `set NAME x`, a prompt), in prose away from its name (`uses x as the password`), below a heading or a code fence, or one per line in a list under a name; a passphrase of several unquoted words (only the first goes) and a value that starts with `;` `&` `,` `}` `)` `]` `|` or `<`; a name and its value as two arguments (`define("K", "v")`, `setdefault`), in XML or HTML, or in a table whose header names the credential; an echoed or encoded value (`echo $KEY`, percent signs, `\\u003d`), a key split over lines or written with look-alike characters, a name of more than 128 characters; the options of other commands and combined short options (`curl -su`); a fallback after a call (`api_key = os.environ.get("K") or "x"`, `?? "x"`, `||= "x"`), a typed `let password: &str = "x"` or `apiKey?: string = "x"`, glued names such as `userpass` or `authkey`, several values in brackets; a Basic or Bearer value of fewer than 8 characters; token shapes that are not listed; an address written as a number, in hexadecimal or in 100.64.0.0/10, a name that resolves to a private address, e-mail addresses, Windows paths and `-I/path` after a letter.',
    'A second pass over the filtered text changes nothing in the forms the tests combine; a contrived mixture can lose more on a second pass.',
    'A quoted line is cut after 2000 characters, the text after 200 lines and after 16 MiB; each cut says how much was left out. The filter runs before every cut.',
)


def register(subparsers):
    report = subparsers.add_parser('report', help='Print a Markdown account of a sealed run')
    report.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    report.add_argument('--results-dir', default=_lab().default_runs_dir(),
                        help='Look up runs here (default: per-user runs directory)')
    report.add_argument('--output', metavar='FILE',
                        help='Write the Markdown to this new file (default: none, print it); an existing file is refused')
    report.add_argument('--agent-text', action='store_true',
                        help='Add what the agents wrote in their final text. It is filtered by patterns and the '
                             'filter does not find everything: read it before you post it')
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
    root, report = render(lab, args)
    markdown = report.markdown()
    if report.wrote_text:
        lab.note(FILTER_SENTENCE)
    if args.output:
        target = write_output(lab, root, args.output, markdown)
        run_changes.write_out(f'Wrote {lab.printable(str(target))}\n'.encode('utf-8', 'backslashreplace'))
        return 0
    run_changes.write_out(markdown.encode('utf-8', 'backslashreplace'))
    return 0


def render(lab, args):
    """The run directory and the report of its sealed record; raises LabError when the record cannot be used."""
    root, result = load(lab, args)
    entries, omitted = recorded_changes(lab, root, result)
    return root, Report(lab, root, result, entries, omitted, bool(getattr(args, 'agent_text', False)))


def load(lab, args):
    root = lab.find_run_dir(args)
    if not root.is_dir():
        raise LabError('No run directory there: pass the directory that the run printed', 'run-not-found')
    if not os.path.lexists(root / 'result.json'):
        raise LabError(f'The run has no sealed result yet: {lab.printable(str(root))}', 'run-not-sealed')
    result = run_changes.read_record(root, 'result.json')
    if not isinstance(result, dict) or result.get('sealed') is not True:
        raise LabError(f'The result of the run is not sealed: {lab.printable(str(root))}', 'run-not-sealed')
    run_changes.require_proof(lab, root, result)
    for key in ('agents', 'checks'):
        rows = result.get(key, [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise LabError(f'The {key} of the run in result.json are not a list of stage records: '
                           f'{lab.printable(str(root))}', 'change-record-invalid',
                           'The sealed result of this run is damaged; report the run and do not use this report.')
        for row in rows:
            for field in ('name', 'logs'):
                if field in row and not isinstance(row[field], str):
                    raise LabError(f'The {field} of a stage in the {key} of the run is not text: '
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
    path = run_changes.output_path(lab, root, name, 'report')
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




def endpoint_names(result: dict):
    """The host names and the addresses of the endpoint routes in the sealed result, without the ones that may stay."""
    names, addresses = set(), set()
    routes = get(result, 'endpoint', 'routes', default={})
    for route in (routes.values() if isinstance(routes, dict) else ()):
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


def image_name(reference):
    """(an image reference without scheme, user information and registry host, the kinds of what was dropped). A registry
    host is a first part that holds a dot, a colon or an @, or is localhost; the repository, tag and digest stay."""
    if not isinstance(reference, str):
        return reference, []
    stripped = re.sub(r'^[A-Za-z][\w+.-]*://', '', reference)
    first, slash, rest = stripped.partition('/')
    if slash and (re.search(r'[.:@]', first) or first == 'localhost'):
        return rest, ['address'] + (['credential'] if '@' in first else [])
    return stripped, ['address'] if stripped != reference else []


def size_text(size: int) -> str:
    return f'{size >> 20} MiB' if size % (1 << 20) == 0 else f'{size} bytes'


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


class Report:
    def __init__(self, lab, root: Path, result: dict, entries, omitted, agent_text=False):
        self.lab, self.root, self.result = lab, root, result
        self.entries, self.omitted = entries, omitted
        self.with_agent_text, self.wrote_text = agent_text, False
        self.summary = result.get('changes') if isinstance(result.get('changes'), dict) else None
        self.access = plan_access(lab, root, result)
        names, addresses = endpoint_names(result)
        homes = sorted({str(Path.home()), os.path.expanduser('~')} - {'', '/'}, key=len, reverse=True)
        self.filter = Filter(names, addresses, [(str(root), '.')] + [(home, '~') for home in homes])

    def cell(self, value, clean) -> str:
        """A value for a table: unknown when absent, a code span of at most CELL_LIMIT characters (a digest of the whole
        stays with a cut one, so that two long names are never the same row)."""
        return 'unknown' if value is None else self.span_of(self.lab.printable(clean(str(value))))

    @staticmethod
    def span_of(text: str) -> str:
        if not text:
            return '(empty)'
        if len(text) <= CELL_LIMIT:
            return span(text)
        digest = hashlib.sha256(text.encode('utf-8', 'backslashreplace')).hexdigest()[:8]
        return f'{span(text[:CELL_LIMIT])} ({len(text) - CELL_LIMIT} more characters cut, sha256 {digest})'

    def code(self, value) -> str:
        """A value of the record that is no name: the full filter."""
        return self.cell(value, self.filter.text)

    def model(self, value) -> str:
        """The model id. vLLM and llama.cpp use the path of the model file as its id: of an absolute path, a ~ path or a
        Windows path only the last part is shown, and the field says so."""
        if isinstance(value, str) and (value.startswith(('/', '~', 'file:')) or re.match(r'[A-Za-z]:[\\/]|\\\\', value)):
            self.filter.removed['path'] += 1
            return self.named(re.split(r'[\\/]+', value.rstrip('/\\'))[-1]) + ' (file name only)'
        return self.named(value)

    def named(self, value) -> str:
        """A file, check or stage name or the model id: shown whole; keys and the places of this run go."""
        return self.cell(value, self.filter.name)

    def markdown(self) -> str:
        result = self.result
        out = [f'# Run report: {self.code(result.get("status", "UNKNOWN"))}, '
               f'exit code {self.code(result.get("exit_code"))}', '']
        for section in (self.outcome, self.stages, self.checks, self.changed_files, self.agents_wrote, self.limits,
                        self.environment):
            out += section()
        removed = self.filter.removed
        count = sum(removed.values())
        detail = ' (' + ', '.join(f'{number} {kind}' for kind, number in sorted(removed.items())) + ')' if count else ''
        out += ['## What this report leaves out', '',
                f'- Removed from what this report shows: {count} passage{"" if count == 1 else "s"}{detail}.']
        out += [f'- {note}' for note in NOTES + (AGENT_TEXT_NOTES if self.with_agent_text else ())] + ['', POINTER, '']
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
        if get(result, 'last_process', 'launch_failure'):
            rows.extend([
                ['Failing phase', code(verdict.get('phase'))],
                ['Failing stage', self.named(verdict.get('stage'))],
                ['Container started', code(get(result, 'last_process', 'started'))],
                ['Cleanup confirmed', code(get(result, 'last_process', 'cleanup_confirmed'))],
                ['Run exit code', code(result.get('exit_code'))],
            ])
        out = ['## Outcome', '', *table(['Field', 'Value'], rows), '']
        for row in reply_diagnostics.findings(result):
            out += [f'- Stage {self.named(row["stage"])}. {reply_diagnostics.explanation(row)} {row["remedy"]}', '']
        return out

    def usage(self) -> dict:
        return {row['stage']: row for row in rows_of(get(self.result, 'usage_summary', 'stages'))
                if isinstance(row.get('stage'), str)}

    def stages(self) -> list[str]:
        code, named = self.code, self.named
        usage = self.usage()
        agents = rows_of(self.result.get('agents'))
        checks = {row.get('logs') for row in rows_of(self.result.get('checks'))}
        labels = {agent.get('logs') for agent in agents}
        rows = []
        for agent in agents:
            stats = usage.get(agent.get('logs'), {})
            access = code(self.access.get(agent.get('name'))) if self.access is not None else 'unknown'
            rows.append([named(agent.get('name')), code(stats.get('kind', 'agent')),
                         self.model(get(self.result, 'endpoint', 'model')), access, code(stats.get('turns')),
                         code(get(stats, 'tokens', 'input')), code(get(stats, 'tokens', 'output')),
                         code(stats.get('wall_seconds')), code(get(agent, 'process', 'exit_code')),
                         code(get(agent, 'process', 'termination_reason')),
                         code('verified' if agent.get('invocation_verified') is True else 'not verified')])
        for label, stats in usage.items():
            if label not in checks and label not in labels:
                rows.append([named(label), code(stats.get('kind')), NOT_APPLICABLE, NOT_APPLICABLE,
                             code(stats.get('turns')), code(get(stats, 'tokens', 'input')),
                             code(get(stats, 'tokens', 'output')), code(stats.get('wall_seconds')), 'unknown',
                             'unknown', NOT_APPLICABLE])
        headers = ['Stage', 'Kind', 'Model', 'Access', 'Turns', 'Input tokens', 'Output tokens', 'Wall seconds',
                   'Exit code', 'Termination', 'Invocation']
        return ['## Stages', '', *table(headers, rows), '',
                'Access is the access the stage had in the sealed plan: `ro` or `rw`. Termination is the reason its '
                'process record gives. A value the record does not hold is shown as unknown.', '']

    def checks(self) -> list[str]:
        code, named = self.code, self.named
        usage = self.usage()
        rows = []
        for check in rows_of(self.result.get('checks')):
            scorer = check.get('scorer') if isinstance(check.get('scorer'), dict) else {}
            status = scorer.get('status')
            outcome = scorer.get('task_status') if status == 'completed' and scorer.get('task_status') else status
            rows.append([named(check.get('name')), code(outcome), code(get(check, 'process', 'exit_code')),
                         code(usage.get(check.get('logs'), {}).get('wall_seconds')),
                         code(get(check, 'process', 'termination_reason')),
                         named(f'{check.get("logs")}/') if isinstance(check.get('logs'), str) else code(None)])
        headers = ['Check', 'Result', 'Exit code', 'Wall seconds', 'Termination', 'Log']
        return ['## Checks', '', *table(headers, rows), '']

    def changed_files(self) -> list[str]:
        code = self.code
        out = ['## Changed files', '']
        if self.entries is None:
            out += ['This run has no change record: changes.json is absent '
                    f'(workspace mode {code(self.result.get("workspace_mode"))}).', '']
            return out
        rows, seen = [], {}
        for entry in self.entries:
            text = self.lab.printable(self.filter.name(str(entry.path)))
            seen[text] = seen.get(text, 0) + 1  # two names that became the same text get a number, so each file has its own row
            rows.append([self.span_of(text if seen[text] == 1 else f'{text} #{seen[text]}'), code(self.label(entry))])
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
        named = self.named
        out = ['## What the agents wrote', '']
        agents = rows_of(self.result.get('agents'))
        if not self.with_agent_text:
            files = ', '.join(named(f'{agent["logs"]}/final.txt') for agent in agents if isinstance(agent.get('logs'), str))
            return out + ["The text of the agents is left out of this report; `--agent-text` adds it."
                          + (f' It is in {files}.' if files else ''), '']
        out += [FILTER_SENTENCE + ' ' + SENTENCE_TEXT + ' The sealed record does not mark a reviewer; the access of each '
                'stage is shown.', '']
        if not agents:
            return out + ['No agent stage is recorded.', '']
        for agent in agents:
            label = agent.get('logs')
            access = self.access.get(agent.get('name')) if self.access is not None else None
            out += [f'### {named(agent.get("name"))}', '', f'Access in the sealed plan: {self.code(access)}.', '']
            read = agent_text(self.lab, self.root, label)
            if read is None:
                out += ['The log directory of this stage holds no `final.txt`.', '']
                continue
            self.wrote_text = True
            text, left = read
            if left:
                out += [f'The text was cut at {size_text(TEXT_LIMIT)}: {left} bytes of it were not read.', '']
            # The whole text is filtered at once, so a rule that spans a line break (a YAML value) sees both lines. What
            # a removal counts as is what is shown: not the lines behind the 200th, not what lies behind a cut line.
            lines = self.filter.marked(text).splitlines()
            shown = []
            for line in lines[:QUOTE_LINES]:
                prefix, total = self.filter.show(line, LINE_LIMIT)
                shown.append(self.lab.printable(prefix) + (f' [line cut: {total - LINE_LIMIT} more characters]'
                                                           if total > LINE_LIMIT else ''))
            out += quote(shown) + ['']
            if len(lines) > QUOTE_LINES:
                out += [f'Only the first {QUOTE_LINES} of the {len(lines)} lines read are quoted; the rest is in '
                        f'{named(f"{label}/final.txt")}.', '']
        return out

    def limits(self) -> list[str]:
        code = self.code
        usage = self.usage()
        rows = []
        for agent in rows_of(self.result.get('agents')):
            effective = get(usage.get(agent.get('logs'), {}), 'limits', 'effective', default={})
            effective = effective if isinstance(effective, dict) else {}
            rows.append([self.named(agent.get('name')), code(effective.get('timeout_seconds')),
                         code(effective.get('max_turns')), code(effective.get('max_total_tokens'))])
        out = ['## Limits and budgets', '', *table(['Stage', 'Timeout seconds', 'Max turns', 'Max tokens'], rows), '']
        measured = get(self.result, 'measurement', 'agent_process_seconds')
        return out + [f'Agent process seconds: {code(measured)}.', '']

    def image(self, reference):
        name, dropped = image_name(reference)
        self.filter.removed.update(dropped)
        return name

    def environment(self) -> list[str]:
        code, named = self.code, self.named
        result = self.result
        rows = [
            ['Pi release', code(get(result, 'release_contract', 'release'))],
            ['Pi version', code(get(result, 'provenance', 'pi_version') or get(result, 'image', 'capabilities', 'pi'))],
            ['Image reference', named(self.image(get(result, 'image', 'reference')))],
            ['Image id', code(get(result, 'image', 'id'))],
            ['Model', self.model(get(result, 'endpoint', 'model'))],
            ['Context window', code(get(result, 'endpoint', 'context_window'))],
            ['Max output tokens', code(get(result, 'endpoint', 'max_tokens'))],
            ['Selected platform', code(get(result, 'host', 'selected_platform'))],
            ['Native platform', code(get(result, 'host', 'native_platform'))],
            ['Network mode', code(get(result, 'network', 'mode'))],
        ]
        return ['## Environment', '', *table(['Field', 'Value'], rows), '']
