# Qualification and support

## Stability

Version 4.12.0 is a stable release. Its stable scope is that of 4.11.0, now on
Pi 1.12.0: the capabilities qualified for 4.5.0, namely serial, parallel and
indexed runs, legacy saved and explicit endpoints, frozen experiments, the
reviewed fixture lookup integration, scoped application credentials and
sandboxed browser tasks, with the writable, non-executable `/tmp`. The release
campaign below qualified that scope on native ARM64 with Pi 1.12.0 at executable
head `32901fdb1e901c1abf786a9bee58f683a620c9ff`. Qualified support covers Pi
1.12.0 only; Pi 1.5.2, qualified with 4.11.0, is not qualified with 4.12.0.

Two things are stable for the first time, each only as far as the campaign
exercised it: one transient retry on a direct endpoint, and the registry
commands in the three cases listed below. The other new commands and options of
4.12.0 are not part of the qualified scope.

| Scope | Status for 4.12.0 |
|---|---|
| Stable scope, native ARM64, Pi 1.12.0 | Qualified on 27 December 2026 for the recorded image, model and configuration |
| Direct-endpoint `transient_retries` (4.9.1) | Experimental, except one retry (`transient_retries: 1`) on Pi 1.12.0, which is stable to this extent, tested with a scripted provider: a dropped first stream is retried and the stage passes its check; two dropped streams end the stage invalid as `endpoint_error` with the retries recorded as exhausted; an indexed profile with the field is refused before any launch. Other values, Pi 1.2.0, 1.5.2 and 1.11.0, and a retry against a real model server: offline tests only |
| `registry-inspect`, `registry-recover` (4.6.1) and `registry-compact` (4.12.0), no model involved | Stable within the three [cases on an existing dedicated lease](references/REGISTRY-RECOVERY.md#qualification-scope) exercised on native ARM64. Inspection of a healthy, nonempty registry reports no pending records and changes nothing. Recovery after a killed owner left a running container removes the container, releases its records and writes the receipt in a new output directory. The next admission succeeds. A dry run changes nothing, then manual compaction archives the released records and leaves the one unreleased record untouched. The next admission reconciles that record and succeeds. |
| Registry commands in states the campaign did not produce and automatic compaction | Experimental. Offline tests cover additional cases such as damaged, quarantined or application-helper records and interrupted compaction. |
| Unattended-wrapper additions (4.11.0): `--network endpoint-only`, `verdict` and `usage_summary`, run budget options, lock holder report, run labels, `leftovers` and `cleanup --run` | Experimental; offline tests, and for `endpoint-only` the proof on Docker Desktop for macOS and on hosted Ubuntu 24.04 runners (ARM64 and AMD64), and a preflight, runs and their cleanup against a stub HTTP server on Docker Desktop for macOS, with no run with a real model. Not exercised by the release campaign, apart from `verdict` and `usage_summary` being recorded for every run |
| The other new commands and options of 4.12.0, such as `quickstart`, `delegate`, `init-plan`, `diff`, `apply`, `report`, `runs`, `defaults`, `run --dry-run` and `ensure-image --from-image` | Not part of the qualified scope: offline tests only, not exercised by the release campaign, which turns defaults files off |
| Protection of link targets inside protected paths, image input, the full context window | Not exercised by the release campaign |
| Pi 1.11.0 | Reviewed, not qualified: no campaign |
| Pi 1.5.2 | Qualified with 4.10.0 and 4.11.0; not qualified with 4.12.0 |
| Pi 1.2.0 | Reviewed contract unchanged; deferred, last qualified for 4.9.1 on earlier code |
| Pi 0.87.1 | Reviewed contract unchanged; deferred, last qualified for 4.5.0 on earlier code |
| Native AMD64 | Unqualified, including the AMD64 `fd` build; the core image with the newest reviewed Pi, now 1.12.0, is verified in CI with a scripted model |
| Host Python 3.10 and 3.11 | Not supported: the floor is 3.12 and `doctor` fails on them |
| Repeated-tool-call guard (4.9.1) | Always on; in the release campaign it stopped one stage, in the cell built to test it; elsewhere the longest run of identical tool calls was one |
| Compiled application client and native call budgets (4.6.0) | Experimental; partial native qualification on earlier Pi releases only, none on Pi 1.12.0; authenticated browser workflows unqualified |
| Application owner cleanup (4.7.0) and legacy owner proof (4.8.0) | Experimental; synthetic conformance only, no real owner cleanup or replay |
| Operation SDK | Experimental; fixture-only integration checks |

As for 4.9.0 to 4.11.0, a dedicated `PI_LAB_LOCK_FILE` lease was used by every
phase of the release campaign. Experimental features are opt-in; report their
results as unqualified until evidence covers the exact scope. Distinct backends,
models or API protocols, downstream applications and the items under
[Unqualified capabilities](#unqualified-capabilities) remain separate claims.

## Stable 4.12.0 release campaign

On 27 December 2026, a fresh frozen native ARM64 campaign at executable head
`32901fdb1e901c1abf786a9bee58f683a620c9ff` passed all 115 planned cell oracles
for Pi 1.12.0: 78 real-model cells and 37 scripted ones. 106 cells have a run;
9 scripted cells start no agent by design. Actual Pi execution comprised 150
process segments, 120 real-model and 30 scripted, below the frozen ceiling of
160. The campaign selected only Pi 1.12.0.

It was not the first campaign for this release. Two earlier ones were run and
failed, and neither was resumed. On 26 December, at
`3ed7eed`, a reviewer stage ran out of turns: it had no `bash`, and the built-in
prompt told it to run the tests. The prompt was fixed. On 27 December, at the
head above, one connection to the model server on the direct route timed out
after 10 seconds; no code changed, and nothing changed between that campaign and
the one that passed. Before it, the wording of the credentials task in the
campaign's fixtures had been corrected, because the model took a letter in a
command for a placeholder. Several earlier frozen plans were never run.

The matrix has the collections of the [4.10.0
campaign](#historical-4100-release-campaign) and five scripted cells that are
new: the loop guard, its control with changing results, a recovered retry, an
exhausted retry and the refusal of retries with an indexed profile. On its
dedicated lease it also ran the three registry cases of the table above. The two
exact ARM64 image admissions (core and browser), the sandboxed DOM gate,
token-bound routing and redaction, revocation, quarantine, physical overlap with
FIFO admission, cancellation, owner-loss recovery and the predecessor-format
check passed. Both images were built with Pi 1.12.0 from this release's image
recipe, which builds on a pinned `node:24-trixie-slim`.

The campaign used the model `unsloth/Qwen4-35B-A3B-GGUF` with two explicit
credential profiles and a reply cap of 10,240 tokens. The design record
`docs/design/indexed-inference-environments-implementation-plan.md` in the
repository says at most 8192; this campaign deviates from it. The 4.11.0
campaign used `unsloth/Qwen3.8-Flash-Next-GGUF`, so numbers of the two releases
do not compare. Image input and the full context window were not exercised.

The run took 4,127 seconds of a 26,880-second ceiling (7 hours 28 minutes). It
charged 699 container launches and 90 networks, below the frozen 747/98
ceilings. All 785 registered resources (695 containers and 90 networks) were
confirmed absent, the private stores were removed, and evidence scans found no
inference key. The agents' tool calls ended 683 times without and 24 times with
an error. The two provider retries were those of the two scripted retry cells.
The longest run of identical tool calls was 6 in the cell that tests the guard
and 1 everywhere else. The gateway left 39 receipts, and 771 of its 772
forwarded requests completed; the open one belongs to the scripted routing
check. The legacy-endpoint cells connect to the model server directly, not
through the gateway. Every run record carried `verdict` and `usage_summary`.

All 18 coding pipelines were independently inspected, with protected inputs
unchanged. Each of the 18 implementations equals an independent reference written
from the task specification, on 21,534 cases each. 17 of the 18 reviewer texts
hold small factual mistakes, 72 in all: 34 wrong line numbers, 12 wrong
statements about commands, 11 wrong file lengths or numbers, 8 wrong results for
characters, 4 inexact wordings, 2 wrong quotations of code and 1 wrong file name.
They were accepted as advisory findings. No reviewer claims to have run something
that it did not run, and every verdict agrees with the code. Reviewer text is not
approval or a measurement of model-review quality.

The scope limits recorded for 4.9.0 apply unchanged: these observations do not
establish distinct-backend/model/API-protocol compatibility, provider/account
independence, server-wide concurrency, performance improvements or live
downstream application acceptance.

These measurements retain their executable, harness and frozen inputs. The
4.12.0 version metadata, documentation and manifest update changes package
identity while preserving the tested executable and fixture bytes.

## Historical 4.11.0 release campaign

On 15 November 2026, a fresh frozen native ARM64 campaign at executable head
`a241a0aaa150d897c896595215e5a50b51a8a334` passed all 110 planned cell oracles
for Pi 1.5.2. Its 78 real-model positive cells passed; 32 scripted fault oracles
established the expected stop, recovery and pending-cell behavior. Actual Pi
execution comprised 146 process segments: 120 real-model and 26 explicitly
scripted segments. No automatic campaign retry occurred. The campaign selected
only Pi 1.5.2, with `--release 1.5.2`; Pi 0.87.1 and 1.2.0 stay deferred.

It was the release's third frozen campaign, and the first to be run to the end.
The first, at `6010f984b911ddcdbdbfe09ff861fdfdebdd9f72`, was blocked in the
standalone-roles batch: an implementer stage printed about 28,000 tokens of its
own test output and ended at 162,111 tokens against its 128,000-token limit, with
its acceptance tests passing. It was not resumed. The second was frozen at the
same head and never run, because the writable `/tmp` change (#33) then changed
the executable identity. None of the three changed the matrix.

It ran the matrix of the [4.10.0 campaign](#historical-4100-release-campaign).
The collections, live profiles, reasoning request and resource, time, launch and
registry ceilings were the same; only the executable identity, the image ids and
the per-campaign identifiers differed. Collections A and B passed, as did the two
exact ARM64 image admissions (core and browser), the sandboxed DOM gate,
token-bound routing/redaction, revocation, one-slot quarantine, physical overlap
with FIFO admission, cancellation, owner-loss recovery and the predecessor-format
oracle. The campaign took about 100 minutes of its 7 hour 28 minute ceiling. The
scope limits recorded for 4.9.0 apply unchanged: these observations do not
establish distinct-backend/model/API-protocol compatibility, provider/account
independence, server-wide concurrency, performance improvements or live
downstream application acceptance.

Both images were rebuilt with Pi 1.5.2 from the image recipe, which is unchanged
since 4.9.1 and installs the pinned upstream `fd` 10.5.0; the images of the
4.10.0 campaign were no longer on the host. Pi's `find` tool ran offline in
them, and all 22 calls in the campaign succeeded, all in coding reviewer stages.
The repeated-tool-call guard stopped no stage: in every segment with an analyzed
trace, the longest run of identical consecutive tool calls was one. Apart from
the deliberate failures of the scripted provider-fatal lane, no stage reported a
provider error, and none recorded a provider retry. No stage log showed a
rejected token. Apart from the scripted routing check, which forces an
incomplete response on purpose, all 38 gateway receipts reported no uncertain
request, and all 836 forwarded requests completed. No profile opted into
`transient_retries`.

Every child container of the campaign ran with the writable, non-executable
`/tmp`, and the boundary lane, whose stage now requires `/tmp` to be writable and
`noexec`, passed. Each of the 102 run records carried `verdict` and
`usage_summary`. Every verdict other than a pass came from a scripted fault lane,
with the expected attribution: `infrastructure` for the crash and contamination
lanes, `operator` for abort, `endpoint` for provider-fatal and `model` for
timeout; the recovery lane ended `pass_recovered`. The provider-fatal verdicts
give `completed` as their reason, the stage's termination, not the provider
error. The matrix does not exercise `--network endpoint-only`, the host-network
refusal, the run budget options, the lock holder report, `leftovers` or
`cleanup --run`; this campaign is not evidence for them.

The campaign ran under a fresh dedicated host lease and registry selected with
`--lock-file`; it neither read nor resolved the shared per-user registry. The
empty dedicated registry was checked against the 822-record campaign ceiling and
the 8192-record limit before dispatch. The campaign charged 676 container
launches and 90 network creations, below the frozen 724/98 ceilings. All 763
registered resources (673 containers and 90 networks), the disposable
authorities and private stores were independently confirmed absent. Retained
evidence had zero selected-key matches and original credential-store metadata
was unchanged.

All 18 coding implementations and reviewer reports were independently read with
exact hashes and protected inputs unchanged, and every reviewer had read the
exact final implementation; one reviewer also re-read part of it with an offset.
The inspection also ran each of the 18 distinct implementations, in an isolated
host Python process, against an independent reference written from the task
specification: 20,051 inputs each, with no mismatch. Reviewer prose included
advisory inaccuracies and is not approval or a measurement of model-review
quality; generated fixture code was not promoted.

The pull requests merged for this release (#32 and #33, and #34, which changes
two tests only) have no completed automated exact-head review. The configured reviewer returned only
insufficient-quota notices, and the maintainer explicitly waived that
requirement for each merge.

These measurements retain their executable, harness and frozen inputs. The
4.11.0 version metadata, documentation and manifest update changes package
identity while preserving the tested executable and fixture bytes.

## Historical 4.10.0 release campaign

On 11 November 2026, a fresh frozen native ARM64 campaign at executable head
`626459ceba93c53ae3d66b1fb172e01facfe9e95` passed all 110 planned cell oracles
for Pi 1.5.2. Its 78 real-model positive cells passed; 32 scripted fault oracles
established the expected stop, recovery and pending-cell behavior. Actual Pi
execution comprised 146 process segments: 120 real-model and 26 explicitly
scripted segments. No automatic campaign retry occurred. The campaign selected
only Pi 1.5.2, with `--release 1.5.2`; Pi 0.87.1 and 1.2.0 were deferred and are
not qualified by this release. It was the release's only attempt.

It ran the matrix of the [4.9.1 campaign](#historical-491-release-campaign) on Pi
1.5.2. The collections, live profiles, reasoning request and resource, time,
launch and registry ceilings were the same; only the selected release and the
per-campaign identifiers differed. Collections A and B passed, as did the two
exact ARM64 image admissions (core and browser), the sandboxed DOM gate,
token-bound routing/redaction, revocation, one-slot quarantine, physical overlap
with FIFO admission, cancellation, owner-loss recovery and the predecessor-format
oracle. The campaign took about 92 minutes of its 7 hour 28 minute ceiling. The
scope limits recorded for 4.9.0 apply unchanged: these observations do not
establish distinct-backend/model/API-protocol compatibility, provider/account
independence, server-wide concurrency, performance improvements or live
downstream application acceptance.

Both images were built with Pi 1.5.2 from the image recipe, which is unchanged
since 4.9.1 and installs the pinned upstream `fd` 10.5.0. Pi's `find` tool ran
offline in them, and all 16 calls in the campaign succeeded, all in coding
reviewer stages. The repeated-tool-call guard stopped no stage: in every segment
with an analyzed trace, the longest run of identical consecutive tool calls was
one. Apart from the deliberate failures of the scripted provider-fatal lane, no
stage reported a provider error, and none recorded a provider retry. No gateway
rejected an active token. Apart from the scripted routing check, which forces an
incomplete response on purpose, all 38 gateway receipts reported no uncertain
request, and all 829 forwarded requests completed. No profile opted into
`transient_retries`.

The campaign ran under a fresh dedicated host lease and registry selected with
`--lock-file`; it neither read nor resolved the shared per-user registry. The
empty dedicated registry was checked against the 822-record campaign ceiling and
the 8192-record limit before dispatch. The campaign charged 676 container
launches and 90 network creations, below the frozen 724/98 ceilings. All 763
registered resources (673 containers and 90 networks), the disposable
authorities and private stores were independently confirmed absent. Retained
evidence had zero selected-key matches and original credential-store metadata
was unchanged.

All 18 coding implementations and reviewer reports were independently read with
exact hashes and protected inputs unchanged, and every reviewer had read the
exact final implementation. The inspection also ran each of the 17 distinct
implementations, in an isolated host Python process, against an independent
reference written from the task specification: 20,051 inputs each, with no
mismatch. Reviewer prose included advisory inaccuracies and is not approval or a
measurement of model-review quality; generated fixture code was not promoted.

The pull requests merged for this release (24 to 31) have no completed automated
exact-head review. The configured reviewer returned only insufficient-quota
notices, and the maintainer explicitly waived that requirement for each merge
after the remaining review gate passed: no unresolved threads, pending review
requests or status checks.

These measurements retain their executable, harness and frozen inputs. The
4.10.0 version metadata, documentation and manifest update changed package
identity while preserving the tested executable and fixture bytes.

## Historical 4.9.1 release campaign

On 9 November 2026, a fresh frozen native ARM64 campaign at executable head
`51f113454d6950c73461b4ddbcc888d3281032b6` passed all 110 planned cell oracles
for Pi 1.2.0. Its 78 real-model positive cells passed; 32 scripted fault oracles
established the expected stop, recovery and pending-cell behavior. Actual Pi
execution comprised 146 process segments: 120 real-model and 26 explicitly
scripted segments. No automatic campaign retry occurred. The campaign selected
only Pi 1.2.0; Pi 0.87.1 is not requalified by this release.

It repeated the [4.9.0 campaign](#historical-490-release-campaign) on the
release code. The collections, live profiles, reasoning request and resource,
time, launch and registry ceilings were the same; only per-campaign authority
identifiers differed. Collections A and B passed, as did the two exact ARM64
image admissions (core and browser), the sandboxed DOM gate, token-bound
routing/redaction, revocation, one-slot quarantine, physical overlap with FIFO
admission, cancellation, owner-loss recovery and the predecessor-format oracle.
The campaign took about 90 minutes of its 7 hour 28 minute ceiling. The scope
limits recorded for 4.9.0 apply unchanged: these observations do not establish
distinct-backend/model/API-protocol compatibility, provider/account
independence, server-wide concurrency, performance improvements or live
downstream application acceptance.

Both images were built from the 4.9.1 recipe, which installs the pinned upstream
`fd` 10.5.0. Pi's `find` tool ran offline in them, and all 62 calls in the
campaign succeeded, all in coding reviewer stages; in the 4.9.0 campaign all 41
calls had failed. (Earlier text gave 88 and 56: those counts included calls
reached a second time through retained `latest` run links.) The
repeated-tool-call guard stopped no stage: in every segment with an analyzed
trace, the longest run of identical consecutive tool calls was at most one. No
gateway rejected an active token. Apart from the scripted routing check, which
forces an incomplete response on purpose, all 38 gateway receipts reported no
uncertain request, and all 830 forwarded requests completed. No profile opted
into `transient_retries`.

The campaign ran under a fresh dedicated host lease and registry selected with
`--lock-file`; it neither read nor resolved the shared per-user registry. The
empty dedicated registry was checked against the 822-record campaign ceiling and
the 8192-record limit before dispatch. The campaign charged 676 container
launches and 90 network creations, below the frozen 724/98 ceilings. All 763
registered resources (673 containers and 90 networks), the disposable
authorities and private stores were independently confirmed absent. Retained
evidence had zero selected-key matches and original credential-store metadata
was unchanged.

All 18 coding implementations and reviewer reports were independently read with
exact hashes and protected inputs unchanged, and every reviewer had read the
exact final implementation. The inspection also ran each of the 10 distinct
implementations, in an isolated host Python process, against an independent
reference written from the task specification: 20,051 inputs each, with no
mismatch. Reviewer prose included advisory inaccuracies and is not approval or a
measurement of model-review quality; generated fixture code was not promoted.

Three earlier attempts the same day, at executable head
`84dc7eff6530c6fd583c329487b9f593af495c82`, were blocked and not resumed. Each
retains its own identity, outcome and unrun cells.

- **Model loop.** The first stopped in collection B, after collection A had
  passed. A read-only reviewer read the right files, then repeated one identical
  `ls` call until its 12-turn limit, and the harness failed that positive cell
  closed. The new repeated-tool-call guard ends such a stage sooner, with an
  explicit reason; it does not make the stage pass.
- **Provider stall.** The second stopped in the first batch of collection A. The
  model server accepted a request, streamed nothing for about 150 seconds and
  closed the stream without a finish reason. The gateway could not prove the
  abandoned request had stopped, so it quarantined its slot and the run failed
  closed. Direct endpoints can now opt into bounded transient retries; indexed
  bindings still quarantine.
- **Gateway race.** The third stopped in collection B, after collection A had
  passed again. The campaign's own gateway answered an implementer's request with
  `401 unauthorized` 56 ms after another trial's release rewrote the active-token
  file, although the implementer's token stayed active. On Docker Desktop for
  macOS, a host atomic replacement of a bind-mounted file briefly looks missing
  inside the container, and the gateway treated that gap as invalid state. It
  now waits up to about 100 ms to observe the replacement. This runner change,
  with the guard and retry changes, required the fresh campaign above.

The pull requests merged for this release (20 to 23) have no completed automated
exact-head review. The configured reviewer returned only insufficient-quota
notices, and the maintainer explicitly waived that requirement for each merge
after the remaining review gate passed: no unresolved threads, pending review
requests or status checks.

These measurements retain their executable, harness and frozen inputs. A later
fix to two maintainer tests changed nothing the campaign ran. The 4.9.1 version
metadata, documentation and manifest update changed package identity while
preserving the tested executable and fixture bytes.

## Historical 4.9.0 release campaign

On 8 November 2026, a fresh frozen native ARM64 campaign at executable head
`9a80496eaa13615ed0d16a5501952d6d610ef62a` passed all 110 planned cell oracles
for Pi 1.2.0. Its 78 real-model positive cells passed; 32 scripted fault oracles
established the expected stop, recovery and pending-cell behavior. Actual Pi
execution comprised 146 process segments: 120 real-model and 26 explicitly
scripted segments. No automatic campaign retry occurred. The campaign selected
only Pi 1.2.0; Pi 0.87.1 was deferred and is not requalified by this release.

Collection A covered indexed single/serial selection, per-stage role assignments,
legacy saved/explicit endpoints, serial experiments and homogeneous parallel
execution. Collection B covered indexed parallel coding/review, built-in and
reviewed fixture lookup, scoped disposable application credentials and sandboxed
browser tasks, followed by all eight fault lanes. Two exact ARM64 image
admissions (core and browser), the sandboxed DOM gate, token-bound
routing/redaction, revocation, one-slot quarantine, physical overlap with FIFO
admission, cancellation and owner-loss recovery passed. The predecessor-format
oracle again accepted schema 1 and rejected schema 2 with one-record witnesses.

The two live profiles used separate explicit store references against the same
retained backend and model, with reasoning requested at the low level; the model
and reasoning request match the 4.5.0 campaign. These observations qualify the
implemented Chat Completions adapter within the recorded scope; they do not
establish distinct-backend/model/API-protocol compatibility, provider/account
independence, server-wide concurrency, performance improvements or live
downstream application acceptance.

Resource and time ceilings matched the 4.5.0 campaign: 2.5 CPUs, 3328 MiB RAM and
1152 PIDs in aggregate, with equal memory+swap; two workers at 1 CPU/1536 MiB/512
PIDs; broker and disposable authority at 0.25 CPU/128 MiB/64 PIDs each; and one
cooperating inference slot. Positive stages retained 12 turns, 600 seconds and
128,000 total reported tokens; reply cap was 8192, queue/upstream deadlines
180/180 seconds and preflight request/container ceilings 360/390 seconds. The
whole ceiling was 7 hours 28 minutes; the campaign took about 90 minutes. The
retained model deployment's CPU/GPU/RAM limits remain unknown.

The campaign ran under a fresh dedicated host lease and registry selected with
`--lock-file`; it neither read nor resolved the shared per-user registry. The
empty dedicated registry was checked against the 822-record campaign ceiling and
the 8192-record limit before dispatch. The campaign charged 676 container
launches and 90 network creations, below the frozen 724/98 ceilings. All 763
registered resources (673 containers and 90 networks), the disposable
authorities and private stores were independently confirmed absent. Retained
evidence had zero selected-key matches and original credential-store metadata
was unchanged.

All 18 coding implementations and reviewer reports were independently read with
exact hashes and protected inputs unchanged, and every reviewer had read the
exact final implementation. The inspection also ran each distinct
implementation, in an isolated host Python process, against an independent
reference written from the task specification: 20,051 inputs each, with no
mismatch. Reviewer prose included advisory inaccuracies and is not approval or a
measurement of model-review quality; generated fixture code was not promoted.
Pi's built-in `find` tool failed in most reviewer stages because the supplied
image has no `fd`; reviewers fell back to `ls` and `grep`.

Two earlier attempts the same day, at executable head
`41263aee5bdf3a5cf472b23ada3f2fe616aa3779`, stopped in collection A and were not
resumed. The first, with a different model, stopped when a standalone positive
invocation failed. The second stopped when a completed run was recorded as
`cleanup_error`: removing an exited container on a loaded Docker daemon took
longer than the old 5-second per-call bound. Post-exit cleanup now has its own
60-second window with at most 30 seconds per Docker call, and that runner change
required the fresh campaign above. The earlier attempts retain their own
identities, outcomes and unrun cells.

The pull requests merged for this release (15 to 19) have no completed automated
exact-head review. The configured reviewer returned only insufficient-quota
notices, and the maintainer explicitly waived that requirement for each merge
after the remaining review gate passed: no unresolved threads, pending review
requests or status checks.

These measurements retain their executable, harness and frozen inputs. The later
4.9.0 version metadata, documentation and manifest update changed package
identity while preserving the tested executable and fixture bytes.

## Experimental operation SDK

The fixed-operation SDK is experimental source functionality with fixture-only
integration checks. Its first execution profile is Linux ARM64 CPython 3.12.13
in a read-only container. Caller, SDK and private objects share that namespace;
guest observations establish no native macOS custody. Source tests, temporary
fake-value operations and unchanged-document validation do not qualify real
credential delivery, model/browser execution or owner-history recovery. See the
[SDK contract and limits](references/OPERATION-SDK.md).

## Experimental 4.8.0 owner-proof scope

Version 4.8.0 prepared a new versioned retained-owner proof method, cohort and
read-only consumer contract. It was an experimental candidate. The source
implemented closed original-evidence validation, fresh metadata-only native
gates, descriptor-bound owned-file discard, immutable publication and passive
replay. Its conformance and fault checks use synthetic temporary histories.

The enabled production source identity is the reviewed artifact-diagnostic
family for `diagnostic_disposable_v1`. The `standard_workspace_v1` interface and
synthetic vectors do not register a real standard-workspace producer. Unlisted
families, missing original guard CID/workspace custody/waits, unclassified retained
files and unsupported authority still deny. Current filesystem observations
cannot replace absent original facts.

No real legacy owner cleanup, new SDK proof-read policy or downstream integration
has been qualified for this candidate or 4.9.0 to 4.12.0; none of their
release campaigns exercised them. Exact final native/ARM64 Docker artifact
checks and any real owner pilot/replay remain separate release gates. Earlier live measurements
below retain their original executable/configuration identities; they are not
evidence for the changed runner. No campaign is resumed or repaired.
See the [compatibility boundary](references/OWNER-CLEANUP-COMPATIBILITY.md) and
[reader contract](references/APPLICATION-OWNER-READER.md).

## Historical experimental 4.6.0 application-client scope

Version 4.6.0 adds compiled typed API/browser participants, helper-owned
credentials and automatic evidence, independent completion contracts, and
centrally accounted native tool budgets with reporting reserves. Contracts cover
Pi 0.87.1 and 1.2.0 on native ARM64. This is an experimental implementation with
**partial native qualification**; it is not a fully native-qualified release.

Offline regressions, extracted-package checks and independent source review
establish only their recorded implementation/package scope. Historical native
preflight, controlled and API observations stay attached to their original
source, runner, image, model and configuration. They are not new measurements
for the current executable. The older indexed, parallel and migration evidence
below keeps its original dates and limits.

Authenticated browser workflow acceptance remains unqualified. Affected runtime
ownership, credential cleanup and upstream-termination uncertainty must still
block admission until the actual selected scope satisfies its existing gates.
Source fixes, engineering closure and release preparation do not clear old
uncertainty or authorize another diagnostic, retry, report repair or continuation.
No native Docker/Pi/model diagnostics were run for that 4.6.0 release preparation.

That 4.6.0 release preparation changed version metadata and documentation while
preserving the executable and fixture bytes reviewed in merged main at
`7fe1dc3adc5e26239990f36ceb35e1943348692f`. Repackaging changes package identity;
it does not expand runtime or parent-discovery qualification. Use the normal
environment, image, resource and sensitive-cleanup gates before any live use.

## Historical 4.5.0 indexed inference campaign

On 15 October 2026, a fresh frozen native ARM64 campaign at executable head
`a81eec954245db962110dc4277502e6d7b25fa66` passed all 220 planned cell oracles for
Pi 0.87.1 and 1.2.0. Its 156 real-model positive cells passed; 64 scripted fault
oracles established the expected stop, recovery and pending-cell behavior. Actual
Pi execution comprised 292 process segments: 240 real-model and 52 explicitly
scripted segments. No automatic campaign retry occurred. Earlier failed or
interrupted attempts retain their own identities, outcomes and unrun cells.

Collection A covered indexed single/serial selection, per-stage role assignments
and legacy saved/explicit endpoints, serial experiments and homogeneous parallel
execution. Collection B covered indexed parallel coding/review, built-in and
reviewed fixture lookup, scoped disposable application credentials and sandboxed
browser tasks, followed by all eight fault lanes on each release. Four exact
ARM64 image admissions, two sandboxed DOM gates, token-bound routing/redaction,
revocation, one-slot quarantine, physical overlap and bounded admission passed.
The predecessor-format oracle used paired one-record witnesses: schema 1 was
accepted and schema 2 rejected independently of the predecessor's inventory cap.

The two live profiles used separate explicit store references against the same
retained backend and model. Controlled routing fixtures separately observed
distinct routes and authorities. These observations qualified the implemented
Chat Completions adapter within the recorded scope; they do not establish real
distinct-backend/model/API-protocol compatibility, provider/account independence,
server-wide concurrency, performance improvements or live downstream application acceptance.

The aggregate Docker ceiling was 2.5 CPUs, 3328 MiB RAM and 1152 PIDs, with equal
memory+swap: two workers at 1 CPU/1536 MiB/512 PIDs each, plus broker and disposable
authority at 0.25 CPU/128 MiB/64 PIDs each. All routes shared one cooperating
inference slot. Positive stages retained 12 turns, 600 seconds and 128,000 total
reported tokens; reply cap was 8192, queue/upstream deadlines 180/180 seconds and
preflight request/container ceilings 360/390 seconds. Infrastructure allowed
16 active plus 4 cleanup minutes; collections A/B allowed 3/4 hours, cleanup
4 minutes after each, and the whole ceiling was 7 hours 28 minutes. The retained
model deployment was unchanged and its CPU/GPU/RAM limits remain unknown. Older
host clients were kept quiesced. The finite 8192-record host metadata contract and
conservative campaign headroom were checked before dispatch; history was retained.

The campaign charged 1341 container launches and 180 network creations, below
the frozen 1437/196 ceilings. All 1518 registered resources (1338 containers and
180 networks), three disposable authorities and private stores were independently
confirmed absent. Retained evidence had zero selected-key matches and original
credential-store metadata was unchanged. All 36 coding implementations and
reviewer reports were independently read with exact hashes and protected inputs
unchanged. Root also read every distinct implementation without executing generated
code on the host. Reviewer prose included advisory inaccuracies and is not approval
or a measurement of model-review quality; generated fixture code was not promoted.

These measurements retain their original executable, harness and frozen inputs.
The later 4.5.0 version metadata, documentation and manifest update changes
package identity while preserving tested executable and fixture bytes. Offline regressions and extracted
package checks remain separate evidence. See
[INFERENCE-ENVIRONMENTS.md](references/INFERENCE-ENVIRONMENTS.md) for selection,
authorization, private/public outputs and recovery boundaries.

## Historical 4.4.0 parallel campaign

On 14 October 2026, a fresh frozen native ARM64 collection passed all 124
planned cell oracles across Pi 0.87.1 and 1.2.0. All 60 real-model positive cells
passed across overlapping coding/review, built-in/fixture lookup, disposable
application credentials and local browser trials. The collection used 172 actual
Pi process segments: 120 real-model segments and 52 segments with explicitly
scripted fault responses. The 64 planned negative cells established expected
stop/recovery behavior across eight fault lanes per release; they are not
additional autonomous model successes. No automatic retry occurred within this
completed collection. Earlier failed/interrupted attempts retain their original
identity, outcomes and unrun cells.

Four exact-release ARM64 image admissions, both sandbox-enabled DOM gates,
gateway/token routing, actual two-container overlap, FIFO third-worker admission,
cancellation and owner-loss recovery passed. Each worker was capped at 1 CPU,
1536 MiB RAM and 512 PIDs; gateway and disposable authority each used 0.25 CPU,
128 MiB and 64 PIDs. The aggregate ceiling was 2.5 CPUs, 3328 MiB and 1152 PIDs,
with memory+swap equal to memory and one cooperating inference request. Positive
stages used 128,000 total reported tokens, 12 turns and 600 seconds; reply cap was
8192, queue/upstream deadlines 180/180 seconds and model-list preflight ceilings
360/390 seconds. Infrastructure, collection and cleanup ceilings were respectively
20 minutes, 4 hours and 4 minutes. The existing model deployment was unchanged;
its CPU/GPU/RAM limits remain unknown. Older host clients were kept quiesced under
the explicitly selected registry-aware cohort.

All 798 registered resources (689 containers and 109 networks), the disposable
authority and private stores were independently confirmed absent. Known application
and inference-key scans found no retained matches; the original model store was
unchanged. All twelve coding fixture diffs and reviewer reports were inspected,
with protected specification/test/scorer bytes unchanged and independent checks
passing. Reviewers were static-only; minor prose reasoning errors were resolved
against the correct implementation and protected oracle. Their prose does not
establish approval or model-review quality, and generated fixture code was not
promoted into this package.

These measurements retain their original executor, harness and frozen inputs.
The later qualification-note update and repackaging change package identity but
leave the tested executable and fixture bytes unchanged. Offline regressions
separately cover cumulative DNS/address/TLS and response deadlines, strict final
chunk/trailer framing, SDK storage opt-out, redaction, queue expiry/cancellation,
atomic registry observation and unchanged serial behavior. This qualifies the
explicit experimental two-trial executor within its recorded image/model/resource
scope. Live downstream application workflows/actors, arbitrary integrations, additional workers,
server-wide concurrency and performance improvements remain separate claims.


## Evidence scope

Version 4.3.0 added reviewed contracts for Pi 0.87.1 and 1.2.0, with offline
admission, cancellation, profile, continuation and historical-reading tests.
The native migration matrix is separate from these fixtures. Pending or failed
native cells do not qualify a release; partial observations cannot replace complete
collection. Private configuration and evidence remain retained locally.

On 13 October 2026, a fresh frozen migration collection completed all 60 cell
oracles and 90 registered Pi process segments for 0.87.1 and 1.2.0. Four native
ARM64 image admissions and two sandboxed DOM admissions also passed. The matrix
contains 54 real-model segments across smoke, coding/review, fixture lookup,
disposable application credentials and local browser tasks, plus 36 real Pi
segments with explicitly scripted protocol/fault responses. Negative-oracle
passes establish the required stop/cleanup behavior, not autonomous model success.
All primary repetitions passed, all six coding reviewer reports were inspected,
and owned-container/network/private-store cleanup was confirmed. No automatic
retry occurred within the completed collection; earlier blocked attempts remain retained.

These native measurements retain their original runner identity. Later parent
review-gate and admission-diagnostic corrections have separate offline regressions,
including actual same-user lease exclusion/release and rejected CLI dispatch.
Worker/release/profile contracts, qualification harness and task inputs remain
unchanged; the parent sources and aggregate package/runner provenance differ.
Those corrections do not create a new native measurement or authorize execution
of old frozen experiments under the new identity. These historical serial measurements do not establish parallel qualification.

The exact images used Node 24.21.0 and, in the browser lane, Chromium 155.0.8059.39
with the pinned chromium-userns policy and sandbox enabled. Core workers used
1 CPU/2 GiB/256 PIDs; browser workers used 2 CPUs/2 GiB/512 PIDs, with one stage
at a time and equal memory+swap. The existing model deployment was unchanged;
its CPU/GPU/RAM limits remain unknown. This qualifies the recorded executor,
image/model/configuration scope, not live downstream application acceptance or arbitrary models.

| Capability | Observed evidence | Limit |
|---|---|---|
| Core executor and controls | Native ARM64 Docker and real Pi 0.87.1 traces observed on macOS Apple Silicon, 7 October 2026 | Exact recorded image/model/configuration only |
| Pi 0.87.1/1.2.0 migration | Fresh complete native ARM64 matrix, 13 October 2026: exact release admission/settings, ordered tools/settlement, coding/review, fixture selection, scoped credentials, sandboxed browser tasks and all eight fault cases per release | 60 finite cell oracles/90 segments; scripted responses and real-model observations remain separate |
| Application comparisons | Fresh scored trials, deliberate failures, cancellation, resume and explicit retries | Finite cases and repetitions; no performance improvement or significance claim |
| Fixture lookup integration | Real registration, active tool selection, paired calls, independent scores, read-only assets and cleanup | Only the bundled declared profile; arbitrary integrations unsupported |
| Host admission and stop policy | Native ARM64 checker writes/denials and real controller crash/retry checks, 8 October 2026 | Executor outcomes are synthetic; no new Pi/model measurement |
| Application credential delivery | Offline secure-store/redaction regressions and fresh native Pi trials on both releases with isolated A/B/unassigned stages, independent disposable HTTP actor/effect readback, contamination stops and cleanup | Disposable authority and exact recorded configuration; live downstream application remains unqualified |
| Sandboxed ARM64 browser admission | Native Chromium 154.0.8037.92 DOM/JS and observed Namespace/PID/network/seccomp-BPF state under the pinned chromium-userns policy, 12 October 2026 | Exact image sha256:48f4d11fb94abe894ca21420534652412c742440848bdc998dc3b19d8258b031 and Docker 29.8.1/kernel 7.0.14-linuxkit; no downstream application login/OIDC/API or new Pi participant qualification |
| Packaging | Complete extracted manifests, resource hashes, offline regression suite and named-root standards validation | Structural/offline checks do not prove live execution |
| Parent discovery | 27 December 2026, a package of the commit that 4.12.0 qualified: Claude Code 2.1.326, Codex CLI 0.177.3 and Antigravity CLI 1.5.31 each listed the skill, read `SKILL.md` and ran `validate-plan` in one session whose request named the skill | No claim that a program picks the skill by itself; command line programs only, not the apps or IDEs |
| Earlier parent observations | Codex CLI 0.144.6 for the 4.0.1 entry; Antigravity CLI 1.2.9/1.3.1 for earlier entries; documented GUI layouts | Those entries only; desktop apps and IDEs unqualified |

The credential/browser implementations and review corrections in 4.1.0/4.2.x
changed runner bytes. Their historical evidence stays attached to its original
executor. The fresh 4.3.0 matrix above establishes only its recorded scope;
credential-bearing application campaigns still require project-level acceptance.

Historical execution evidence remains attached to its original source, runner,
image, model, experiment and date. Documentation cleanup and repackaging do not
create new model measurements or requalify a different image/server. Preparing
new experiments is required when runner bytes change; old frozen experiments are
never resumed under a different executor identity.

## Safety and correctness contracts

In-place admission scans the entire mounted tree without following links,
including excluded directories. Symlinks, multiply linked regular files and
inspection errors block writable admission. Snapshot exclusions and filtered
change inventories remain separate. The host lease assumes cooperating writers;
it cannot prevent arbitrary hostile concurrent host mutation.

Stop policy is derived from all validated sealed attempts after cleanup. A
successful diagnostic retry cannot erase a previous stop condition or reopen
pending cells. Explicit cancellation, known cleanup and continue-policy resume
retain distinct behavior.

Each case/variant pair receives a deterministic, collision-checked UUID plan path.
Repetitions share only their own pair’s plan. Reporting accepts unambiguous legacy
plans; ambiguous, escaping or missing plan ownership rejects without rewriting
historical inputs.

Exports reject destinations inside the package before any manifest, archive or
installation write. All layouts carry complete resources. The entry uses standard
name/description frontmatter, with English language declared in the body and
package metadata.

## Unqualified capabilities

Application browser flows, comprehensive WebGL tests, native AMD64 execution,
forced live OOM, image input, broader child integrations and automatic skill
selection by a parent program remain unqualified. On native AMD64 the core image
is verified in CI with a scripted model, which is no qualification. Pi 0.87.1
was not requalified for 4.9.0 to 4.12.0, Pi 1.2.0 was deferred for 4.10.0 to
4.12.0, and Pi 1.5.2 was not requalified for 4.12.0. Requested or observed
reasoning/sampling settings do not establish server enforcement, weights
identity, deterministic replay or inference timing. Container resource limits do
not cap the model server or unrelated host processes.

Pi's built-in `find` tool needs `fd` and cannot download it in offline runs.
Images built from the 4.9.0 recipe or earlier have no `fd`, so `find` reports
`fd is not available and could not be downloaded`; in the 4.9.0 campaign,
reviewers fell back to `ls` and `grep` and completed. From 4.9.1 the supplied
recipe installs a pinned upstream `fd` 10.5.0 instead: Debian bookworm's
`fd-find` (8.6.0) predates `--no-require-git`, which `find` passes outside git
repositories. The 4.9.1 to 4.12.0 release campaigns used it natively on ARM64;
the AMD64 build is unqualified: CI only installs and starts it. A reused image
keeps its own tools, so grant `ls` and `grep` with `find` unless the image
provides `fd` 8.7.0 or later.

Read [SECURITY.md](references/SECURITY.md), [PI-COMPATIBILITY.md](references/PI-COMPATIBILITY.md)
and [VALIDATION.md](VALIDATION.md) for operational requirements and evidence limits.
