kind: added

Add a pure run-retention selector, `skill/scripts/run_retention.py`, that chooses which sealed, unprotected runs a prune may delete, by a keep count, an age in days, or both. Unsealed and protected runs are never selected.
