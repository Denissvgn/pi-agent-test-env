"""Run-directory enumeration shared by the campaign tools and the evidence counter.

Reads only. A link is never followed for a run, a stage or a record; the one
permitted link is the runner's `latest` alias, which is validated as pointing at
a run of the same runs directory and is never counted as a run of its own.

The runner replaces the alias while a campaign runs (it removes the link and
makes it again), so an entry can vanish between the listing and its check. An
entry that is gone when it is checked is not a run and is not an invalid one; a
link that is still there and points elsewhere, or at nothing, stays refused.
"""
import os
from pathlib import Path
import stage_control as controls


def _between_listing_and_checks(directory):
    """Hook for tests: runs after the entries are listed and before any is checked."""


def _gone(path):
    return not os.path.lexists(path)


def canonical_runs(directory):
    """Retained attempts only; a validated latest alias is not another attempt."""
    directory=Path(directory)
    if directory.is_symlink() or directory.parent.is_symlink():raise RuntimeError('Linked run inventory')
    if not directory.exists():return []
    entries=list(directory.iterdir())
    _between_listing_and_checks(directory)
    runs=[]
    for path in entries:
        if path.name=='latest' and path.is_symlink():
            if _gone(path):continue
            try:target=path.resolve(strict=True)
            except OSError:raise RuntimeError('Invalid latest run alias') from None
            if target.parent!=directory.resolve() or not controls.valid_id(target.name) or not target.is_dir():raise RuntimeError('Invalid latest run alias')
            continue
        if _gone(path):continue
        if path.is_symlink() or not path.is_dir() or not controls.valid_id(path.name):
            if _gone(path):continue
            raise RuntimeError('Invalid canonical run directory')
        runs.append(path)
    return sorted(runs)
