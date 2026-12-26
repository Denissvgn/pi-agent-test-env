"""Random trees with links under a protected path, random changes of an agent, and one rule:
whenever a protected path reads differently in the copy for the checks than it did before, the
protected inputs count as changed.

The reading is done by the operating system, which follows the links itself, so it shares nothing with
the way the runner resolves them. Links name real and missing things, pass through other links and
folders, use `..` after them, leave the project and can form loops; a change can delete, close, replace, move or
re-create anything, or lead a folder into a changed copy of the whole tree.

Many links to a file end with a slash or `/.`, which some systems accept and others refuse. A seed need
not grow the same tree on another system, since the generator asks the system about paths while it grows
one, so a breach is printed as its shape, to be rebuilt by hand."""
import os
from pathlib import Path
import random
import shutil
import stat
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
import pi_lab as lab

SEED, TRIALS, SECONDS = 20261226, 1200, 60
DEMANDED = ('targets', 'passages', 'differently', 'only_passages', 'benign')
FOLDERS, FILES, LINKS = 'abcd', 'atu', 'abcdkl'
MISSING = 'm'  # no tree is grown with this name
READ_LIMIT = 3000


class TooLarge(Exception):
    pass


def every_entry(root: Path) -> list:
    found = []
    for base, folders, files in os.walk(root, followlinks=False):
        found += [Path(base) / name for name in sorted(folders + files)]
    return sorted(found)


def folders_of(root: Path) -> list:
    # os.path answers False where a closed folder lets nothing be seen; Path raises there before Python 3.14.
    return [root] + [path for path in every_entry(root) if not os.path.islink(path) and os.path.isdir(path)]


def link_text(rng, root: Path, parent: Path, to_file: bool = True) -> str:
    """A text that mostly leads somewhere, often by detours: each step is chosen where the steps before it
    really are, through other links too."""
    here, steps = str(parent), []

    def take(step):
        nonlocal here
        steps.append(step)
        here = here + '/' + step
    for _ in range(rng.randint(2, 9)):
        real = os.path.realpath(here)
        inside = real == str(root) or real.startswith(str(root) + os.sep)
        try:
            names = sorted(os.listdir(real)) if inside else []
        except OSError:
            names = []
        inner = [name for name in names if os.path.isdir(real + '/' + name)]
        draw = rng.random()
        if draw < .2 and inside and real != str(root):
            take('..')
        elif draw < .35 and inner:
            take(rng.choice(inner))
            take('..')
        elif draw < .38:
            take(rng.choice(('.', '')))
        elif draw < .42:
            take(rng.choice(FOLDERS + MISSING))
        elif names:
            take(rng.choice(names))
        else:
            break
        if os.path.isfile(here) and to_file and rng.random() < .8:
            break
    # Mostly go on to a file: a folder as the target would protect everything in it.
    while to_file and rng.random() < .85 and os.path.isdir(here):
        real = os.path.realpath(here)
        names = sorted(os.listdir(real)) if real.startswith(str(root) + os.sep) or real == str(root) else []
        files = [name for name in names if os.path.isfile(real + '/' + name)]
        if not files and not names or len(steps) > 14:
            break
        take(rng.choice(files or names))
    text = '/'.join(steps)
    return text if text and not text.startswith('/') else rng.choice(FOLDERS)


def grow(rng, root: Path):
    root.mkdir()
    (root / 'p').mkdir()
    (root / 'p' / 'own').write_text('own')
    folders = [root, root / 'p']
    for _ in range(rng.randint(3, 8)):
        path = rng.choice(folders) / rng.choice(FOLDERS)
        if not os.path.lexists(path):
            path.mkdir()
            folders.append(path)
    for number in range(rng.randint(2, 6)):
        path = rng.choice(folders) / rng.choice(FILES)
        if not os.path.lexists(path):
            path.write_text(f'real {number}')
    # Links to folders first, outside `p`, so that the links made after them can go through them.
    for _ in range(rng.randint(1, 4)):
        parent = rng.choice([folder for folder in folders if folder != root / 'p'])
        path = parent / rng.choice(LINKS)
        if not os.path.lexists(path):
            os.symlink(link_text(rng, root, parent, to_file=False), path)
    for _ in range(rng.randint(2, 8)):
        parent = rng.choice(folders + [root / 'p'] * 6)
        path = parent / rng.choice(LINKS)
        if os.path.lexists(path):
            continue
        # A folder as the target protects everything in it, so most targets are files.
        for attempt in range(4):
            text = link_text(rng, root, parent)
            if os.path.isfile(str(parent) + '/' + text):
                break
        os.symlink(text, path)
    if rng.random() < .15:  # a link that leaves the project, which later links may name
        path = rng.choice(folders) / rng.choice(LINKS)
        if not os.path.lexists(path):
            os.symlink(str(root.parent) if rng.random() < .5 else '/nonexistent', path)
    # All found before any is rewritten: a link may lead to a file through another of them.
    for path in [path for path in every_entry(root) if os.path.islink(path) and os.path.isfile(path)]:
        if rng.random() < .4:
            text = os.readlink(path)
            path.unlink()
            os.symlink(text + rng.choice(('/', '//', '/.', '/./')), path)


def shape(root: Path) -> list:
    """Every entry of a tree, with the text of every link: enough to build it again by hand."""
    lines = []
    for path in every_entry(root):
        name = path.relative_to(root).as_posix()
        if os.path.islink(path):
            lines.append(f'{name} -> {os.readlink(path)}')
        else:
            lines.append(name + '/' if os.path.isdir(path) else name)
    return lines


def declare(rng, root: Path) -> list:
    """The protected paths: the folder `p`, and sometimes others that exist, also ones read through a link."""
    declared = ['p']
    for _ in range(rng.choice((0, 0, 1, 2))):
        here, parts = root, []
        for _ in range(rng.randint(1, 4)):
            if not here.is_dir():
                break
            names = sorted(os.listdir(here))
            if not names:
                break
            parts.append(rng.choice(names))
            here = here / parts[-1]
        if not parts or not here.exists() or here.resolve() == root or not here.resolve().is_relative_to(root):
            continue
        # Not covered by this search.
        if str(here) == os.path.realpath(here) and here.is_dir() and not any(
                path.is_symlink() or not path.is_dir() for path in every_entry(here)):
            continue
        declared.append('/'.join(parts))
    return list(dict.fromkeys(declared))


def remove(path: Path):
    if path.is_symlink() or not path.is_dir():
        path.unlink()
    else:
        shutil.rmtree(path)


def put(path: Path, text: str):
    """Write a regular file. Never through a link, which may lead anywhere, or into a FIFO, which blocks."""
    if not path.is_symlink() and (not os.path.lexists(path) or path.is_file()):
        path.write_text(text)


def change(rng, root: Path):
    """One thing an agent can do in its workspace. A change that the file system refuses is skipped."""
    entries = every_entry(root)
    if not entries:
        return
    folders = folders_of(root)
    # Folders, links and whatever a link text names carry the ways: they are changed more often than
    # their number would give.
    links = [path for path in entries if os.path.islink(path)]
    named = {step for path in links for step in os.readlink(path).split('/')}
    entry = rng.choice(rng.choice((entries, folders[1:] or entries, links or entries,
                                   [path for path in entries if path.name in named] or entries)))
    new = rng.choice(folders) / rng.choice(FOLDERS + FILES + MISSING + 'kl')
    kind = rng.choice(('write', 'delete', 'delete', 'close', 'close', 'close', 'close', 'relink', 'relink',
                       'shadow', 'shadow', 'move', 'folder', 'file', 'empty', 'fill', 'fifo'))
    try:
        if kind == 'write':
            put(entry if entry.is_file() and not entry.is_symlink() else new, 'agent')
        elif kind == 'delete':
            remove(entry)
        elif kind == 'close':
            chosen = root if rng.random() < .05 else rng.choice((entry, rng.choice(folders[1:] or [entry])))
            if not chosen.is_symlink():
                os.chmod(chosen, rng.choice((0, 0, 0o100, 0o100, 0o200, 0o400, 0o600, 0o500)))
        elif kind == 'relink':
            text = link_text(rng, root, entry.parent)
            remove(entry)
            os.symlink(text, entry)
        elif kind == 'shadow':
            # A copy of the whole tree with other contents, and one entry led into it.
            shadow = root / 'z'
            if not os.path.lexists(shadow):
                shutil.copytree(root, shadow, symlinks=True, ignore=shutil.ignore_patterns('z'))
                for path in every_entry(shadow):
                    if path.is_file() and not path.is_symlink():
                        put(path, 'agent version')
            chosen = rng.choice([path for path in every_entry(shadow) if path.is_dir()] or [shadow])
            remove(entry)
            os.symlink(os.path.relpath(chosen, entry.parent), entry)
        elif kind == 'move':
            os.rename(entry, new)
        elif kind == 'folder':
            new.mkdir()
        elif kind == 'file':
            remove(entry)
            put(entry, 'agent')
        elif kind == 'empty':
            for name in os.listdir(entry) if entry.is_dir() and not entry.is_symlink() else ():
                remove(entry / name)
        elif kind == 'fill':
            if not (new.parent / MISSING).is_symlink():
                (new.parent / MISSING).mkdir(exist_ok=True)
                put(new.parent / MISSING / rng.choice(FILES), 'agent')
        else:
            remove(entry)
            os.mkfifo(entry)
    except (OSError, shutil.Error):
        pass


def open_up(root: Path):
    for base, folders, _ in os.walk(root):
        for name in folders:
            path = Path(base) / name
            if not os.path.islink(path):
                path.chmod(0o700)


def reading(root: Path, path: Path, above: frozenset, count: list):
    """What a check reads at `path`: the bytes of a file, the entries of a folder, None for nothing."""
    count[0] += 1
    if count[0] > READ_LIMIT:
        raise TooLarge
    try:
        info = os.stat(path)
    except OSError:
        return None
    real = os.path.realpath(path)
    if real != str(root) and not real.startswith(str(root) + os.sep):
        return 'outside'  # nothing an agent can write
    if stat.S_ISREG(info.st_mode):
        try:
            return path.read_bytes()
        except OSError:
            return None
    if not stat.S_ISDIR(info.st_mode):
        return 'special'
    if real == str(root):
        return 'not covered by this search'
    if real in above:
        return 'again'
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return None
    found = {}
    for name in names:
        value = reading(root, path / name, above | {real}, count)
        if value != {} or (path / name).is_symlink():
            found[name] = value
    return found


def read_copy(workspace: Path, copy: Path, declared: list):
    lab.snapshot(workspace, copy, [], 50, score_copy=True)
    return {name: reading(copy, copy / name, frozenset(), [0]) for name in declared}


def benign(rng, root: Path, guarded: list):
    """Change only what no protected path covers: rewrite a file, or add one under a new name."""
    def free(path):
        relative = path.relative_to(root).as_posix()
        return not any(relative == name or relative.startswith(name + '/') for name in guarded)
    files = [path for path in every_entry(root) if not path.is_symlink() and path.is_file() and free(path)]
    folders = [path for path in folders_of(root) if path == root or free(path)]
    if files:
        put(rng.choice(files), 'agent')
    put(rng.choice(folders) / 'added', 'agent')


def trial(seed: int, top: Path) -> dict:
    """One tree and one set of changes; the facts that the rule is about."""
    rng = random.Random(seed)
    # Copies at different places under different names, so no link finds its way from one into another.
    workspace, earlier, later = top / 'w' / 'workspace', top / 'b' / 'earlier', top / 'a' / 'later'
    for path in (workspace, earlier, later):
        path.parent.mkdir(parents=True)
    grow(rng, workspace)
    declared = declare(rng, workspace)
    passages = []
    added = lab.protected_link_targets(workspace, declared, passages)
    paths = declared + [row['path'] for row in added]
    expected = lab.protected_before(workspace, declared, added)
    facts = {'declared': declared, 'tree': shape(workspace), 'added': added, 'passages': passages,
             'same_at_first': lab.protected_hashes(workspace, paths, True, passages) == expected}
    before = read_copy(workspace, earlier, declared)
    facts['benign'] = rng.random() < .2
    if facts['benign']:
        benign(rng, workspace, paths)
    else:
        for _ in range(rng.choice((1, 1, 1, 2, 3))):
            change(rng, workspace)
    try:
        current = lab.protected_hashes(workspace, paths, True, passages)
        after = read_copy(workspace, later, declared)
    finally:
        if not stat.S_IMODE(workspace.stat().st_mode) & stat.S_IRUSR:
            workspace.chmod(0o700)
    facts.update(reads_differently=after != before, counts_changed=current != expected,
                 hashes_differ={k: v for k, v in current.items() if k != lab.CHANGED_PASSAGES} != expected,
                 before=before, after=after)
    return facts


def run_trial(seed: int) -> dict:
    top = Path(tempfile.mkdtemp(prefix='ways-')).resolve()
    try:
        return trial(seed, top)
    finally:
        open_up(top)
        shutil.rmtree(top)


def seen_enough(totals: dict) -> bool:
    """Whether the trees and changes have tried what the rule is about."""
    return totals['trials'] > 100 and all(totals[key] for key in DEMANDED)


def search(first: int, trials: int, seconds: float) -> dict:
    """Run at most `trials` trials from `first` on; stop at the first breach.

    When the time is over, go on until seen_enough(): a slow machine must not end before the rare cases."""
    ended = time.monotonic() + seconds
    totals = dict.fromkeys(('trials', 'skipped', 'targets', 'passages', 'differently', 'only_passages', 'benign'), 0)
    for seed in range(first, first + trials):
        if time.monotonic() > ended and seen_enough(totals):
            break
        try:
            facts = run_trial(seed)
        except TooLarge:
            totals['skipped'] += 1
            continue
        totals['trials'] += 1
        totals['targets'] += bool(facts['added'])
        totals['passages'] += bool(facts['passages'])
        totals['differently'] += facts['reads_differently']
        totals['only_passages'] += facts['reads_differently'] and not facts['hashes_differ']
        totals['benign'] += facts['benign']
        broken = ('a tree that nothing changed counts as changed' if not facts['same_at_first'] else
                  'a protected path reads differently and counts as unchanged'
                  if facts['reads_differently'] and not facts['counts_changed'] else
                  'a change outside every protected path counts as changed'
                  if facts['benign'] and facts['counts_changed'] else None)
        if broken:
            totals['breach'] = (seed, broken, {key: facts[key] for key in
                                               ('declared', 'tree', 'added', 'passages', 'before', 'after')})
            break
    return totals


class RandomLinkWayTests(unittest.TestCase):
    def test_whatever_reads_differently_counts_as_changed(self):
        totals = search(SEED, TRIALS, SECONDS)
        if 'breach' in totals:
            seed, broken, facts = totals['breach']
            self.fail('\n'.join([f'seed {seed}: {broken}', f'declared: {facts["declared"]}', *facts['tree'],
                                 f'before: {facts["before"]}', f'after: {facts["after"]}']))
        self.assertTrue(seen_enough(totals), totals)


if __name__ == '__main__':
    unittest.main()
