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
from input_rules import EXPANDED_SUFFIXES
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
# A quoted value ends at its closing quote, an escaped quote does not end it; an unquoted one at the next space.
VALUE = r'"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?|[^\s"\'\n]+'
# NAME=value, NAME: value, "name": "value", export NAME="value"; the name may be quoted.
# Markup (* _ ` quotes, and ] ) before the separator) between a name and its separator, and (* _ `) between the
# separator and the value, is skipped: **Password:** x, `password`: `x`, "API_KEY"] = "x".
ASSIGN = re.compile(r'(?<![\w.-])(?P<name>[A-Za-z][\w.-]{0,127}(?:[ \t][A-Za-z][\w.-]{0,127})?)(?P<quote>["\']?)'
                    r'(?P<pre>[*_`"\'\])]{0,4})[ \t]*(?P<sep>[:=])(?!>)[ \t]*(?P<post>[*_`]{0,4})[ \t]*'
                    r'(?P<value>' + VALUE + ')')
# A strong name followed by a table bar, an arrow (-> => →): the value after it goes. Only strong names: a weak
# column such as Key keeps its values.
STRONG_TEXT = (r'[\w.-]{0,64}(?:password|passwd|pwd|passphrase|secret|credential|cookie|'
               r'(?:api|access|private|auth|refresh)[ _.-]?(?:key|token))[\w.-]{0,64}')
TABLE = re.compile(r'(?<![\w.-])(?P<name>' + STRONG_TEXT + r')(?P<pre>[*_`"\'\])]{0,4})[ \t]*'
                    r'(?P<sep>\|+|->|=>|\u2192)[ \t]*(?P<post>[*_`]{0,4})[ \t]*(?P<value>(?!\|)' + VALUE + ')', re.IGNORECASE)
# --name value and --name=value.
FLAG = re.compile(r'(?<![\w-])--(?P<name>[A-Za-z][A-Za-z0-9_.-]{0,127})(?P<sep>=|[ \t]+)(?P<value>' + VALUE + ')')
# Known shapes of tokens, wherever they stand. The repository has no list of its own; these are the public prefixes.
KNOWN_SHAPES = tuple(re.compile(pattern) for pattern in (
    r'(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{20,}',
    r'(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}',
    r'(?<![A-Za-z0-9_])glpat-[A-Za-z0-9_-]{20,}',
    r'(?<![A-Za-z0-9_])xox[abeoprs]-[A-Za-z0-9-]{10,}',
    r'(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])',
    r'(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}',
    r'(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{20,}',
    r'(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{36}',
    r'(?<![A-Za-z0-9_])sk_(?:live|test)_[A-Za-z0-9]{8,}',
    r'(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{8,}',
    r'(?<![A-Za-z0-9_-])eyJ[\w-]+\.[\w-]+\.[\w-]+',
))
# curl -u name:value and --user name:value: the value goes.
CURL_USER = re.compile(r'(?<![\w-])(?:-u|--user)(?:=|[ \t]*)(?P<value>"[^"\n]*"?|\'[^\'\n]*\'?|[^\s"\'\n:]*:[^\s"\'\n]*)')
# A cookie name: the rest of the line goes.
COOKIE_LINE = re.compile(r'(?im)(\b[\w.-]{0,64}cookie[\w.-]{0,64}[ \t]*[:=])[^\n]*')
# A strong name with nothing behind its colon: the next non-empty line is its value (YAML).
NEXT_LINE = re.compile(r'(?m)^(?P<head>[^\n]*?[:=][ \t]*)\n(?P<gap>(?:[ \t]*\n)*)(?P<value>[ \t]*\S[^\n]*)')
# A strong name followed by is or was: the value goes when it is quoted or has a digit.
IS_VALUE = re.compile(r'(?<![\w.-])(?P<name>[A-Za-z][\w.-]{0,127}(?:[ \t][A-Za-z][\w.-]{0,127})?)[ \t]+(?:is|was)[ \t]+(?P<value>' + VALUE + ')', re.IGNORECASE)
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
    'The text of an agent is filtered by patterns, and the rules say when a value goes. A value after a strong name '
    '(password, passwd, pwd, passphrase, secret, credential, cookie, or API key, access key, private key, access token, '
    'auth token, refresh token, in any case) goes after = or :, also a number; after is or was it goes when it is quoted '
    'or has a digit. A value after a weak name (key, token, auth, pat) goes after = unless it is a number, and after : '
    'when the name is compound, quoted or upper case, or when the value has 8 or more characters with a digit, or 20 or '
    'more. PASS counts only in a compound name. A cookie line and an Authorization line go to their end; an unquoted '
    'value ends at a space, a quoted one at its closing quote. Known token shapes (GitHub, GitLab, Slack, AWS, Google, '
    'Hugging Face, npm, Stripe, sk- and JWT) go wherever they stand; curl -u and --user values go, with or without a space; '
    'the next line after a strong name with nothing behind its colon goes. A strong name followed by a table bar, `->`, `=>` or \u2192 '
    'takes the value after it; a weak name (a column Key) keeps its values. Markup between a name and its separator, and '
    'between the separator and the value (`**`, `_`, a backtick, quotes), is skipped, and a closing markup character is kept.',
    'Addresses: the endpoint\'s host names, with any subdomain or longer name, and every private or link-local address in '
    'any spelling (leading zeros, IPv4-mapped IPv6), are shown as `<address removed>`; loopback stays. Paths: `/workspace` '
    'is shown relative to the project; an absolute path after a character that is not a word, such as `<`, `>`, `=`, '
    '`(`, `[`, a quote, a backtick, a colon or a space, is shown as `<path removed>`, a path with spaces is taken to its '
    'second slash, and `~name/...` is shown as `<path removed>`; closing tags such as `</div>`, `<br/>`, `and/or`, `a/b` and '
    '`1/2` stay. The home directory is shown as `~`, the run directory as `.`. Web addresses are shown as `<REDACTED>`; '
    'control and invisible characters as escapes such as `\\x1b`.',
    'The run removes the key values it knows from the output it captures, before its final text is written: the agent '
    'text here comes from that cleaned stream. A key shorter than 8 characters is not removed there (key_rules).',
    'Not recognised: a table whose header names a strong word and whose values stand in the rows below (| user | password |); '
    'a call such as setPassword("x"); a flag with the value glued on, such as mysql -pVALUE; a credential under a name without a strong or weak word; a weak name with a colon and a value of '
    'less than 8 characters or without a digit (token: somevalue); a value that is only digits after a weak name; a '
    'quoted value whose closing quote is missing, which runs to the end of the line; an unquoted value with a space, of '
    'which only the first word goes; an address written as one number (3232235777) or in hexadecimal; a name that resolves '
    'to a private address, unless the endpoint names it; a token of a shape not listed; a user name of 64 characters or '
    'more in user information; a path with more than three spaced words.',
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


# The words of the runner's credential list that make a strong name (any value goes after = or :), and the short ones
# that make a weak name. PWD, PASSPHRASE and COOKIE are added for this report. PASS counts only inside a compound name.
STRONG_WORDS = frozenset(('PASSWORD', 'PASSWD', 'PWD', 'PASSPHRASE', 'SECRET', 'SECRETS', 'CREDENTIAL', 'CREDENTIALS',
                          'COOKIE'))
STRONG_SUFFIXES = tuple(sorted(STRONG_WORDS))
# Two words joined by nothing, a space, _, - or ., in any case: API KEY, ACCESS TOKEN and so on.
STRONG_PAIRS = ('apikey', 'accesskey', 'privatekey', 'accesstoken', 'authtoken', 'refreshtoken')
WEAK_WORDS = frozenset(('KEY', 'KEYS', 'TOKEN', 'TOKENS', 'AUTH', 'PAT'))


def name_parts(name: str) -> set:
    """The parts of a name, upper case, split at _ - . spaces and at a change from lower to upper case."""
    spaced = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name)
    return {part.upper() for part in re.split(r'[_.\- ]+', spaced) if part}


def is_strong(name: str) -> bool:
    parts = name_parts(name)
    if parts & STRONG_WORDS or any(part.endswith(STRONG_SUFFIXES) for part in parts):
        return True
    collapsed = re.sub(r'[^a-z]', '', name.lower())
    return any(pair in collapsed for pair in STRONG_PAIRS)


def is_weak(name: str) -> bool:
    parts = name_parts(name)
    return bool(parts & WEAK_WORDS) or ('PASS' in parts and len(parts) > 1)


def credential_name(name: str) -> bool:
    """A name that says its value is a credential. The runner's rule keeps the names of endpoint addresses apart."""
    return not name.upper().endswith(EXPANDED_SUFFIXES) and (is_strong(name) or is_weak(name))


def numeric(value: str) -> bool:
    return re.fullmatch(r'["\']?\d+(?:\.\d+)?["\']?', value) is not None


def credential_assignment(name: str, quoted: bool, sep: str, value: str) -> bool:
    """NAME=value or NAME: value. A strong name always gives a credential; a weak one unless the value is a number."""
    if not credential_name(name):
        return False
    if is_strong(name):
        return True
    if numeric(value.strip('*_`"\'')):
        return False
    if sep == '=':
        return True
    plain = value.strip('*_`"\'')
    compound = bool(re.search(r'[_.\-]|[a-z][A-Z]', name))
    return (quoted or compound or name.isupper() or (len(plain) >= 8 and any(ch.isdigit() for ch in plain))
            or len(plain) >= 20)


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


def _closing(value: str) -> str:
    tail = re.search(r'[*_`]+$', value)
    return tail.group(0) if tail else ''


def _assign(match) -> str:
    if match.group('value').startswith('<credential'):
        return match.group(0)  # already removed by an earlier rule, such as a cookie line
    if not credential_assignment(match.group('name'), bool(match.group('quote')), match.group('sep'),
                                 match.group('value')):
        return match.group(0)
    return match.string[match.start():match.start('value')] + CREDENTIAL + _closing(match.group('value'))


def _table(match) -> str:
    if not credential_name(match.group('name')) or match.group('value').startswith('<credential'):
        return match.group(0)
    return match.string[match.start():match.start('value')] + CREDENTIAL + _closing(match.group('value'))


def _next_line(match) -> str:
    head = match.group('head')
    named = re.search(r'(?P<name>[A-Za-z][\w.-]{0,127}(?:[ \t][A-Za-z][\w.-]{0,127})?)[ \t]*[:=][ \t]*$', head)
    if named is None or not credential_name(named.group('name')) or not is_strong(named.group('name')):
        return match.group(0)
    return head + '\n' + match.group('gap') + CREDENTIAL


def _is_value(match) -> str:
    value = match.group('value')
    if not credential_name(match.group('name')) or not is_strong(match.group('name')):
        return match.group(0)
    if value[:1] in ('"', "'") or any(ch.isdigit() for ch in value):
        return match.string[match.start():match.start('value')] + CREDENTIAL
    return match.group(0)


def _flag(match) -> str:
    name = match.group('name')
    if match.group('value').startswith('<credential'):
        return match.group(0)
    if not credential_name(name) or (not is_strong(name) and numeric(match.group('value'))):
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
        text = COOKIE_LINE.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        text = SCHEME.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        for shape in KNOWN_SHAPES:
            text = shape.sub(CREDENTIAL, text)
        text = CURL_USER.sub(lambda match: match.string[match.start():match.start('value')] + CREDENTIAL, text)
        text = NEXT_LINE.sub(_next_line, text)
        text = TABLE.sub(_table, text)
        text = ASSIGN.sub(_assign, text)
        text = FLAG.sub(_flag, text)
        text = IS_VALUE.sub(_is_value, text)
        text = WORKSPACE.sub(_workspace, text)
        text = text.replace(str(self.root) + '/', '').replace(str(self.root), '.')
        for home in self.homes:
            text = text.replace(home + '/', '~/').replace(home, '~')
        for pattern in self.name_patterns:
            text = pattern.sub(ADDRESS, text)
        text = IPV6.sub(self.address, text)
        text = IPV4.sub(self.address, text)
        text = USER_INFO.sub(CREDENTIAL + '@', text)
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
            # The whole text is filtered at once, so a rule that spans a line break (a YAML value) sees both lines.
            lines = [self.lab.printable(line) for line in self.scrub(text).splitlines()]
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
