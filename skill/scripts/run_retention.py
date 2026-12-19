"""Retention selection for sealed run logs.

select returns the ids of the sealed, unprotected runs that a prune may delete,
oldest first, after keep and older_than_days are applied. The full specification
is the header comment of tests/test_run_retention.py.
"""


def select(runs, keep=None, older_than_days=None, now=None):
    if keep is not None and keep < 0:
        raise ValueError("keep must be >= 0")
    if older_than_days is not None and older_than_days < 0:
        raise ValueError("older_than_days must be >= 0")

    if keep is None and older_than_days is None:
        return []

    candidates = [r for r in runs if r.get("sealed") and not r.get("protected")]
    ordered = sorted(candidates, key=lambda r: (r["started"], r["id"]))

    selected = ordered
    if keep is not None:
        selected = ordered[: max(0, len(ordered) - keep)]

    if older_than_days is not None:
        cutoff = now - older_than_days * 86400
        selected = [r for r in selected if r["started"] < cutoff]

    return [r["id"] for r in selected]
