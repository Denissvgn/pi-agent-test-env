"""Unified diffs in Git's format, built from bytes; nothing here reads a file or runs Git.

A side of a file is None when the file does not exist, otherwise ``(mode, content)`` with
Git's mode text: '100644', '100755' or, for a link, '120000' with the link text as content.
"""
from difflib import SequenceMatcher
import hashlib
import os

CONTEXT = 3
# Above this many line pairs the changed region is written as one replacement: correct, only less tidy.
PAIR_LIMIT = 25_000_000
# Git reads this much of a file to decide whether it is binary.
BINARY_PROBE = 8000
NO_NEWLINE = b'\\ No newline at end of file\n'
_ESCAPES = {7: 'a', 8: 'b', 9: 't', 10: 'n', 11: 'v', 12: 'f', 13: 'r', 34: '"', 92: '\\'}


def git_name(name: str) -> bytes:
    """The name as Git prints it: quoted, with escapes, when it holds anything but plain ASCII.

    A control character, a quote or a non-ASCII byte never appears raw."""
    raw = os.fsencode(name)
    if all(32 <= byte < 127 and byte not in (34, 92) for byte in raw):
        return raw
    return ('"' + ''.join('\\' + _ESCAPES[byte] if byte in _ESCAPES else chr(byte) if 32 <= byte < 127
                          else f'\\{byte:03o}' for byte in raw) + '"').encode('ascii')


def is_binary(content: bytes) -> bool:
    return b'\0' in content[:BINARY_PROBE]


def _lines(content: bytes) -> list[bytes]:
    lines = content.split(b'\n')
    last = lines.pop()
    return [line + b'\n' for line in lines] + ([last] if last else [])


class _Opcodes(SequenceMatcher):
    """difflib's grouping into hunks, applied to given opcodes."""

    def __init__(self, opcodes):
        super().__init__()
        self.given = opcodes

    def get_opcodes(self):
        return self.given


def _groups(a, b):
    """The hunks of two line lists, as groups of difflib opcodes.

    Only the region between the equal ends is compared. The ends are added back as context, because
    Git takes a hunk without context after it for the end of the file."""
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    end = 0
    while end < min(len(a), len(b)) - start and a[-1 - end] == b[-1 - end]:
        end += 1
    left, right = a[start:len(a) - end], b[start:len(b) - end]
    middle = [('replace', 0, len(left), 0, len(right))]
    if len(left) * len(right) <= PAIR_LIMIT:
        middle = SequenceMatcher(None, left, right).get_opcodes()
    opcodes = [('equal', 0, start, 0, start)] if start else []
    opcodes += [(tag, i1 + start, i2 + start, j1 + start, j2 + start) for tag, i1, i2, j1, j2 in middle]
    if end:
        opcodes.append(('equal', len(a) - end, len(a), len(b) - end, len(b)))
    return _Opcodes(opcodes).get_grouped_opcodes(CONTEXT)


def _range(start: int, stop: int) -> str:
    return f'{start + 1 if stop > start else start},{stop - start}'


def hunks(old: bytes, new: bytes) -> tuple[bytes, int, int]:
    """The hunks that turn `old` into `new`, with the numbers of added and removed lines."""
    out, added, removed = [], 0, 0
    a, b = _lines(old), _lines(new)

    def put(mark, lines):
        for line in lines:
            out.append(mark + line)
            if not line.endswith(b'\n'):
                out.append(b'\n' + NO_NEWLINE)

    for group in _groups(a, b):
        first, last = group[0], group[-1]
        out.append(f'@@ -{_range(first[1], last[2])} +{_range(first[3], last[4])} @@\n'.encode())
        for tag, i1, i2, j1, j2 in group:
            if tag == 'equal':
                put(b' ', a[i1:i2])
                continue
            put(b'-', a[i1:i2])
            put(b'+', b[j1:j2])
            removed += i2 - i1
            added += j2 - j1
    return b''.join(out), added, removed


def _blob(side) -> str:
    """Git's object name of the content, so that `git apply --3way` can find the original."""
    if side is None:
        return '0' * 40
    content = side[1]
    return hashlib.sha1(b'blob %d\0' % len(content) + content, usedforsecurity=False).hexdigest()


def file_diff(path: str, old, new) -> dict:
    """One file of a diff: its text, the line counts and whether it is only listed (binary)."""
    a, b = git_name('a/' + path), git_name('b/' + path)
    out = [b'diff --git ' + a + b' ' + b + b'\n']
    if old is None:
        out.append(f'new file mode {new[0]}\n'.encode())
    elif new is None:
        out.append(f'deleted file mode {old[0]}\n'.encode())
    elif old[0] != new[0]:
        out.append(f'old mode {old[0]}\nnew mode {new[0]}\n'.encode())
    before, after = old[1] if old else b'', new[1] if new else b''
    result = {'insertions': 0, 'deletions': 0, 'binary': is_binary(before) or is_binary(after)}
    # Without this line `git apply` refuses a binary file, whose content is not here.
    if not result['binary'] and (before != after or old is None or new is None):
        same_mode = f' {new[0]}' if old and new and old[0] == new[0] else ''
        out.append(f'index {_blob(old)}..{_blob(new)}{same_mode}\n'.encode())
    if before != after:
        left = a if old else b'/dev/null'
        right = b if new else b'/dev/null'
        if result['binary']:
            out.append(b'Binary files ' + left + b' and ' + right + b' differ\n')
        else:
            # Git ends a name that holds a space with a tab, so that its end is certain.
            tab = b'\t' if b' ' in a and not a.startswith(b'"') else b''
            out += [b'--- ' + left + (tab if old else b'') + b'\n', b'+++ ' + right + (tab if new else b'') + b'\n']
            text, result['insertions'], result['deletions'] = hunks(before, after)
            out.append(text)
    return {**result, 'text': b''.join(out)}
