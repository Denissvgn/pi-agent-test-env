"""What a test container or a model server wrote: parsed within bounds, and written out so that a terminal only shows it.

Every reader of such JSON uses `loads` or `read_object`, whose only failure is a ValueError or an OSError. Every
text line that can hold such text goes through `printable`, every JSON document through `json_text`.
"""
import json
import math
import os
import re
import stat

# Python can parse deeper JSON than it can copy, compare or print, and how deep depends on its version.
DEPTH = 64
# The events and sessions of Pi hold tool arguments, which a model nests as it likes.
EVENT_DEPTH = 5000
OBJECT_BYTES = 64 * 1024
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"?|[\[\]{}]', re.DOTALL)
# Text that JSON may hold as it is and that a terminal acts on: DEL, C1, separators, direction controls, surrogates.
_UNSAFE_IN_JSON = re.compile('[\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]')


def _too_deep(text, depth):
    if text.count('[') + text.count('{') <= depth:
        return False
    level = 0
    for match in _TOKEN.finditer(text):
        token = match.group()
        if token in ('[', '{'):
            level += 1
            if level > depth:
                return True
        elif token in (']', '}'):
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


def printable(text):
    """Text for one terminal line: control characters and line breaks are written out."""
    return ''.join(ch if ch.isprintable() else f'\\x{ord(ch):02x}' if ord(ch) < 256 else f'\\u{ord(ch):04x}' for ch in text)


def printable_lines(text):
    """The same for text of more than one line: its own line breaks stay."""
    return '\n'.join(map(printable, text.split('\n')))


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
