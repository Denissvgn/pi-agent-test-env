"""`report`: a Markdown account of one sealed run, for a pull request or for a user.

The report is built from result.json of the run (sealed), from changes.json when the run has one, from the text that
each agent stage wrote, and from plan.json for each agent's access, but only when plan.json matches plan_sha256 of the
sealed result. It shows the fields that render() names and nothing else; nothing is recomputed from traces.

Every value and every name is written as a Markdown code span, so text from an agent, a file name or a check name is
shown as text: it cannot be a link, an image, a mention or a table break. The agent's text is quoted in a fence, which
is literal too. The text is then filtered by patterns, in the order that the comment before FOLD gives; they are
described in NOTES, which the report prints, with the forms that they do not recognise. `--no-agent-text` leaves the
agents' text out altogether.
"""
from functools import lru_cache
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
# What a rule writes in place of a removal is a private-use character while the filter runs and becomes its words at
# the end. The words themselves are then never read as a name or a value, by this pass or by a second one.
CREDENTIAL, PATH, ADDRESS, REDACTED = '\ue000', '\ue001', '\ue002', '\ue003'
SHOWN = {CREDENTIAL: '<credential removed>', PATH: '<path removed>', ADDRESS: '<address removed>', REDACTED: '<REDACTED>'}
PLACEHOLDERS = tuple(SHOWN)
# In a character class that keeps `<` out, the marks stay out as well: the words of a mark begin with `<`.
MARKS = '\ue000-\ue003'
MARKS_TEXT = ''.join(PLACEHOLDERS)
NOT_APPLICABLE = 'not applicable'
# Hosts that may stay in a report: the loopback names and the one the containers use for the host.
KEPT_HOSTS = frozenset(('localhost', 'host.docker.internal'))

# The filter is a sequence of steps. Each step stands where it does for a reason, and the order is part of the rules:
#  0 normalise    one spelling for everything below: line breaks, spaces, ANSI sequences, invisible characters,
#                 full-width ASCII and curly quotes. Every later rule then sees what a reader sees.
#  1 web address  a whole `http(s)://...` goes first; its user information, query keys and host go with it.
#  2 key block    a PEM private key spans lines and is base64: no other rule may cut it into pieces first.
#  3 user info    `user:secret@host` goes BEFORE host names and addresses are replaced. Those rules change the text
#                 behind the `@`, and this one needs to see it unchanged (also without a scheme, also when the host
#                 is the endpoint's own or a private address).
#  4 lines, shapes and command flags: Authorization and cookie lines, Basic/Bearer, known token shapes, curl and
#                 other command options. None of them depends on a name.
#  5 names        every position where a credential name can stand is looked at, whatever stands before it. A rule
#                 that decides a name is not a credential never consumes what follows it.
#  6 places       the project path, the run and home directories, the endpoint's names, addresses. They run after
#                 the credential rules, so a value that is a path or a host is gone with its name, and before the
#                 general path rule, which takes what is left.
#  7 paths        every other absolute path, last.
# A second pass over the output changes nothing for the forms the tests combine: the placeholders are never read as a
# name or a value. A contrived mixture can still lose more, because a place rule (step 6) changes what stands before an
# option that step 4 or 5 has already passed.
FOLD = {code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
FOLD.update({0x3000: ' ', 0x2018: "'", 0x2019: "'", 0x201A: "'", 0x201B: "'", 0x201C: '"', 0x201D: '"', 0x201E: '"',
             0x201F: '"', 0x2236: ':', 0xFE55: ':', 0xA789: ':', 0xFE66: '=', 0xFE69: '$'})
LINE_BREAKS = re.compile('\r\n|[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]')
ANSI = re.compile('\x1b(?:\\[[0-?]*[ -/]*[@-~]|\\][^\x07\x1b]*(?:\x07|\x1b\\\\)?|[@-Z\\\\-_])')
# Control characters and the format characters of Unicode (category Cf); a test compares this list with unicodedata.
INVISIBLE = re.compile('[\ue000-\ue003\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f\u00ad\u0600-\u0605\u0890\u0891\u061c\u06dd'
                       '\u070f\u08e2\u180e'
                       '\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb\U000110bd\U000110cd'
                       '\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0001\U000e0020-\U000e007f]')
ODD_SPACE = re.compile(r'[^\S\n\t ]')
# The runner's own rule for web addresses (diagnostics.failure_text).
URL = re.compile(r'https?://[^\s]+', re.IGNORECASE)
PEM = re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)',
                 re.DOTALL)
# user:secret@host with or without a scheme and with an empty user (redis://:secret@host). The secret may hold an @:
# the last @ of the word before a host character ends it. Bounded, so that the search stays linear.
USER_INFO = re.compile(r'(?<![\w.+-])[^\s/:@<>' + MARKS + r']{0,64}:[^\s/<>' + MARKS + r']{1,128}@(?=[\w.\[-])')
# Everything after the name Authorization to the end of the line, whatever the scheme (a name in quotes too).
AUTHORIZATION = re.compile(r'(?im)(\bauthorization\b["\'`*_]{0,3}[ \t]*[:=])[^\n]*')
# A cookie name: the rest of the line goes.
COOKIE_LINE = re.compile(r'(?im)(\b[\w.-]{0,64}cookie[\w.-]{0,64}["\'`*_]{0,3}[ \t]*[:=])[^\n]*')
# The value after the schemes Basic and Bearer, when it is one token of at least 8 characters.
SCHEME = re.compile(r'(?i)\b(bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}')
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
# curl -u name:value, --user and --proxy-user: the value goes.
CURL_USER = re.compile(r'(?<![\w-])(?:-u|--user|--proxy-user)(?:=|[ \t]*)'
                       r'(?P<value>"[^"\n]*"?|\'[^\'\n]*\'?|[^\s"\'\n:]*:[^\s"\'\n]*)')
# Options that carry a password in a known command: (command, option letter, glued value allowed, separate value allowed).
# `mysql -pVALUE` is a password only when glued; `mysql -p NAME` is a database name.
COMMAND_FLAGS = tuple(
    re.compile(r'(?i)(?<![\w-])(?:' + command + r')\b[^\n]{0,120}?[ \t]-' + letter
               + (r'(?:[ \t]+|(?=\S))' if glued and spaced else r'(?=\S)' if glued else r'[ \t]+'))
    for command, letter, glued, spaced in (
        ('sshpass', 'p', True, True),
        (r'(?:docker|podman|nerdctl|buildah|skopeo|oras|crane|helm)(?:[ \t]+[\w.-]+){0,3}[ \t]+login', 'p', False, True),
        ('redis-cli', 'a', False, True),
        ('mongosh?', 'p', False, True),
        (r'mysql|mysqldump|mysqladmin|mysqlshow|mysqlcheck|mariadb|mariadb-dump', 'p', True, False),
        (r'ldap(?:search|modify|add|delete|compare|passwd)', 'w', False, True),
        (r'unzip|zip', 'P', False, True),
        (r'7z|7za|7zr|rar|unrar', 'p', True, False),
    ))

# smbclient -U user%secret
PERCENT_USER = re.compile(r'(?<![\w-])-U[ \t]*[\w.\\-]{1,64}%')
# The head of an assignment: a name (one or two words), markup, a separator, markup. The value is found after it by
# value_end(). Separators: = : := == (an assignment), and | -> => and the right arrow (a table or a mapping: only
# strong names). Markup (* _ ` quotes, and ] ) before the separator) between a name and its separator, and (* _ `)
# between the separator and the value, is skipped: **Password:** x, `password`: `x`, "API_KEY"] = "x". A name may start
# with underscores and digits (_password, __password__).
NAME = r'\w[\w.-]{0,127}'
# Only a name that holds one of these pieces can be a credential name (see credential_name); asking for it inside the
# pattern keeps the search in the regex engine for the great majority of names that are none.
HINT = r'(?=\w)(?=(?:[\w.-]{0,127}[ \t]{1,8})?[\w.-]{0,127}?(?:(?i:key|token|secret|pass|pw|cred|cookie|auth|jwt|bearer|sess|(?<![A-Za-z])pat(?![A-Za-z]))|(?<=[a-z])Pat(?![a-z])))'
MARK = r'</?[A-Za-z][A-Za-z0-9]{0,11}>'
HEAD = re.compile(r'(?<![\w.-])' + HINT + r'(?P<name>' + NAME + r'(?:[ \t]{1,8}' + NAME + r')?)(?P<quote>(?:\\*["\'])?)'
                  r'(?P<pre>(?:[*_`"\'\])\\]|' + MARK + r'){0,4})[ \t]{0,32}'
                  r'(?P<sep>:=|==|!=|\+=|\?=|=>|->|\u2192|\|+|</(?:t[dh]|dt)>\s{0,8}<(?:t[dh]|dd)>|:|=)[ \t]{0,32}'
                  r'(?P<post>(?:[*_`]|' + MARK + r'){0,4})[ \t]{0,32}')
# --name value and --name=value (a value that starts with - is the next option).
FLAG = re.compile(r'(?<![\w-])--(?P<name>\w[\w.-]{0,127})(?P<sep>=|[ \t]+)(?=[^\s-])')
# A name, then is or was, then the value.
IS_HEAD = re.compile(r'(?i)(?<![\w.-])' + HINT + r'(?P<name>' + NAME + r'(?:[ \t]{1,8}' + NAME
                     + r')?)[ \t]{1,8}(?:is|was|to|as|equals)[ \t]{1,8}')
# [sudo] password for bob: V
PROMPT_HEAD = re.compile(r'(?i)(?<![\w.-])(?:password|passphrase|passcode)s?[ \t]+(?:for|of)[ \t]+[^\s:=]{1,64}[ \t]*:[ \t]*')
# set NAME V, config set NAME V, heroku config:set NAME V, git config user.password V
SET_HEAD = re.compile(r'(?i)(?<![\w.-])(?:set|setenv|config|add|put)[ \t]+(?:(?:--?[\w-]+|[\w.-]+:set|set)[ \t]+){0,3}'
                      r'(?P<name>[\w./:@-]{1,128})[ \t]+(?=[^\s-])')
# passwd V, password V, pwd V: the word, a space, the value (login bob password V in a netrc line too).
SPACE_HEAD = re.compile(r'(?i)(?<![\w./-])' + HINT + r'(?P<name>' + NAME + r')[ \t]{1,8}(?=[^\s=:|-])')
LOGIN_BEFORE = re.compile(r'(?i)\b(?:login|user|username|uname)[ \t]+\S+[ \t]+$')
NETRC_HEAD = re.compile(r'(?im)^[ \t]*(?:machine|default|login)\b[^\n]*\n[ \t]*password[ \t]+')
# <password>V</password>: a tag whose name is a credential name.
TAGGED = re.compile(r'<(?P<name>[\w.:-]{1,64})(?:[ \t][^<>\n]{0,200})?>(?P<value>[^<\n]{1,512})</(?P=name)[ \t]*>')
# A strong name with nothing behind its colon: the next non-empty line is its value (YAML).
NEXT_LINE = re.compile(r'(?m)^(?P<head>[^\n]*?[:=][ \t]*(?:[|>][+-]?[ \t]*)?)\n(?P<gap>(?:[ \t]*\n)*)(?P<value>[ \t]*\S[^\n]*)')
# A name and its value as two pairs: name: DB_PASSWORD, value: V (Kubernetes, JSON lists, key="x" value="y").
NAME_VALUE = re.compile(r'(?i)(?<![\w.-])["\']?(?:name|key|variable|var|env|setting|property|param|parameter|field|header|id)'
                        r'["\']?[ \t]{0,8}[:=][ \t]{0,8}["\']?(?P<cred>[\w.-]{1,128})["\']?[\s,;/>]{0,40}'
                        r'["\']?(?:value|val)["\']?[ \t]{0,8}[:=][ \t]{0,8}')
# The value of an assignment ends at: its closing quote (an escaped quote does not end it; a missing closing quote:
# the end of the line); or, when unquoted, at a space, at a `<`, or at one of ; & , } ) ] | that is followed by a
# space, a quote, a bracket, a dot, another such character, the end, or another name=value pair. A ; & , } ) ] | that
# is followed by anything else belongs to the value (a password may hold them): password=ab;cd goes whole.
QUOTED = re.compile(r'"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?')
ESCAPED = re.compile(r'\\+(["\'])(?:(?!\1)[^\n])*(?:\1|(?=\n)|\Z)')
ORDINARY = re.compile(r'(?:\\[^\n]|[^\s<;&,})\]|\\' + MARKS + r'])*')
NO_CONTINUE = frozenset('"\'`;&,})]|.:<>()' + MARKS_TEXT)
PAIR = re.compile(r'[\w.-]{1,128}[ \t]{0,4}(?::=|==?|:)')
# The project inside a container is /workspace; a path there is shown relative to the project.
WORKSPACE = re.compile(r'(?<![\w~.<>/-])/workspace((?:/[^\s\'"`<>|()\[\]{},;' + MARKS + r']*)?)(?![\w.-])')
# Addresses: a dotted quad (leading zeros allowed) and a colon-separated IPv6 literal (with a dotted tail allowed). A
# full stop or a colon that ends a sentence is not part of the address.
IPV4 = re.compile(r'(?<!\w)(?<!\w\.)\d{1,3}(?:\.\d{1,3}){3}(?!\w|\.\w)')
IPV6 = re.compile(r'(?<![\w.])(?=[0-9A-Fa-f]{0,4}[:.])[0-9A-Fa-f:.]{2,45}(?!\w)')
# Paths: a slash that does not follow a word, so `and/or`, `a/b` and `1/2` stay. A path with up to three spaced words
# is taken whole when a second slash comes after the spaces. The bounds keep the search linear.
PATH_CHARS = r"[^\s'\"`<>|()\[\]{},;" + MARKS + ']'
PATH_RE = re.compile(r'(?<![\w~./])(?:/' + PATH_CHARS + r'{1,200}(?: +' + PATH_CHARS + r'{1,200}){0,3}/' + PATH_CHARS
                     + r'{0,200}|/' + PATH_CHARS + r'+|~[A-Za-z_][\w.-]{0,63}/' + PATH_CHARS + '*)')
# A closing tag such as </div>: its slash after `<` is not a path.
TAG = re.compile(r'/[A-Za-z][\w:.-]*[ \t]*>')
TICKS = re.compile(r'`+')
SENTENCE_TEXT = "Reviewer findings are the reviewer agent's text; they are not parsed into approval."
FILTER_SENTENCE = 'The text below is filtered by patterns; read it before you post it.'
OMITTED_SENTENCE = 'The text of the agents is left out of this report (--no-agent-text).'
LEFT_OUT_NOTE = ('--no-agent-text: nothing the agents wrote in their final text is read or shown. Stage names, check '
                 'names and file names are still shown, and they are filtered like all other text.')

NOTES = (
    'Read: result.json of the run (sealed), changes.json, the text each agent stage wrote, and plan.json for each '
    'agent\'s access, but only when plan.json matches plan_sha256 of the sealed result. No trace, log or endpoint file '
    'is read.',
    'Not shown at all: the check commands, environment values, the project path and the run directory path. The model '
    'server is shown by its model id only.',
    'The text of an agent is filtered by patterns, never understood. Order of the steps: line breaks, spaces, escape '
    'sequences, invisible characters, full-width ASCII and curly quotes are made plain first (so what is shown can lose '
    'colour codes and zero-width characters); web addresses; private-key blocks; user information (a name, a colon, a '
    'secret and an `@`, with or without a scheme; before host names and addresses are replaced, so the host behind the '
    '`@` is still readable to the rule); Authorization and cookie lines, Basic and Bearer values, known token shapes, '
    'command options; names and values; places; and last every other absolute path. Filtering the output again changes '
    'nothing in every form and neighbour that the tests combine; a contrived mixture (an address glued to the front of '
    'an option) can lose more on a second pass.',
    'Names: every position where a credential name can stand is looked at, whatever stands before it (`Error: '
    'password=x`, `user=bob&password=x`, a label, a brace, a table cell). A name counts when one of its parts, split at '
    'underscore, dash, dot, space and case changes, is a credential word: password, passwd, pwd, pw, passphrase, secret, '
    'credential, creds, cookie, secretkey, privatekey, apikey, accesskey, API key, access token, auth token, refresh '
    'token (strong: any value goes after `=`, `:`, `:=`, `==`; also a number; a leading underscore or digits do not hide '
    'it), or key, token, auth, pat, jwt, bearer, session, sessionid (weak: the value goes after `=` unless it is a '
    'number, and after `:` when the name is compound, quoted or upper case, or the value has 8 or more characters with '
    'a digit, or 20 or more). A bare PASS is a status: `PASS=x` goes unless x is a number, a status word or looks like a '
    'test name (it holds test, ends in .py or holds ::); `PASS: x` goes only when x looks like a secret. Names that end '
    'in _BASE_URL, _HOST, _PORT or _MODEL are not credentials (the runner\'s rule).',
    'Values: a quoted value goes up to its closing quote (an escaped quote does not end it; a missing closing quote runs '
    'to the end of the line); an unquoted value goes up to the next space or `<`, or to one of `;` `&` `,` `}` `)` `]` '
    '`|` when a space, a quote, a bracket, a dot, another such character, the end or the next `name=` follows it (so a '
    'password such as `ab;cd` goes whole and `password=x;user=bob` keeps `user=bob`); a value that opens a bracket goes '
    'to its closer (`os.getenv("K", "x")`); a closing quote that the line opened stays. Forms: `NAME=x`, `NAME: x`, '
    '`NAME := x`, `NAME == x`, `"name": "x"` (also escaped inside another string), `--name x`, `--name=x`, `export '
    'NAME="x"`, markup or an HTML tag around the name, the separator or the value; `x is y`, `was`, `to`, `as` and '
    '`equals` (after a strong name when y is quoted or has a digit, after a weak name when y is quoted or looks like a '
    'secret); `password y`, `passwd y` and a weak name followed by a space (after a strong name when y is quoted, has a '
    'digit or a symbol, or follows login or user in a netrc line; after a weak name when y is quoted or looks like a '
    'secret); `password for NAME: y`; `set NAME y` and `config set NAME y`; a tag `password` with its text; a pair '
    '`name: DB_PASSWORD` followed by `value: y`; a strong name followed by a table bar, `->`, `=>`, an arrow or a table '
    'cell (a column named Key keeps its values); the next line after a name with nothing behind its colon, also behind '
    '`|` or `>` (YAML), for a weak name only when that line looks like a secret.',
    'Lines and shapes: an Authorization line and a cookie line go to their end; the value after Basic or Bearer goes when '
    'it has 8 or more characters; known token shapes (GitHub, GitLab, Slack, AWS, Google, Hugging Face, npm, Stripe, sk- '
    'and JWT) go wherever they stand; the values of `curl -u`, `--user` and `--proxy-user` go, with or without a space; '
    '`sshpass -p`, `docker`, `podman`, `nerdctl`, `buildah`, `skopeo`, `oras`, `crane` and `helm` `login -p`, `redis-cli '
    '-a`, `mongosh -p`, `ldap* -w`, `unzip -P`, a glued `mysql -pVALUE` or `7z -pVALUE` and `smbclient -U user%value` go.',
    'Addresses: the endpoint\'s host names, with any number of labels before them and the word characters glued to '
    'them, and every private or link-local address in any spelling (leading zeros, IPv4-mapped IPv6, a full stop or a '
    'colon behind it), are shown as `<address removed>`; loopback stays. Paths: `/workspace` is shown relative to the '
    'project; an absolute path after a character that is not a word, such as `<`, `>`, `=`, `(`, `[`, a quote, a '
    'backtick, a colon or a space, is shown as `<path removed>`, a path with spaces is taken to its second slash, and '
    '`~name/...` is shown as `<path removed>`; closing tags such as `</div>`, `<br/>`, `and/or`, `a/b` and `1/2` stay. '
    'The home directory is shown as `~`, the run directory as `.`. Web addresses are shown as `<REDACTED>`; other '
    'control characters as escapes such as `\\x07`.',
    'The run removes the key values it knows from the output it captures, before its final text is written: the agent '
    'text here comes from that cleaned stream. A key shorter than 8 characters is not removed there (key_rules).',
    'Not recognised, so it can still be shown: a credential under a name without a credential word (a PIN, a code, a '
    'hash); a weak name with a colon and a value of less than 8 characters or without a digit (`token: somevalue`), or '
    'a value that is only digits after a weak name; `password hunter` (a plain word after the word password, and `user '
    'bob pass x`); a passphrase of several words without quotes (only the first word goes); a table whose header names '
    'a credential and whose values stand in the rows below; a call such as `setPassword("x")`; an option of another '
    'command than the ones listed; a value that starts with one of `;` `&` `,` `}` `)` `]` `|` `<`; a key that is '
    'encoded, split over two lines or written with look-alike characters; a name of more than 128 characters; a Basic or '
    'Bearer value shorter than 8 characters; a token of a shape not listed; a user name of 64 characters or more or a '
    'password of 128 or more in user information; an address written as one number or in hexadecimal; the range '
    '100.64.0.0/10; a name that resolves to a private address, unless the endpoint names it; host names of other web '
    'addresses than http and https; e-mail addresses; a Windows path; a path with more than three spaced words, or a '
    'path with spaces next to another path.',
    'Not removed: the rest of the agent text, file names and check names are filtered by the same rules, nothing more. '
    'They are code spans or fenced text, so markup in them is shown as text, links do not work and nobody is mentioned.',
    'The sealed record does not mark a reviewer, so the report does not identify one by name; the access of each stage '
    'is shown.',
    'A value the record does not hold is shown as `unknown`. Older runs have no change summary, so their counts and '
    'omitted-path counts are unknown; they are not counted as zero.',
    'Cut: a table value after 300 characters, a quoted line after 2000 characters and the agent text after 200 lines, and '
    'the text after 16 MiB. Each cut says how much was left out. The filter runs before every cut.',
)

def register(subparsers):
    report = subparsers.add_parser('report', help='Print a Markdown account of a sealed run')
    report.add_argument('--run', help='Select this run directory (default: latest run in --results-dir)')
    report.add_argument('--results-dir', default=_lab().default_runs_dir(),
                        help='Look up runs here (default: per-user runs directory)')
    report.add_argument('--output', metavar='FILE',
                        help='Write the Markdown to this new file (default: none, print it); an existing file is refused')
    report.add_argument('--no-agent-text', action='store_true',
                        help='Leave out everything the agents wrote in their final text (names of files and checks '
                             'stay, filtered); for a report that is posted without being read')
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
    return root, Report(lab, root, result, entries, omitted, not getattr(args, 'no_agent_text', False)).markdown()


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
# that make a weak name. PWD, PW, CREDS, PASSPHRASE and COOKIE are added for this report, and so are the words that
# input_rules does not know yet (SECRETKEY, PRIVATEKEY, APIKEY, JWT, BEARER, SESSION). A bare PASS is weak: it is
# often a test status.
STRONG_WORDS = frozenset(('PASSWORD', 'PASSWD', 'PWD', 'PW', 'PASSPHRASE', 'SECRET', 'SECRETS', 'CREDENTIAL', 'CREDENTIALS',
                          'CREDS', 'COOKIE', 'SECRETKEY', 'PRIVATEKEY', 'APIKEY', 'ACCESSKEY', 'SESSIONKEY'))
STRONG_SUFFIXES = tuple(sorted(STRONG_WORDS - {'PW'}))
# Two words joined by nothing, a space, _, - or ., in any case: API KEY, ACCESS TOKEN and so on.
STRONG_PAIRS = ('apikey', 'accesskey', 'privatekey', 'accesstoken', 'authtoken', 'refreshtoken', 'secretkey',
                'sessionkey', 'signingkey')
WEAK_WORDS = frozenset(('KEY', 'KEYS', 'TOKEN', 'TOKENS', 'AUTH', 'PAT', 'JWT', 'BEARER', 'SESSION'))
WEAK_SUFFIXES = ('SESSIONID', 'SESSID')
# A value that says a test or a status, not a secret: PASS=ok, PASS=12/12, PASS=test_widget.
STATUS_LIKE = re.compile(r'(?i)\d[\d/%.,]*|pass(?:ed)?|fail(?:ed|ure|s)?|ok(?:ay)?|true|false|yes|no|none|null|skip(?:ped)?'
                         r'|error|success|\w*test\w*|[\w./-]*\.py(?:::\w+)*|[\w./-]*::[\w:]+')


def name_parts(name: str) -> set:
    """The parts of a name, upper case, split at _ - . spaces and at a change from lower to upper case."""
    spaced = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name)
    return {part.upper() for part in re.split(r'[\s_.\-]+', spaced) if part}


@lru_cache(maxsize=4096)
def is_strong(name: str) -> bool:
    parts = {part.rstrip('0123456789') or part for part in name_parts(name)}
    if parts & STRONG_WORDS or any(part.endswith(STRONG_SUFFIXES) for part in parts):
        return True
    collapsed = re.sub(r'[^a-z]', '', name.lower())
    return any(pair in collapsed for pair in STRONG_PAIRS)


@lru_cache(maxsize=4096)
def bare_pass(name: str) -> bool:
    return name_parts(name) == {'PASS'}


@lru_cache(maxsize=4096)
def is_weak(name: str) -> bool:
    parts = {part.rstrip('0123456789') or part for part in name_parts(name)}
    return bool(parts & WEAK_WORDS) or 'PASS' in parts or any(part.endswith(WEAK_SUFFIXES) for part in parts)


@lru_cache(maxsize=4096)
def credential_name(name: str) -> bool:
    """A name that says its value is a credential. The runner's rule keeps the names of endpoint addresses apart."""
    return not name.upper().endswith(EXPANDED_SUFFIXES) and (is_strong(name) or is_weak(name))


def numeric(value: str) -> bool:
    return re.fullmatch(r'["\']?\d+(?:\.\d+)?["\']?', value) is not None


def secret_like(plain: str) -> bool:
    return (len(plain) >= 8 and any(ch.isdigit() for ch in plain)) or len(plain) >= 20


def credential_assignment(name: str, quoted: bool, sep: str, value: str) -> bool:
    """NAME=value or NAME: value. A strong name always gives a credential; a weak one unless the value is a number.
    A table bar or an arrow after a name counts for strong names only (a column Key keeps its values).
    A bare PASS is a status: PASS=V goes unless V is a number, a status word or looks like a test name, and PASS: V
    goes only when V looks like a secret and not like a test name."""
    if not credential_name(name):
        return False
    strong = is_strong(name)
    if sep not in (':', '=', ':=', '==', '!=', '+=', '?='):
        return strong
    if strong:
        return True
    plain = value.strip('*_`"\'')
    if bare_pass(name):
        if STATUS_LIKE.fullmatch(plain):
            return False
        return sep != ':' or secret_like(plain)
    if numeric(plain):
        return False
    if sep != ':':
        return True
    compound = bool(re.search(r'[_.\-]|[a-z][A-Z]', name))
    return quoted or compound or name.isupper() or secret_like(plain)


@lru_cache(maxsize=4096)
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


def endpoint_name_pattern(names):
    """One pattern for the bare names; the labels before a name (any number) and the rest of its label go with it."""
    return re.compile('|'.join(re.escape(name) for name in names), re.IGNORECASE) if names else None


def remove_names(pattern, text: str) -> str:
    """Every endpoint name, with any number of labels before it and the word characters glued to it, is removed."""
    if pattern is None:
        return text
    out, last = [], 0
    for match in pattern.finditer(text):
        start, end = match.span()
        if start < last:
            continue
        while start > last and (text[start - 1].isalnum() or text[start - 1] in '_-'):
            start -= 1
        while start - 1 > last and text[start - 1] == '.' and (text[start - 2].isalnum() or text[start - 2] in '_-'):
            start -= 1
            while start > last and (text[start - 1].isalnum() or text[start - 1] in '_-'):
                start -= 1
        while end < len(text) and (text[end].isalnum() or text[end] in '_-'):
            end += 1
        out += [text[last:start], ADDRESS]
        last = end
    return ''.join(out) + text[last:]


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


def normalise(text: str) -> str:
    """Step 0: one spelling. Line breaks are \\n, odd spaces are spaces, ANSI sequences and invisible characters are
    dropped, full-width ASCII and curly quotes are plain ASCII."""
    text = LINE_BREAKS.sub('\n', text)
    text = ANSI.sub('', text)
    text = INVISIBLE.sub('', text)
    return ODD_SPACE.sub(' ', text.translate(FOLD))


def value_end(text: str, start: int) -> int:
    """Where the value that begins at `start` ends (see the comment at QUOTED); `start` itself when there is none."""
    if start >= len(text):
        return start
    first = text[start]
    if first in '"\'':
        return QUOTED.match(text, start).end()
    if first == '\\':
        match = ESCAPED.match(text, start)
        if match:
            return match.end()
    if first in ';&,})]|':
        return start
    if first in '([{':
        depth, limit = 0, min(len(text), start + 4096)
        for index in range(start, limit):
            char = text[index]
            if char == '\n':
                return index
            depth += (char in '([{') - (char in ')]}')
            if depth == 0:
                return index + 1
        return limit
    # The scan stops at the first space, `<` or soft character; only a soft character needs a decision. It never reads
    # beyond the value, so a long run of `password=a;` costs one step for each.
    position, size = start, len(text)
    while True:
        position = ORDINARY.match(text, position).end()
        if position >= size or text[position].isspace() or text[position] in '<' + MARKS_TEXT:
            stop = position
            break
        after = position + 1
        following = text[after] if after < size else ''
        if not following or following.isspace() or following in NO_CONTINUE or PAIR.match(text, after):
            stop = position
            break
        position = after
    # A bracket that the value opens and does not close (`os.getenv("K", "x")` cut at the comma): go on to its closer.
    value = text[start:stop]
    depth = sum(value.count(char) for char in '([{') - sum(value.count(char) for char in ')]}')
    if depth > 0:
        limit = min(len(text), stop + 4096)
        for index in range(stop, limit):
            char = text[index]
            if char == '\n':
                return index
            depth += (char in '([{') - (char in ')]}')
            if depth <= 0:
                return index + 1
        return limit
    return stop


def _line_start(text: str, position: int, window: int) -> int:
    """Where the line of `position` begins, looking back at most `window` characters (keeps the filter linear)."""
    low = max(0, position - window)
    return text.rfind('\n', low, position) + 1 or low


def _closing(value: str) -> str:
    tail = re.search(r'[*_`]+$', value)
    return tail.group(0) if tail else ''


def remove_values(text: str, head, wanted=None, accept=None) -> str:
    """Replace the value after every match of `head` (the match ends where the value begins).

    `wanted(match)` is asked before the value is read, `accept(match, value)` after. A head that is refused consumes
    nothing but itself: the scan goes on right behind it, so a name that is no credential never hides the one that
    stands behind it. Markup that a head opened (group `post`) is closed again behind the placeholder."""
    out, last, position = [], 0, 0
    while True:
        match = head.search(text, position)
        if match is None:
            break
        start = match.end()
        # A refused head is passed up to its separator only: markup behind it may be the start of the next name.
        position = match.end('sep') if 'sep' in head.groupindex else start
        if wanted is not None and not wanted(match):
            continue
        end = value_end(text, start)
        value = text[start:end]
        if not value or value.startswith(PLACEHOLDERS) or (accept is not None and not accept(match, value)):
            continue
        closing = _closing(value) if 'post' in head.groupindex and match.group('post') else ''
        if not closing and value[-1] in '"\'' and value[0] not in '"\'':
            # `echo "password=x"`: the quote that the line opened is not part of the value; keep it.
            if text.count(value[-1], _line_start(text, start, 4096), start) % 2 == 1:
                closing = value[-1]
        out += [text[last:start], CREDENTIAL + closing]
        last = position = end
    return ''.join(out) + text[last:] if out else text


def _named(match) -> bool:
    return credential_name(match.group('name'))


def _assignment(match, value) -> bool:
    return credential_assignment(match.group('name'), bool(match.group('quote')), match.group('sep'), value)


def _flag_wanted(match) -> bool:
    return credential_name(match.group('name'))


def _flag_accept(match, value) -> bool:
    return is_strong(match.group('name')) or not numeric(value)


def _is_accept(match, value) -> bool:
    """After `is`, `to`, `as`: a quoted value, or one with a digit (a strong name), or one that looks like a secret."""
    if value[:1] in ('"', "'"):
        return True
    return any(ch.isdigit() for ch in value) if is_strong(match.group('name')) else secret_like(value.strip('.,;:!?'))


def _space_accept(match, value) -> bool:
    if re.match(r'[=:|]|->', value):
        return False  # a separator, not a value: the assignment rules have seen it
    plain = value.strip('*_`"\'')
    line = _line_start(match.string, match.start(), 200)
    if not is_strong(match.group('name')):
        return value[:1] in ('"', "'") or secret_like(plain.strip('.,;:!?'))
    return (value[:1] in ('"', "'") or any(ch.isdigit() for ch in plain) or re.search(r'[@#$%^&*+=~!/\\]', plain) is not None
            or LOGIN_BEFORE.search(match.string[line:match.start()]) is not None)


def _next_line(match) -> str:
    head = match.group('head')
    named = re.search(r'(?P<name>\w[\w.-]{0,127}(?:[ \t]{1,8}\w[\w.-]{0,127})?)["\'`*_\])]{0,4}[ \t]*(?::=|==|[:=])[ \t]*'
                      r'(?:[|>][+-]?[ \t]*)?$', head)
    if named is None or not credential_name(named.group('name')):
        return match.group(0)
    if not is_strong(named.group('name')) and not secret_like(match.group('value').strip().strip('*_`"\'')):
        return match.group(0)
    if match.group('value').strip().startswith(PLACEHOLDERS):
        return match.group(0)
    return head + '\n' + match.group('gap') + CREDENTIAL


def _name_value(text: str) -> str:
    """name: DB_PASSWORD followed by value: V. Runs before the names, which would turn the name into a placeholder."""
    return remove_values(text, NAME_VALUE, lambda match: credential_name(match.group('cred')),
                         lambda match, value: credential_assignment(match.group('cred'), False, '=', value))


def _tagged(match) -> str:
    if (not credential_name(match.group('name')) or match.group('value').startswith(PLACEHOLDERS)
            or not credential_assignment(match.group('name'), False, '=', match.group('value').strip())):
        return match.group(0)
    return match.string[match.start():match.start('value')] + CREDENTIAL + match.string[match.end('value'):match.end()]


def _workspace(match) -> str:
    parts = [part for part in match.group(1).split('/') if part]
    if any(part in ('.', '..') for part in parts):
        return PATH
    return '/'.join(parts) or '.'


def _path(match) -> str:
    text, start = match.string, match.start()
    if text[start:start + 1] == '/' and start > 0 and text[start - 1] == '<' and TAG.match(text, start):
        return match.group(0)  # a closing tag, such as </div>
    token = match.group(0)
    if token.startswith('//') and start > 0 and text[start - 1] == ':':
        # scheme://host/path: the host is not a path; what follows the host is.
        slash = token.find('/', 2)
        return token if slash < 0 else token[:slash] + PATH
    return PATH


class Report:
    def __init__(self, lab, root: Path, result: dict, entries, omitted, agent_text=True):
        self.lab, self.root, self.result = lab, root, result
        self.entries, self.omitted = entries, omitted
        self.with_agent_text = agent_text
        self.summary = result.get('changes') if isinstance(result.get('changes'), dict) else None
        self.access = plan_access(lab, root, result)
        self.names, self.addresses = endpoint_names(result)
        self.name_pattern = endpoint_name_pattern(self.names)
        self.homes = sorted({str(Path.home()), os.path.expanduser('~')} - {'', '/'}, key=len, reverse=True)

    def address(self, match) -> str:
        """A private or link-local address, or an address of the endpoint, in any spelling, is removed."""
        token = match.group(0)
        for candidate in dict.fromkeys((token, token.rstrip(':.'))):
            address = canonical_address(candidate) if candidate else None
            if address is None or address.is_loopback or address.is_unspecified:
                continue
            if str(address) in self.addresses or address.is_private or address.is_link_local:
                return ADDRESS + token[len(candidate):]
        return token

    def scrub(self, text: str) -> str:
        text = normalise(text)
        for mark, words in SHOWN.items():
            text = text.replace(words, mark)
        text = URL.sub(REDACTED, text)
        text = PEM.sub(CREDENTIAL, text)
        if '@' in text:
            text = USER_INFO.sub(CREDENTIAL + '@', text)
        text = AUTHORIZATION.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        text = COOKIE_LINE.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        text = SCHEME.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        for shape in KNOWN_SHAPES:
            text = shape.sub(CREDENTIAL, text)
        text = CURL_USER.sub(lambda match: match.string[match.start():match.start('value')] + CREDENTIAL, text)
        for flags in COMMAND_FLAGS:
            text = remove_values(text, flags)
        text = remove_values(text, PERCENT_USER)
        text = _name_value(text)
        text = TAGGED.sub(_tagged, text)
        text = NEXT_LINE.sub(_next_line, text)
        text = remove_values(text, HEAD, _named, _assignment)
        text = remove_values(text, FLAG, _flag_wanted, _flag_accept)
        text = remove_values(text, IS_HEAD, _named, _is_accept)
        text = remove_values(text, SPACE_HEAD, _named, _space_accept)
        text = remove_values(text, PROMPT_HEAD)
        text = remove_values(text, SET_HEAD, _flag_wanted, _flag_accept)
        text = remove_values(text, NETRC_HEAD)
        text = WORKSPACE.sub(_workspace, text)
        text = text.replace(str(self.root) + '/', '').replace(str(self.root), '.')
        for home in self.homes:
            text = text.replace(home + '/', '~/').replace(home, '~')
        text = remove_names(self.name_pattern, text)
        text = IPV6.sub(self.address, text)
        text = IPV4.sub(self.address, text)
        return PATH_RE.sub(_path, text).translate(str.maketrans(SHOWN))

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
        out += [f'- {note}' for note in NOTES]
        if not self.with_agent_text:
            out.append('- ' + LEFT_OUT_NOTE)
        out += ['']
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
        return {row['stage']: row for row in rows_of(get(self.result, 'usage_summary', 'stages'))
                if isinstance(row.get('stage'), str)}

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
        if not self.with_agent_text:
            return ['## What the agents wrote', '', OMITTED_SENTENCE, '']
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
            effective = effective if isinstance(effective, dict) else {}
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
