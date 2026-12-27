# Validation

Package checks separate structural integrity, offline behavior and live execution.
Passing one category does not imply the others passed.

See [QUALIFICATION.md](QUALIFICATION.md) for the current qualified scope and
its limits. Dated live evidence below remains attached to its original executable
and environment; offline checks do not establish live acceptance.

## 4.12.0 release checks

On the qualified commit `32901fd`, the repository's CI passed all of its jobs on
27 December 2026: the static checks, the maintainer suite in containers on
native Linux ARM64 and AMD64 together with the `endpoint-only` containment proof
on each, and the build and verification of candidate release archives on macOS.
CI runs Python 3.14 only; Python 3.12 and 3.13 are supported and were not run in
CI. The release record itself (version, changelog, documentation and manifest)
is later than that commit and is checked by CI on its own pull request. These are
offline checks; the dated live evidence below is separate.

## 4.11.0 release checks

At the time of the 4.11.0 release checks, the repository ran no hosted CI. The full maintainer suite passed on macOS for
each pull request merged for 4.11.0 (#32 and #33: 3506 and 3514 tests, 13
skipped). On the qualified head `a241a0a`, `tools/docker_ci.py` then failed on
native Linux ARM64 with Python 3.10 and 3.12, with 30 errors from two test
defects. The relay tests left threads blocked in `accept()`, which closing a
socket does not wake on Linux, so the secret-registration tests, which require a
single thread, refused to run; and a doctor test cleared `HOME`, which a CI user
without a passwd entry needs. #34 fixed both tests without changing the runner
or the campaign source identity. On its head `tools/docker_ci.py` passed with
Python 3.10 and 3.12 (3514 tests, 12 skipped each) and the macOS suite passed
(3514 tests, 13 skipped). A candidate build of the documentation head passed
`tools/verify_release.py` on macOS, including the full suite from extracted
source and all five layouts (3514 tests, 13 skipped). Python 3.10 and 3.11 were
then deferred, so later checks run on Python 3.12 only. These are offline checks;
the dated live evidence below is separate.

## 4.10.0 release checks

Each pull request merged for 4.10.0 passed a candidate build with
`tools/verify_release.py` on macOS, including the full suite from extracted
source and all five layouts, and `tools/docker_ci.py` on native Linux ARM64 with
Python 3.10 and 3.12. The qualified head `626459c` has the same tree as the last
of them, where the full suite ran 3405 tests: 13 skipped on macOS and 12 in each
Linux image. During the cycle one `tools/docker_ci.py` run failed with
`ConnectionResetError` in the parallel engine, a Linux-only defect that was
fixed before the campaign. One maintainer test of queued admission failed
whenever the suite started with SIGINT ignored, as a shell background job does;
it now installs its own handler. These are offline checks; the dated live
evidence below is separate.

## 4.9.1 release checks

Each pull request merged for 4.9.1 passed the full maintainer suite on macOS. A
candidate build of the qualified head passed `tools/verify_release.py` before
the version bump, including the full suite from extracted source and all five
layouts. On that head, `tools/docker_ci.py` on native Linux ARM64 failed two
tests: one compared floating-point times inexactly, and the other could read a
test server's record before the server wrote it. Both were timing-dependent
defects in tests unchanged since 4.9.0. After they were fixed,
`tools/docker_ci.py` passed with Python 3.10 and 3.12. A Docker reproduction of
the gateway race on macOS went from 5,582 failed activation reads in 25 seconds
to none. These are offline checks; the dated live evidence below is separate.

## 4.9.0 release checks

Each pull request merged for 4.9.0 passed the full maintainer suite on macOS.
`tools/docker_ci.py` also passed on native Linux ARM64 with Python 3.10 and 3.12
for the release candidate and for the later lease and cleanup changes. A
candidate build passed `tools/verify_release.py` before the version bump,
including the full suite from extracted source and all five layouts. These are
offline checks; the dated live evidence below is separate.

## 4.8.0 owner-proof candidate

The owner-proof implementation has synthetic native filesystem/lease, metadata
backend, publication/crash and read-only consumer conformance coverage. Those
checks establish only their recorded candidate and test scope. They do not
supply original historical facts or qualify real owner cleanup, downstream SDK
consumption, application/model behavior or a campaign. The exact final archive/
native/ARM64 Docker release gate and any real eligible owner operation/replay
must be recorded separately before their outcomes are claimed. Native Windows
remains outside the POSIX lease contract.

## Structural and offline checks

Maintainer tests live in the source repository’s `tests/` directory and are omitted
from installable archives. They exercise complete admission scanning, snapshot
isolation, sealed outcomes, stop/retry/cancellation policy, collision-free frozen
plans, scorer contracts, controls, resource limits and preserving installers.
Protocol, Docker and SDK fixtures are synthetic; local subprocess and loopback
HTTP checks remain offline evidence.

Publishing verification extracts each archive independently, rejects unsafe,
duplicate or linked members, compares every resource and manifest entry against
source, and verifies versions and checksums. All five extracted roots are named
`pi-agent-test-env` and are checked by the pinned official Agent Skills validator.
The full maintainer suite runs against the extracted universal package. Complete
before/after inventories detect newly created files and changed bytes or modes.

The host runtime requires Python 3.12+ with no third-party Python dependencies.
From 4.11.0, Python 3.10 and 3.11 are deferred: release checks no longer run on
them, and `doctor`'s `python` check fails on them.
Offline standards validation requires Python 3.11+ and uses disposable tooling
with bundled, hash-locked dependencies outside the skill.

## Live evidence

On 27 December 2026, the 4.12.0 release campaign passed 115 frozen cell oracles
on native ARM64 for Pi 1.12.0 at executable head `32901fd`: 78 real-model and 37
scripted cells, with 150 actual Pi segments (120 real-model/30 scripted). All 18
coding pipelines were independently inspected, and owned physical/private cleanup
and selected-key scans passed. Two earlier campaigns for this release, on 26 and
27 December, failed and were not resumed. The campaign ran `registry-compact`; it does not
exercise the other new commands and options. [QUALIFICATION.md](QUALIFICATION.md) records
budgets, the earlier attempts and limits.

On 15 November 2026, the 4.11.0 release campaign passed 110 frozen cell oracles
on native ARM64 for Pi 1.5.2 at executable head `a241a0a`: 78 real-model
positives and 32 scripted fault oracles, with 146 actual Pi segments (120
real-model/26 scripted). All 18 coding pipelines were independently inspected,
and owned physical/private cleanup and selected-key scans passed. It was the
release's third frozen campaign: the first was blocked by a model token overrun
and not resumed, and the second was never run. The campaign does not exercise
the experimental 4.11.0 additions for unattended callers.
[QUALIFICATION.md](QUALIFICATION.md) records budgets, review waivers and limits.

On 11 November 2026, the 4.10.0 release campaign passed 110 frozen cell oracles
on native ARM64 for Pi 1.5.2 at executable head `626459c`: 78 real-model
positives and 32 scripted fault oracles, with 146 actual Pi segments (120
real-model/26 scripted). All 18 coding pipelines were independently inspected,
and owned physical/private cleanup and selected-key scans passed. Pi 0.87.1 and
1.2.0 were deferred and not part of the campaign, which was the release's only
attempt. [QUALIFICATION.md](QUALIFICATION.md) records budgets, review waivers and
limits.

For 4.9.1, on 9 November 2026, the release campaign passed 110 frozen cell
oracles on native ARM64 for Pi 1.2.0 at executable head `51f1134`: 78 real-model
positives and 32 scripted fault oracles, with 146 actual Pi segments (120
real-model/26 scripted). All 18 coding pipelines were independently inspected,
and owned physical/private cleanup and selected-key scans passed. Three earlier
attempts that day were blocked and not resumed, and Pi 0.87.1 was not part of
the campaign. [QUALIFICATION.md](QUALIFICATION.md) records budgets, the earlier
attempts, review waivers and limits.

For 4.9.0, on 8 November 2026, the release campaign passed 110 frozen cell
oracles on native ARM64 for Pi 1.2.0 at executable head `9a80496`: 78 real-model
positives and 32 scripted fault oracles, with 146 actual Pi segments (120
real-model/26 scripted). All 18 coding pipelines were independently inspected,
and owned physical/private cleanup and selected-key scans passed. Pi 0.87.1 was
not part of this campaign. [QUALIFICATION.md](QUALIFICATION.md) records budgets,
earlier attempts, review waivers and limits.

For 4.5.0, on 15 October 2026, the indexed inference campaign passed 220 frozen
cell oracles on native ARM64 for Pi 0.87.1 and 1.2.0: 156 real-model positives
and 64 scripted fault oracles, with 292 actual Pi segments (240 real-model/52
scripted). All 36 coding pipelines were independently inspected and owned
physical/private cleanup and selected-key scans passed. Live profiles used the
same retained backend/model with separate credential references; broader
backend/model/API claims remain unqualified. [QUALIFICATION.md](QUALIFICATION.md)
records budgets, source identity, legacy compatibility, evidence distinctions
and limits.

Native ARM64 core executor, application comparison and fixture integration checks
were observed on 7 October 2026 with Pi 0.87.1 and exact recorded image/model
configurations. Model failures, partial artifacts and explicit recovery remain
failures or separate cohorts; later success never rewrites earlier results.

On 8 October 2026 native ARM64 Docker checker stages exercised host admission,
expected writes/write denials, sealed-failure controller recovery, permanent stop,
selected retry and independently confirmed container absence. Those executor
outcomes are synthetic and are not fresh model acceptance or performance data.

Dated source/configuration identities govern reuse. Repackaging preserves those
limits; it does not claim new live qualification for current runner bytes. A new
image, release, endpoint, profile or executable change needs the affected live
checks before its behavior is claimed as supported.

## Reproduce checks

From a source checkout, run the maintainer suite from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

From an installed skill, validate a selected plan:

```bash
python3 scripts/pi_lab.py validate-plan --plan assets/python-feature.plan.json
```

Before any live invocation, follow [SKILL.md](SKILL.md), confirm the chosen
environment, review the image/endpoint and apply finite budgets. Retain actual
commands, outputs, source/runner/image identities, model configuration, independent
results and cleanup observations. Keep unexecuted checks explicit; never silently
change a model, release or budget to obtain a pass.

See [QUALIFICATION.md](QUALIFICATION.md) for the supported scope. The manifest
establishes file integrity only; it does not attest a model server or signature.
