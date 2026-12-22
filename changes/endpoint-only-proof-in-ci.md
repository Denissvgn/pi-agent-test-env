kind: changed
Continuous integration runs the containment proof of `--network endpoint-only` (`doctor --egress-proof`) with a
real Docker engine on native ARM64 and AMD64 Linux runners, and a proof that does not pass fails that runner's
job. The AMD64 job is still informational: its failure does not block a merge.
