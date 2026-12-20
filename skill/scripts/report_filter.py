"""The filter of `report`: patterns that take credentials, addresses and paths out of text, best effort.

It never understands text. `Filter.text` is for text of an agent and for values of the record; `Filter.name` is for
names that stay readable (file, check and stage names, the model id): only keys and the places of this run go from them.
The steps of `Filter.text`, in this order, and why:
  0 normalise   line breaks, odd spaces, ANSI sequences, invisible characters, full-width ASCII and curly quotes are made
                plain, so that every later rule sees what a reader sees.
  1 web address a whole http(s) address goes first; its user information, query keys and host go with it.
  2 key block   a private key (header, base64 lines, end) goes whole before another rule cuts it into pieces.
  3 user info   name:secret@host goes BEFORE host names and addresses are replaced; those rules change the text behind
                the @, and this one needs it unchanged.
  4 shapes      Authorization and cookie lines, Basic/Bearer, known token shapes, curl -u and -p options: no name needed.
  5 names       every position where a credential name can stand is looked at, whatever stands in front of it. A name
                that is no credential never consumes what follows it.
  6 places      this run's directories, the endpoint's host names, private addresses; then every absolute path.
A removal is a private-use mark while the steps run and becomes its words at the end, so words already there are never
read as a name or a value, and the marks are counted. A second pass changes nothing in the forms the tests combine."""
from collections import Counter
from functools import lru_cache
import ipaddress
import re

from input_rules import EXPANDED_SUFFIXES

CREDENTIAL, PATH, ADDRESS, REDACTED = '\ue000', '\ue001', '\ue002', '\ue003'
SHOWN = {CREDENTIAL: '<credential removed>', PATH: '<path removed>', ADDRESS: '<address removed>', REDACTED: '<REDACTED>'}
KINDS = {CREDENTIAL: 'credential', PATH: 'path', ADDRESS: 'address', REDACTED: 'web address'}
MARKS = '\ue000-\ue003'  # kept out of the character classes that keep < out: the words of a mark begin with <
TEXT_MARKS = ''.join(SHOWN)

# Step 0.
FOLD = {code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
FOLD.update({0x3000: ' ', 0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'})
LINE_BREAKS = re.compile('\r\n|[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]')
ANSI = re.compile('\x1b(?:\\[[0-?]*[ -/]*[@-~]|\\][^\x07\x1b\n]*(?:\x07|\x1b\\\\)?|[@-Z\\\\-_])')
# Control characters and the format characters of Unicode (category Cf); a test compares this list with unicodedata.
INVISIBLE = re.compile('[\ue000-\ue003\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f\u00ad\u0600-\u0605\u0890\u0891\u061c\u06dd'
                       '\u070f\u08e2\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb'
                       '\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0001'
                       '\U000e0020-\U000e007f]')
ODD_SPACE = re.compile(r'[^\S\n\t ]')

# Steps 1 to 4.
URL = re.compile(r'https?://[^\s]+', re.IGNORECASE)
_KEY = r'PRIVATE KEY(?: BLOCK)?-----'
# A key block is its header, the lines that look like key material, and the end line when it comes: a header that is only
# quoted in a sentence takes nothing but itself. A key on one line (also with \n written out) goes to its end line.
PEM = re.compile(r'-----BEGIN [A-Z0-9 ]*' + _KEY + r'(?:(?:(?!-----BEGIN)[^\n]){0,8192}?-----END [A-Z0-9 ]*' + _KEY
                 + r'|(?:[ \t]*\n(?:[ \t]*\n)?[ \t]*(?:'
                 r'[A-Za-z0-9+/=]{8,}|[A-Za-z][\w-]*: [^\n]*|-----END [A-Z0-9 ]*' + _KEY + r'))*)')
USER_INFO = re.compile(r'(?<![\w.+-])[^\s/:@<>' + MARKS + r']{0,64}:[^\s/<>' + MARKS + r']{1,128}@(?=[\w.\[-])')
AUTHORIZATION = re.compile(r'(?im)(\bauthorization\b["\'`*_]{0,3}[ \t]*[:=])[^\n]*')
COOKIE_LINE = re.compile(r'(?im)(\b[\w.-]{0,64}cookie[\w.-]{0,64}["\'`*_]{0,3}[ \t]*[:=])[^\n]*')
SCHEME = re.compile(r'(?i)\b(bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}')
KNOWN_SHAPES = tuple(re.compile(pattern) for pattern in (
    r'(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{20,}', r'(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}',
    r'(?<![A-Za-z0-9_])glpat-[A-Za-z0-9_-]{20,}', r'(?<![A-Za-z0-9_])xox[abeoprs]-[A-Za-z0-9-]{10,}',
    r'(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])', r'(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}',
    r'(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{20,}', r'(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{36}',
    r'(?<![A-Za-z0-9_])sk_(?:live|test)_[A-Za-z0-9]{8,}', r'(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{8,}',
    r'(?<![A-Za-z0-9_])eyJ[\w-]+\.[\w-]+\.[\w-]+'))
# curl -u name:value and --user: the value goes. sshpass -p, docker/podman login -p, glued mysql -pVALUE: the value goes.
CURL_USER = re.compile(r'(?<![\w-])(?:-u|--user|--proxy-user)(?:=|[ \t]*)'
                       r'(?P<value>"[^"\n]*"?|\'[^\'\n]*\'?|[^\s"\'\n:]*:[^\s"\'\n]*)')
PASSWORD_OPTION = re.compile(r'(?i)(?<!\w)(?:sshpass[ \t]+-p[ \t]*|(?:docker|podman)[ \t]+login\b[^\n]{0,80}?[ \t]-p[ \t]+'
                             r'|mysql\b[^\n]{0,80}?[ \t]-p(?=\S))')

# Step 5. A head is a name (one or two words), markup, a separator, markup; the value is read after it by value_end().
# Separators: = : := == (an assignment), and | -> => and the right arrow (a table or a mapping: strong names only).
# Markup (* _ ` quotes, and ] ) before the separator, * _ ` after it) is skipped: **Password:** x, `password`: `x`. A
# name may start with underscores, digits and a dash (_password, -DB_PASSWORD=x). The hint keeps the search in the regex
# engine for the great majority of names that hold no credential word.
NAME = r'\w[\w.-]{0,127}'
HINT = (r'(?=\w)(?=(?:[\w.-]{0,127}[ \t]{1,8})?[\w.-]{0,127}?(?:(?i:key|token|secret|pass|pw|cred|cookie|auth|jwt|bearer'
        r'|sess|(?<![A-Za-z])pat(?![A-Za-z]))|(?<=[a-z])Pat(?![a-z])))')
TWO_WORDS = r'(?P<name>' + NAME + r'(?:[ \t]{1,8}' + NAME + r')?)'
HEAD = re.compile(r'(?<![\w.])' + HINT + TWO_WORDS + r'(?P<quote>(?:\\*["\'])?)(?P<pre>[*_`"\'\])\\]{0,4})[ \t]{0,32}'
                  r'(?P<sep>:=|===|!==|==|!=|\+=|\?=|=>|->|\u2192|\|+|:|=)[ \t]{0,32}(?P<post>[*_`]{0,4})[ \t]{0,32}')
# api_key: str = "x", const apiKey: string = "x": the type is not the value.
TYPED = re.compile(r'(?<![\w.])' + HINT + r'(?P<name>' + NAME + r')[ \t]{0,8}:[ \t]{0,8}[\w.\[\], |]{1,40}?[ \t]{0,8}=(?!=)[ \t]{0,8}')
FLAG = re.compile(r'(?<![\w-])--(?P<name>\w[\w.-]{0,127})(?P<sep>=|[ \t]+)(?=[^\s-])')
# A name with nothing behind its colon (or only a YAML block mark): the next line is its value.
NEXT_LINE = re.compile(r'(?m)^(?P<head>[^\n]*?:[ \t]*(?:[|>][+-]?[ \t]*)?)\n(?P<gap>(?:[ \t]*\n)*)(?P<value>[ \t]*\S[^\n]*)')
# The value of an assignment ends at its closing quote (an escaped quote does not end it; a missing closing quote: the
# end of the line); unquoted, at a space, at a < or a mark, or at one of ; & , } ) ] | that is followed by a space, a
# quote, a bracket, a dot, another such character, the end, or another name=value. Any other character after a ; & ,
# } ) ] | belongs to the value (a password may hold them): password=ab;cd goes whole.
QUOTED = re.compile(r'"""[^\n]*?"""|\'\'\'[^\n]*?\'\'\'|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?')
ORDINARY = re.compile(r'(?:\\[^\n]|[^\s<;&,})\]|\\' + MARKS + r'])*')
NO_CONTINUE = frozenset('"\'`;&,})]|.:<>()' + TEXT_MARKS)
PAIR = re.compile(r'[\w.-]{1,128}[ \t]{0,4}(?::=|==?|:)')

# Step 6.
WORKSPACE = re.compile(r'(?<![\w~.<>/-])/workspace((?:/[^\s\'"`<>|()\[\]{},;' + MARKS + r']*)?)(?![\w.-])')
IPV4 = re.compile(r'(?<!\w)(?<!\w\.)\d{1,3}(?:\.\d{1,3}){3}(?!\w|\.\w)')
IPV6 = re.compile(r'(?<![\w.])(?=[0-9A-Fa-f]{0,4}[:.])[0-9A-Fa-f:.]{2,45}(?!\w)')
# A slash that does not follow a word, so `and/or`, `a/b` and `1/2` stay. A path with up to three spaced words is taken
# whole when a second slash comes after the spaces. The bounds keep the search linear.
PATH_CHARS = r"[^\s'\"`<>|()\[\]{},;" + MARKS + ']'
PATH_RE = re.compile(r'(?<![\w~./])(?:/' + PATH_CHARS + r'{1,200}(?: +' + PATH_CHARS + r'{1,200}){0,3}/' + PATH_CHARS
                     + r'{0,200}|/' + PATH_CHARS + r'+|~[A-Za-z_][\w.-]{0,63}/' + PATH_CHARS + '*)')
TAG = re.compile(r'/[A-Za-z][\w:.-]*[ \t]*>')

# What makes a name a credential name. Strong: any value goes. Weak: a value goes unless it is a number.
STRONG_WORDS = frozenset(('PASSWORD', 'PASSWORDS', 'PASSWD', 'PWD', 'PW', 'PASSPHRASE', 'SECRET', 'SECRETS', 'CREDENTIAL',
                          'CREDENTIALS', 'CREDS', 'COOKIE', 'SECRETKEY', 'PRIVATEKEY', 'APIKEY', 'ACCESSKEY', 'SESSIONKEY',
                          'DBPASS'))
STRONG_SUFFIXES = tuple(sorted(STRONG_WORDS - {'PW'}))
STRONG_PAIRS = ('apikey', 'accesskey', 'privatekey', 'accesstoken', 'authtoken', 'refreshtoken', 'secretkey', 'sessionkey')
WEAK_WORDS = frozenset(('KEY', 'KEYS', 'TOKEN', 'TOKENS', 'AUTH', 'PAT', 'JWT', 'BEARER', 'SESSION', 'PASS'))
WEAK_SUFFIXES = ('TOKEN', 'TOKENS', 'SESSIONID', 'SESSID')
FILE_NAME = re.compile(r'(?i)\.(?:py|js|mjs|jsx|ts|tsx|json|md|txt|ya?ml|toml|cfg|ini|sh|rb|go|rs|java|php|html?|css|xml|sql|lock|log)$')
STATUS_WORDS = frozenset(('pass', 'passed', 'fail', 'failed', 'ok', 'okay', 'true', 'false', 'yes', 'no', 'none', 'null',
                          'skip', 'skipped', 'error', 'success', 'failure'))


@lru_cache(maxsize=4096)
def name_parts(name: str) -> frozenset:
    """The parts of a name, upper case, split at _ - . spaces and at case changes (apiKey, APIToken)."""
    spaced = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name))
    return frozenset(part.upper().rstrip('0123456789') or part.upper() for part in re.split(r'[\s_.\-]+', spaced) if part)


@lru_cache(maxsize=4096)
def is_strong(name: str) -> bool:
    parts = name_parts(name)
    if parts & STRONG_WORDS or any(part.endswith(STRONG_SUFFIXES) for part in parts):
        return True
    collapsed = re.sub(r'[^a-z]', '', name.lower())
    return any(pair in collapsed for pair in STRONG_PAIRS)


@lru_cache(maxsize=4096)
def credential_name(name: str) -> bool:
    """A name that says its value is a credential. The runner's rule keeps the names of endpoint addresses apart."""
    if name.upper().endswith(EXPANDED_SUFFIXES):
        return False
    parts = name_parts(name)
    return is_strong(name) or bool(parts & WEAK_WORDS) or any(part.endswith(WEAK_SUFFIXES) for part in parts)


def numeric(value: str) -> bool:
    return re.fullmatch(r'["\']?\d+(?:\.\d+)?["\']?', value) is not None


def secret_like(plain: str) -> bool:
    return (len(plain) >= 8 and any(ch.isdigit() for ch in plain)) or len(plain) >= 20


def status_like(plain: str) -> bool:
    """A value that says a test or a status, not a secret: PASS=ok, PASS=12/12, PASS=test_widget (no pattern: linear)."""
    low = plain.lower()
    return (not low.strip('0123456789/%.,') or low in STATUS_WORDS or 'test' in low or '::' in low or low.endswith('.py'))


def credential_assignment(name: str, quoted: bool, sep: str, value: str) -> bool:
    """NAME=value or NAME: value. A strong name always gives a credential; a weak one unless the value is a number.
    A table bar or an arrow counts for strong names only. A bare PASS is a status: PASS=x goes unless x is a number, a
    status word or looks like a test name, PASS: x only when x looks like a secret. A file name before a colon is a
    label (`session.py: no findings`, `auth.py:45:10:`)."""
    if not credential_name(name) or (sep == ':' and FILE_NAME.search(name)):
        return False
    strong = is_strong(name)
    if sep not in (':', '=', ':=', '==', '===', '!=', '!==', '+=', '?='):
        return strong
    if strong:
        return True
    plain = value.strip('*_`"\'')
    if name_parts(name) == {'PASS'}:
        return not status_like(plain) and (sep != ':' or secret_like(plain))
    if numeric(plain):
        return False
    return sep != ':' or quoted or bool(re.search(r'[_.\-]|[a-z][A-Z]', name)) or name.isupper() or secret_like(plain)


def normalise(text: str) -> str:
    """Step 0."""
    text = ANSI.sub('', LINE_BREAKS.sub('\n', text))
    return ODD_SPACE.sub(' ', INVISIBLE.sub('', text).translate(FOLD))


@lru_cache(maxsize=4096)
def canonical_address(token: str):
    """The IP address that a spelling names (leading zeros, IPv4-mapped IPv6 included); None when it is no address."""
    try:
        if ':' in token:
            address = ipaddress.IPv6Address(token)
            return address.ipv4_mapped or address
        numbers = [int(part) for part in token.split('.')]
        return None if any(number > 255 for number in numbers) else ipaddress.IPv4Address('.'.join(map(str, numbers)))
    except ValueError:
        return None


def value_end(text: str, start: int) -> int:
    """Where the value that begins at `start` ends (see QUOTED); `start` itself when there is none."""
    size = len(text)
    if start >= size or text[start] in ';&,})]|':
        return start
    if text[start] in '"\'':
        return QUOTED.match(text, start).end()
    position = start
    while position < size and text[position] in TEXT_MARKS:
        position += 1  # a value that begins with a mark is read to its end
    while True:  # it never reads beyond the value, so a long run of `password=a;` costs one step for each
        position = ORDINARY.match(text, position).end()
        if position >= size or text[position].isspace() or text[position] in '<' + TEXT_MARKS:
            return position
        following = text[position + 1:position + 2]
        if not following or following.isspace() or following in NO_CONTINUE or PAIR.match(text, position + 1):
            return position
        position += 1


def _line_start(text: str, position: int, window: int) -> int:
    low = max(0, position - window)
    return text.rfind('\n', low, position) + 1 or low


def remove_values(text: str, head, wanted=None, accept=None) -> str:
    """Replace the value after every match of `head` (the match ends where the value begins).

    `wanted(match)` is asked before the value is read, `accept(match, value)` after. A refused head consumes nothing but
    itself: the scan goes on right behind its separator, so a name that is no credential never hides the one behind it.
    A value that begins with a mark is read to its end. Markup that a head opened (group `post`) is closed again."""
    out, last, position = [], 0, 0
    while True:
        match = head.search(text, position)
        if match is None:
            return ''.join(out) + text[last:] if out else text
        start = match.end()
        position = match.end('sep') if 'sep' in head.groupindex else start
        if wanted is not None and not wanted(match):
            continue
        end = value_end(text, start)
        value = text[start:end]
        if (not value or (value[0] in SHOWN and not any(ch.isalnum() for ch in value[1:]))
                or (accept is not None and not accept(match, value))):
            continue  # nothing there, or only a mark, with at most some markup behind it
        closing = ''
        if 'post' in head.groupindex and match.group('post'):
            stripped = value.rstrip('*_`')
            closing = value[len(stripped):]
        elif value[-1] in '"\'' and value[0] not in '"\'':
            # `echo "password=x"`: the quote that the line opened is not part of the value; keep it.
            if text.count(value[-1], _line_start(text, start, 4096), start) % 2 == 1:
                closing = value[-1]
        out += [text[last:start], CREDENTIAL + closing]
        last = position = end


def _named(match) -> bool:
    return credential_name(match.group('name'))


def _assignment(match, value) -> bool:
    return credential_assignment(match.group('name'), bool(match.group('quote')), match.group('sep'), value)


def _flag_accept(match, value) -> bool:
    return is_strong(match.group('name')) or not numeric(value)


def _next_line(match) -> str:
    head = match.group('head')
    named = re.search(TWO_WORDS + r'["\'`*_\])]{0,4}[ \t]*:[ \t]*(?:[|>][+-]?[ \t]*)?$', head)
    if (named is None or not credential_name(named.group('name')) or FILE_NAME.search(named.group('name'))
            or match.group('value').lstrip().startswith('```')):
        return match.group(0)
    if match.group('value').strip() in SHOWN or (not is_strong(named.group('name'))
                                                  and not secret_like(match.group('value').strip().strip('*_`"\''))):
        return match.group(0)
    return head + '\n' + match.group('gap') + CREDENTIAL


def _workspace(match) -> str:
    parts = [part for part in match.group(1).split('/') if part]
    return PATH if any(part in ('.', '..') for part in parts) else '/'.join(parts) or '.'


def _path(match) -> str:
    text, start = match.string, match.start()
    if text[start:start + 1] == '/' and start > 0 and text[start - 1] == '<' and TAG.match(text, start):
        return match.group(0)  # a closing tag, such as </div>
    token = match.group(0)
    if token.startswith('//') and start > 0 and text[start - 1] == ':':
        slash = token.find('/', 2)  # scheme://host/path: the host is not a path; what follows it is
        return token if slash < 0 else token[:slash] + PATH
    return PATH


def remove_names(pattern, text: str) -> str:
    """Every endpoint name, with any number of labels before it and the word characters glued to it, is removed."""
    if pattern is None:
        return text
    word = lambda char: char.isalnum() or char in '_-'  # noqa: E731
    out, last = [], 0
    for match in pattern.finditer(text):
        start, end = match.span()
        if start < last:
            continue
        while start > last and word(text[start - 1]):
            start -= 1
        while start - 1 > last and text[start - 1] == '.' and word(text[start - 2]):
            start -= 1
            while start > last and word(text[start - 1]):
                start -= 1
        while end < len(text) and word(text[end]):
            end += 1
        out += [text[last:start], ADDRESS]
        last = end
    return ''.join(out) + text[last:]


class Filter:
    """The filter for one report: `names` and `addresses` are the endpoint's, `places` the run's directories in order."""

    def __init__(self, names=(), addresses=(), places=()):
        self.addresses = set(addresses)
        self.pattern = re.compile('|'.join(re.escape(name) for name in names), re.IGNORECASE) if names else None
        self.places = [(place, replacement) for place, replacement in places if place not in ('', '/')]
        self.removed = Counter()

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

    def _where(self, text: str) -> str:
        for place, replacement in self.places:
            text = text.replace(place + '/', replacement + '/' if replacement != '.' else '').replace(place, replacement)
        text = remove_names(self.pattern, text)
        return IPV4.sub(self.address, IPV6.sub(self.address, text))

    def _keys(self, text: str) -> str:
        for shape in KNOWN_SHAPES:
            text = shape.sub(CREDENTIAL, text)
        text = remove_values(text, TYPED, _named, lambda match, value: credential_assignment(match.group('name'), False, '=', value))
        return remove_values(text, HEAD, _named, _assignment)

    def _run(self, text: str, steps) -> str:
        """Protect the words of marks, run the steps, count the new marks, show the words."""
        for mark, words in SHOWN.items():
            text = text.replace(words, mark)
        before = Counter(ch for ch in text if ch in SHOWN)
        text = steps(text)
        self.removed += Counter(KINDS[ch] for ch in text if ch in SHOWN) - Counter(
            {KINDS[ch]: n for ch, n in before.items()})
        return text.translate(str.maketrans(SHOWN))

    def text(self, text: str) -> str:
        return self._run(normalise(text), self._text_steps)

    def _text_steps(self, text: str) -> str:
        text = PEM.sub(CREDENTIAL, URL.sub(REDACTED, text))
        if '@' in text:
            text = USER_INFO.sub(CREDENTIAL + '@', text)
        for line in (AUTHORIZATION, COOKIE_LINE, SCHEME):
            text = line.sub(lambda match: match.group(1) + ' ' + CREDENTIAL, text)
        text = CURL_USER.sub(lambda match: match.string[match.start():match.start('value')] + CREDENTIAL, text)
        text = remove_values(text, PASSWORD_OPTION)
        text = NEXT_LINE.sub(_next_line, self._keys(text))
        text = remove_values(text, FLAG, _named, _flag_accept)
        text = self._where(WORKSPACE.sub(_workspace, text))
        return PATH_RE.sub(_path, text)

    def name(self, text: str) -> str:
        """A name that stays readable (a file, a check, a stage, a model): only keys and the places of this run go."""
        plain = normalise(text)
        clean = self._run(plain, lambda found: self._where(self._keys(URL.sub(REDACTED, found))))
        return text if clean == plain else clean
