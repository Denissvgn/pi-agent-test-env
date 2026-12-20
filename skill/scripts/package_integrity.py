"""Compare an installed skill package with the release manifest. Read only.

`MANIFEST.sha256`, beside SKILL.md, lists the SHA-256 digest and the relative path of every file of a
release package, one `<digest>  <path>` line each; export_skill.py writes it. `check(root)` recomputes
the digests of `root` and reports what differs:

    changed     the file is there, but its content is not the one the manifest records
    unreadable  the file or a directory of the package cannot be read; a directory that cannot be searched is
                reported once, not once for each file below it
    missing     the manifest names a file that is not there (or a directory is a file)
    extra       a file that the manifest does not name
    link        a symbolic link inside the package, listed or not; links are never followed
    refused     a manifest path that is absolute, empty, or has a `.` or `..` part, or a backslash

Not package files, so never reported as extra: __pycache__ and .pyc files, .DS_Store, AppleDouble `._*`
files, __MACOSX folders, Thumbs.db, desktop.ini, and editor swap or backup files (`*.swp`, `*~`, `.#*`).

The manifest is data. It is read only if it is a regular file of at most 4 MiB; it must be UTF-8 with Unix
line endings, every line a digest and a path, and no path twice; otherwise it is reported as damaged with
the reason. Mode bits are not compared, so an archive unpacked with another umask is not a difference.
Where the file system ignores letter case (asked of it, see case_insensitive), a name is compared without
case, so a file renamed only in case is not reported twice; where it does not, names are compared exactly.

This project's own Git checkout (see is_checkout) is not compared: every change to its skill files comes with
a regenerated manifest, but a working tree is edited before that happens, so its files differ from the manifest
between edit and regeneration and that difference is not damage. `check` never writes anything and never creates a file or a
directory.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat

import export_skill

MANIFEST = 'MANIFEST.sha256'
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
DIGEST_LINE = re.compile(r'([0-9a-f]{64})  (.+)')
EXCLUDED_DIRS = export_skill.EXCLUDE_DIRS | {'__MACOSX'}
EXCLUDED_NAMES = export_skill.EXCLUDE_NAMES | {'Thumbs.db', 'desktop.ini'}
EXCLUDED_SUFFIXES = export_skill.EXCLUDE_EXTS
SHOWN_PER_KIND = 5
is_checkout = export_skill.is_checkout


class Damaged(ValueError):
    """The manifest cannot be used; the message says how."""


def ignored_name(name: str) -> bool:
    """A file that is never part of a package: build residue, OS metadata, editor swap and backup files."""
    return (name in EXCLUDED_NAMES or name.startswith(('._', '.#')) or name.endswith(('.swp', '~'))
            or Path(name).suffix in EXCLUDED_SUFFIXES)


def case_insensitive(root: Path, names) -> bool:
    """Ask the file system: does a name with its letters swapped reach the same file? Read only.

    Decided by the first listed name that has letters and exists; with none, the file system is taken to be
    case-sensitive, so that a difference of case is reported."""
    for name in names:
        swapped = name.swapcase()
        if swapped == name:
            continue
        try:
            here = os.lstat(root / name)
            there = os.lstat(root / swapped)
        except OSError:
            continue
        return (here.st_dev, here.st_ino) == (there.st_dev, there.st_ino)
    return False


def safe_relative(path: str) -> bool:
    """True for a relative, normalised path inside the package: no absolute start, no `.`/`..`, no backslash."""
    if not path or path.startswith('/') or '\\' in path or '\x00' in path:
        return False
    return all(part not in ('', '.', '..') for part in path.split('/'))


def parse(data: bytes) -> tuple[dict[str, str], list[str]]:
    """Return ({path: digest}, [refused paths]) from the manifest bytes. Refused paths are never opened."""
    if b'\r' in data:
        raise Damaged('it has Windows line endings (CR LF); a release manifest has Unix line endings only')
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise Damaged('it is not UTF-8 text') from None
    lines = text.split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    entries: dict[str, str] = {}
    refused: list[str] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, start=1):
        match = DIGEST_LINE.fullmatch(line)
        if match is None:
            raise Damaged(f'line {number} is not a digest and a path')
        digest, path = match.groups()
        if path in seen:
            raise Damaged(f'it lists {path.encode("unicode_escape").decode("ascii")} twice')
        seen.add(path)
        if safe_relative(path):
            entries[path] = digest
        else:
            refused.append(path)
    if not entries and not refused:
        raise Damaged('it lists no files')
    return entries, refused


def _lstat_path(root: Path, relative: str):
    """(kind, detail): kind is 'file', 'missing', 'link', 'unreadable' or 'other'; the parents are walked without following links.

    For 'unreadable' the detail is the path to report: when the system refuses access while looking up a name,
    the directory that holds it cannot be searched, so that directory is named, not each file below it."""
    parts = relative.split('/')
    current = root
    status = None
    for index, part in enumerate(parts):
        current = current / part
        try:
            status = os.lstat(current)
        except FileNotFoundError:
            return 'missing', None
        except PermissionError:
            return 'unreadable', '/'.join(parts[:max(index, 1)])
        except OSError:
            return 'unreadable', '/'.join(parts[:index + 1])
        if stat.S_ISLNK(status.st_mode):
            return 'link', None
        if index < len(parts) - 1 and not stat.S_ISDIR(status.st_mode):
            return 'missing', None
    if stat.S_ISREG(status.st_mode):
        return 'file', status
    return 'other', None


def _digest(path: Path) -> str:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    digest = hashlib.sha256()
    with os.fdopen(descriptor, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_extras(root: Path, expected: set[str], problems: set[tuple[str, str]], insensitive: bool) -> None:
    def unreadable(error):
        if error.filename and Path(error.filename).is_relative_to(root):
            problems.add(('unreadable', Path(error.filename).relative_to(root).as_posix()))

    for directory, dirnames, filenames in os.walk(root, followlinks=False, onerror=unreadable):
        here = Path(directory)
        kept = []
        for name in dirnames:
            relative = (here / name).relative_to(root).as_posix()
            if os.path.islink(here / name):
                problems.add(('link', relative))
            elif name not in EXCLUDED_DIRS:
                kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            relative = (here / name).relative_to(root).as_posix()
            if os.path.islink(here / name):
                problems.add(('link', relative))
                continue
            if ignored_name(name) or relative == MANIFEST:
                continue
            if (relative.casefold() if insensitive else relative) not in expected:
                problems.add(('extra', relative))


def check(root: Path) -> dict:
    """Return {'state': ..., 'files': n, 'problems': [(kind, path), ...], 'reason': text}.

    state is 'package' (compared), 'development-checkout' (not compared), 'no-manifest' or 'damaged-manifest'."""
    root = Path(root)
    if is_checkout(root):
        return {'state': 'development-checkout', 'files': 0, 'problems': []}
    manifest_path = root / MANIFEST
    try:
        status = os.lstat(manifest_path)
    except FileNotFoundError:
        return {'state': 'no-manifest', 'files': 0, 'problems': []}
    try:
        if not stat.S_ISREG(status.st_mode):
            raise Damaged('it is a link or not a regular file')
        if status.st_size > MAX_MANIFEST_BYTES:
            raise Damaged('it is larger than 4 MiB')
        descriptor = os.open(manifest_path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(descriptor, 'rb') as handle:
            entries, refused = parse(handle.read(MAX_MANIFEST_BYTES + 1))
    except (Damaged, OSError) as exc:
        return {'state': 'damaged-manifest', 'files': 0, 'problems': [], 'reason': str(exc)}

    problems: set[tuple[str, str]] = {('refused', path) for path in refused}
    insensitive = case_insensitive(root, entries)
    expected = set()
    for path, digest in entries.items():
        expected.add(path.casefold() if insensitive else path)
        kind, found = _lstat_path(root, path)
        if kind == 'file':
            try:
                if _digest(root / path) != digest:
                    problems.add(('changed', path))
            except OSError:
                problems.add(('unreadable', path))
        elif kind == 'link':
            problems.add(('link', path))
        elif kind == 'missing':
            problems.add(('missing', path))
        elif kind == 'unreadable':
            problems.add(('unreadable', found))
        else:
            problems.add(('changed', path))
    _walk_extras(root, expected, problems, insensitive)
    return {'state': 'package', 'files': len(entries), 'problems': sorted(problems)}


def describe(result: dict) -> str:
    """One line per kind, naming up to a few paths. Names are escaped so that they print on one line."""
    groups: dict[str, list[str]] = {}
    for kind, path in result['problems']:
        groups.setdefault(kind, []).append(path)
    parts = []
    for kind in ('changed', 'unreadable', 'missing', 'extra', 'link', 'refused'):
        names = groups.get(kind)
        if not names:
            continue
        shown = ', '.join(name.encode('unicode_escape').decode('ascii') for name in names[:SHOWN_PER_KIND])
        more = f' and {len(names) - SHOWN_PER_KIND} more' if len(names) > SHOWN_PER_KIND else ''
        parts.append(f'{len(names)} {kind}: {shown}{more}')
    return '; '.join(parts)
