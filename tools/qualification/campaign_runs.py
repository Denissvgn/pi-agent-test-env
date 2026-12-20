"""Run-directory enumeration shared by the campaign tools and the evidence counter.

Reads only. A link is never followed for a run, a stage or a record; the one
permitted link is the runner's `latest` alias, which is validated as pointing at
a run of the same runs directory and is never counted as a run of its own.
"""
from pathlib import Path
import stage_control as controls


def canonical_runs(directory):
    """Retained attempts only; a validated latest alias is not another attempt."""
    directory=Path(directory)
    if directory.is_symlink() or directory.parent.is_symlink():raise RuntimeError('Linked run inventory')
    if not directory.exists():return []
    runs=[]
    for path in directory.iterdir():
        if path.name=='latest' and path.is_symlink():
            try:target=path.resolve(strict=True)
            except OSError:raise RuntimeError('Invalid latest run alias') from None
            if target.parent!=directory.resolve() or not controls.valid_id(target.name) or not target.is_dir():raise RuntimeError('Invalid latest run alias')
            continue
        if path.is_symlink() or not path.is_dir() or not controls.valid_id(path.name):raise RuntimeError('Invalid canonical run directory')
        runs.append(path)
    return sorted(runs)
