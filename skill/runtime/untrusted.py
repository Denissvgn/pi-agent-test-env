"""What a test container or a model server wrote: parsed within bounds, and written out so that a terminal only shows it.

Every reader of such JSON uses `loads` or `read_object`, whose only failure is a ValueError or an OSError. For a
terminal, a name goes through `printable`, a line of text through `printable_line`, a command that a person may paste
through `shell_quote` or `printable_command`, and a JSON document through `json_text`.
"""
import json
import math
import os
import re
import shlex
import stat

# Python can parse deeper JSON than it can copy, compare or print, and how deep depends on its version.
DEPTH = 64
# The events and sessions of Pi hold tool arguments, which a model nests as it likes.
EVENT_DEPTH = 5000
OBJECT_BYTES = 64 * 1024
# In text without escapes. No group repeats: the memory of a match would grow with the string.
_TOKEN = re.compile(r'"[^"]*"?|[\[\]{}]')
# What a terminal acts on besides C0: DEL, C1, separators, direction controls, surrogates. JSON may hold it as it is.
_UNSAFE = '\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff'
_UNSAFE_IN_JSON = re.compile(f'[{_UNSAFE}]')
_UNSAFE_IN_TEXT = re.compile(f'[\x00-\x1f{_UNSAFE}]')
_UNSAFE_RUN = re.compile(_UNSAFE_IN_TEXT.pattern + '+')


def _too_deep(text, depth):
    if text.count('[') + text.count('{') <= depth:
        return False
    text = text.replace('\\\\', '').replace('\\"', '')
    level = 0
    for match in _TOKEN.finditer(text):
        token = text[match.start()]
        if token in '[{':
            level += 1
            if level > depth:
                return True
        elif token != '"':
            level -= 1
    return False


def loads(raw, depth=DEPTH, **options):
    """json.loads with one limit of nesting on every Python version. Any failure is a ValueError."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode(json.detect_encoding(raw), 'surrogatepass')
    if _too_deep(raw, depth):
        raise ValueError(f'JSON nested deeper than {depth} levels')
    try:
        return json.loads(raw, **options)
    except RecursionError:
        raise ValueError('JSON nested too deeply') from None


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate name')
    return value


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('number without a finite value')
    return value


def read_object(name, limit=OBJECT_BYTES, dir_fd=None):
    """One JSON object from a small regular file in a directory that a container can write.

    A link is not followed, a FIFO or a device does not block, and at most `limit` bytes are read, also of a file that
    grows. Raises FileNotFoundError when nothing is there, and another OSError or a ValueError for what is no such file."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('not a regular file')
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f'larger than {limit} bytes')
    value = loads(raw.decode('utf-8'), object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    if not isinstance(value, dict):
        raise ValueError('not an object')
    return value


def _written_out(char):
    return f'\\x{ord(char):02x}' if ord(char) < 256 else f'\\u{ord(char):04x}'


def printable(text):
    """A name for one terminal line: every character without a shape of its own is written out, so that two names differ."""
    return ''.join(ch if ch.isprintable() else _written_out(ch) for ch in text)


def printable_line(text):
    """Text for one terminal line: control characters and line breaks are written out, a tab becomes spaces.

    The spaces and joiners that other languages and emoji use stay."""
    return _UNSAFE_IN_TEXT.sub(lambda match: _written_out(match.group()), text.replace('\t', '    '))


def printable_lines(text):
    """The same for text of more than one line: its own line breaks stay."""
    return '\n'.join(map(printable_line, text.split('\n')))



def printable_command(command):
    """A command that shlex quoted, for one terminal line: pasted into bash, zsh or ksh it gives the same words.

    What `printable_line` writes out can only be inside single quotes. It leaves them for the form $'\\011', whose
    numbers are the bytes of the name; every other character stays."""
    def written(match):
        octets = b''.join(char.encode('utf-8', 'surrogateescape' if '\udc80' <= char <= '\udcff' else 'surrogatepass')
                          for char in match.group())
        return "'$'" + ''.join(f'\\{octet:03o}' for octet in octets) + "''"
    return _UNSAFE_RUN.sub(written, command)


def shell_quote(word):
    """One word of a command in a text for a person."""
    return printable_command(shlex.quote(str(word)))


def _finite_values(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _finite_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_values(item) for item in value]
    return value


def json_text(value, **options):
    """A JSON document for a terminal: valid, with the data unchanged. JSON has no infinite number: it becomes null."""
    try:
        text = json.dumps(value, allow_nan=False, **options)
    except ValueError:
        text = json.dumps(_finite_values(value), **options)
    return _UNSAFE_IN_JSON.sub(lambda match: f'\\u{ord(match.group()):04x}', text)
