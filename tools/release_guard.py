#!/usr/bin/env python3
"""Refuse a release unless the checked-out tree is prepared and its version is still free.

The release workflow runs this on the commit it is asked to release; it can be run
locally the same way. The conditions:

- the ref is a full commit SHA and an ancestor of main;
- every place that states the version agrees with skill/skill.json (`bump_version.py --check`);
- the top entry of skill/CHANGELOG.md names that version;
- no changelog fragment is left in changes/;
- the tag v<version> is not in the given tag list.

The tag list is read from a file (or `-` for standard input), so this tool reaches no
network: the workflow writes it with `git ls-remote --tags origin`. Lines may be
`<sha> refs/tags/<name>` as ls-remote prints them, or bare tag names.

Every condition is checked and every unmet one is named. Exit status 0 means the
release may go on; 2 means it is refused. Nothing is written.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
import assemble_changelog  # noqa: E402  (sibling modules beside this script)
import bump_version  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
FULL_SHA = re.compile(r'[0-9a-f]{40}')
REFUSED = 2


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '--no-optional-locks', *args], cwd=root, capture_output=True, text=True)


def ancestry(root: Path, ref: str, main: str) -> str | None:
    """Why ref cannot be released from main, or None when it is an ancestor of main."""
    if not FULL_SHA.fullmatch(ref):
        return f'{ref!r} is not a full 40-character commit SHA'
    try:
        if git(root, 'cat-file', '-e', f'{ref}^{{commit}}').returncode:
            return f'commit {ref} is not in the repository'
        result = git(root, 'merge-base', '--is-ancestor', ref, main)
    except OSError as exc:
        return f'git could not run: {exc}'
    if result.returncode == 1:
        return f'{ref} is not an ancestor of {main}'
    if result.returncode:
        return f'git could not compare with {main}: {result.stderr.strip()}'
    return None


def tag_names(lines) -> set[str]:
    names = set()
    for line in lines:
        fields = line.split()
        if fields:
            name = fields[-1].removeprefix('refs/tags/').removesuffix('^{}')
            names.add(name)
    return names


def tree_conditions(root: Path, tags: set[str]) -> list[tuple[str, str | None]]:
    """(condition, reason it is unmet or None) for every condition on the files and the tag."""
    try:
        version, no_version = bump_version.source_version(root), None
    except (OSError, ValueError, UnicodeError) as exc:
        version, no_version = '<unknown>', f'skill/skill.json gives no version: {exc}'
    conditions = []
    try:
        unmet = no_version or '; '.join(bump_version.mismatches(root, version)) or None
    except (OSError, ValueError, UnicodeError) as exc:
        unmet = str(exc)
    conditions.append((f'every place states {version} (bump_version.py --check)', unmet))
    try:
        top = assemble_changelog.previous_version(assemble_changelog.read_text(root / 'skill/CHANGELOG.md'))
        unmet = no_version or (None if top == version else f'the top entry is {top or "missing"}')
    except (OSError, ValueError, UnicodeError) as exc:
        unmet = str(exc)
    conditions.append((f'the changelog top entry names {version}', unmet))
    conditions.append(('no changelog fragment remains', fragments_unmet(root)))
    tag = f'v{version}'
    unmet = no_version or (f'{tag} is in the tag list' if tag in tags else None)
    conditions.append((f'the tag {tag} does not exist', unmet))
    return conditions


def fragments_unmet(root: Path) -> str | None:
    directory = root / 'changes'
    if not directory.is_dir():
        return None
    left = sorted(path.name for path in directory.iterdir() if path.name != 'README.md' and not path.name.startswith('.'))
    if not left:
        return None
    return f'{len(left)} left: ' + ', '.join(left[:5]) + (', ...' if len(left) > 5 else '')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ref', required=True, help='full commit SHA to release')
    parser.add_argument('--main', default='origin/main', help='the main branch as Git names it (default: origin/main)')
    parser.add_argument('--tags', required=True, help='file with the remote tag list, or - for standard input')
    parser.add_argument('--root', type=Path, default=REPO, help='checked-out tree of the ref (default: this repository)')
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        lines = sys.stdin.read().splitlines() if args.tags == '-' else Path(args.tags).read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeError) as exc:
        parser.error(f'cannot read the tag list: {exc}')
    conditions = [(f'the ref is an ancestor of {args.main}', ancestry(root, args.ref, args.main))]
    conditions += tree_conditions(root, tag_names(lines))
    for condition, unmet in conditions:
        print(f'ok     {condition}' if unmet is None else f'unmet  {condition}: {unmet}')
    refused = sum(unmet is not None for _condition, unmet in conditions)
    if refused:
        print(f'release refused: {refused} condition(s) unmet')
        return REFUSED
    print('release may go on: every condition is met')
    return 0


if __name__ == '__main__':
    sys.exit(main())
