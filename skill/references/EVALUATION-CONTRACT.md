# Evaluation contract

The runner evaluates frozen application cases with independent scoring and
explicit ownership of evidence. [TEST-CONTRACT.md](TEST-CONTRACT.md) describes
the coding workflow; [PROJECTS.md](PROJECTS.md) describes project discovery
and isolation.

## Scope

Host prerequisite diagnostics may report `python-version` when the host is
below the documented Python 3.12 floor.

The runner evaluates a small application through reviewed CLI/API commands, with
fresh snapshots, serial Pi trials, an independent key-free deterministic scorer,
fixed finite budgets and the exact selected model. Start with the bundled Python
slug task, immutable input cases and a parent-held scorer. Collect task success,
assertion score, invocation validity, elapsed time and reported usage; unknown
usage remains null. Experiments freeze the intended case/variant/repetition matrix.
No scheduler, dashboard, server management or model fallback. Retries are never
automatic unless a direct endpoint opts into bounded `transient_retries` for
provider transport errors, and every such attempt stays in the trace (see
[PI-COMPATIBILITY.md](PI-COMPATIBILITY.md#transient-provider-retries)).

The separate optional integration track uses one reviewed Pi extension providing
a `fixture_lookup` tool. It reads a fixed, read-only fixture table and returns a
structured value; it has no shell, network or write capability. Compare it with
a built-in `read` baseline on the same lookup/application cases and budgets. A
load receipt alone is insufficient: traces must show its registered tool name,
arguments, paired successful result and independent assertion of the resulting
artifact. Application baselines do not
depend on this track. No child-discovered assets or nested agents are enabled.

## Identities, ownership and versions

Identifiers are parent-generated opaque UUID strings, never user paths or child
values. Names are display labels. The containment relationships are:

- `experiment_id` → `trial_id`: one intended case/variant/repetition cell, including
  cells never executed. Store `case_id`, `variant_id`, zero-based `repetition` and
  the immutable `configuration_digest` in the matrix.
- `trial_id` → `attempt_id`: `attempt_index` starts at 1. An
  explicitly authorized fresh retry has `retry_of_attempt_id`, index 2 or higher and a new
  snapshot/session. The primary attempt is the first one that was not blocked before its agent
  started, or attempt 1 if all were; read `primary_attempt_id` instead of assuming index 1. No
  other retry replaces it. Standalone
  schema-1 execution has null experiment/trial fields, not fabricated trial data.
  Authorizing a fresh retry alone does not mark it assisted; changed prompts,
  steering, patches or budget changes do. A configuration change requires a new
  trial/configuration instead of pretending it is the same retry.
- `attempt_id` ↔ `run_id`: one run executes one attempt, possibly multiple planned
  stages. Each stage has its own `stage_id`; each actual Pi process has its own
  `segment_id`, ordinal, session identity and trace/process artifact references.
  An authorized continuation links `continues_segment_id` in that stage. A scorer
  is a separate stage and never supplies missing agent evidence.

Run-result schema 2, stage-record schema 2, control-command schema 2 and
acknowledgement schema 2 are separate from experiment and scorer-result schema 1
in distinct document types. Readers dispatch by document type and schema, reject
unknown major schemas for execution, and may expose raw unsupported records for
inspection. Optional additive fields cannot change enum/ownership semantics.
These version numbers do not bump schema-1 plans or endpoint files.

A parent-owned stage descriptor outside every child-writable mount fixes the
run/attempt/stage IDs, workspace path/mode, control sources, writable outbox,
stage kind, access and original limits. Lifecycle updates are separate revisions:
`pending → running → stopping → stopped → finalized`, or
`pending → stopped → finalized` if never launched. `stopped` requires a cleanup
observation; uncertain cleanup is recorded explicitly and forbids scoring.
Finalized stages reject execution controls. Parent metadata, not child heartbeat,
selects paths, limits, stage routing and lifecycle state. The filesystem and
mount requirements are described in [SECURITY.md](SECURITY.md); this contract
alone provides no write-confinement proof.

Control commands contain schema, command ID, run/attempt/stage/segment target,
kind (`steer`, `patch`, `extend_budget`, `continue`), creation time, expected
stage/budget revision and payload digest. Reject missing/ambiguous/wrong targets,
stale revisions, malformed/nonfinite limits and stopped/finalized mutations.
Continuation is allowed only through the recovery transition described below.
Budget changes preserve original/effective limits, use a host-owned elapsed-time
deadline and record finite before/after values; cleanup grace is separate.
No comparison of host and Docker-VM monotonic clock origins is permitted.

Append-only parent intervention records contain `intervention_id`, command ID,
IDs/revisions, UTC timestamps, requested/accepted/rejected/applied transitions,
reason, authorization source and patch hashes or before/after limits. Child
acknowledgements echo IDs/revision with observed status/time and remain untrusted
observations: they cannot grant authority or establish host patch application.
An accepted execution-affecting intervention marks the attempt `assisted`, even
when delivery/application is unverified. Rejected requests and read-only status
inspection do not. Scorer/oracle changes require a new configuration and trial;
they cannot be accepted as patches to an existing trial's acceptance contract.
No secrets, raw keys or private endpoint URLs belong in intervention history.

## Outcomes and exit mapping

Each attempt has independent fields. Never infer one from another:

| Field | Values and meaning |
|---|---|
| `infrastructure.status` | `ready`, `failed`, `not_started`; failures carry reason and phase, and an unexpected error also `error_class` |
| `invocation.status` | `not_started`, `verified`, `invalid`, `recovered`; verified requires all planned Pi stages cleanly validated |
| `termination.reason` | `not_started`, `completed`, `process_error`, `timeout`, `turn_limit`, `token_limit`, `repeated_tool_call`, `log_limit`, `oom`, `interrupted`, `cancelled`, `cleanup_error`; interrupted is an authorized steering/recovery stop, cancelled is explicit user cancellation; preserve per-segment reasons and actual process exit codes separately |
| `scoring.status` | `not_started`, `completed`, `error`, `skipped`, `cancelled`; use reason codes for skipped/error/cancelled |
| `task_result.status` | `pass`, `fail`, `partial`, `unknown`; unknown when no valid scorer result exists |
| `assistance.status` | `autonomous`, `assisted`; list authorized intervention IDs |
| `protected_inputs.status` | `unchanged`, `changed`, `unknown`; changed/unknown disqualify a clean result |

`recovered` means the final continuation completed under the recovery rule; it
does not turn earlier invalid/aborted segments into verified ones. Cleanup error
takes precedence as the attempt-level termination reason; retain the originating
timeout/error/cancellation in segment records and `termination.trigger`. Explicit
user cancellation takes precedence over ordinary process-error classification.
Successful cleanup after a timeout does not change `timeout` to `completed`.

`repeated_tool_call` means the stage completed more than five consecutive
identical tool calls: same tool, canonical arguments, result text and error
flag, so the agent was receiving no new information. The worker stops Pi on the
sixth; the parent recounts the retained trace before classifying the stop, and
turn and token limits keep precedence. The guard only ends a stalled stage
sooner; it never turns a failed stage into a pass. For a model that tends to
loop, an endpoint `sampling.repetition_penalty` or a higher reasoning level may
help; both are recorded as requested values without server enforcement.

Result `status` and CLI exit are derived in this order at finalization:

| Condition | Status | Exit |
|---|---|---|
| Explicit user cancellation (including during scoring) | `INTERRUPTED` | 2 |
| Infrastructure/preparation prevents any planned agent launch | `BLOCKED` | 2, or 3 for a missing key or 70 for an unexpected runner exception |
| Infrastructure fails after launch; termination other than completed; invocation invalid/not_started; protected inputs changed/unknown; scoring other than completed; task fail/partial/unknown | `FAIL` | 1, or 70 for an unexpected runner exception |
| All remaining gates pass, invocation recovered | `RECOVERED` | 1 |
| All remaining gates pass, assistance assisted | `ASSISTED` | 1 |
| Infrastructure ready, every planned invocation verified, completed normally, autonomous, inputs unchanged, scoring completed and task pass | `PASS` | 0 |

`RECOVERED`/`ASSISTED` deliberately return 1 so consumers treating zero as a clean
autonomous success cannot accidentally accept assisted results. A retry may earn
its own PASS/0 but cannot change the primary outcome or denominator. Result and
verdict `exit_code` carry the orchestration exit. Segment and process records
carry child statuses such as worker timeout 124 and Pi's actual exit code.
A command-only check can satisfy mechanical schema-1
acceptance with exit 0 under a declared scorer adapter, but has null score/test
counts and cannot supply numeric quality or test-discovery claims.

## Verdict for callers

A program that drives the runner reads one field. `result.json`, and
`summary.json` once the run is sealed, carry `verdict`, derived once at
finalization after `status`, from recorded fields and retained trace evidence
only, never from text in a log. It adds to the record: no field above, no
status value and no exit code changes. `status` prints it as one line
(`Verdict: ...`) for a sealed run.

| Field | Values |
|---|---|
| `schema` | 1 |
| `outcome` | one of the closed list below |
| `attribution` | `none`, `model`, `endpoint`, `configuration`, `infrastructure`, `operator` |
| `phase` | `admission`, `image`, `preflight`, `setup`, `agent`, `check`, `cleanup`; null for a pass |
| `stage` | the label of the stage the outcome was derived from, or null |
| `reason` | the reason code or the termination reason the outcome was derived from |
| `exit_code` | the record's `exit_code`, repeated |

| Attribution | Outcomes |
|---|---|
| `none` | `pass`, `pass_recovered`, `pass_assisted` |
| `model` | `check_failed`, `agent_incomplete`, `protected_input_changed`, `turn_limit`, `token_limit`, `repeated_tool_call`, `agent_timeout`, `log_limit` |
| `endpoint` | `endpoint_unreachable`, `endpoint_auth_failed`, `endpoint_error` |
| `configuration` | `setup_failed`, `out_of_memory`, and `blocked` for the reasons listed as configuration below |
| `infrastructure` | `infrastructure_fault`, and `blocked` for every other reason |
| `operator` | `cancelled` |

What a caller does with it:

| Attribution | Action |
|---|---|
| `model` | give the task to another model, or change the task |
| `endpoint` | try again later with the same model, a bounded number of times; after `endpoint_error`, first ask `preflight` what is wrong; for `endpoint_auth_failed`, stop and report |
| `infrastructure` | try again later with the same model, a bounded number of times, only when `infrastructure.reason` is a [reason that passes by itself](AUTOMATION.md#infrastructure-reasons); for any other reason, stop and report |
| `configuration` or `operator` | stop and report |

Precedence, first match wins:

| Row | Outcome and phase | Condition |
|---|---|---|
| 1 | `cancelled` | `termination.reason` is `cancelled`; the phase is where the run was |
| 1a | `blocked` or `infrastructure_fault`, in the phase of the refused launch | Docker launch evidence confirms a refusal. A confirmed cleanup before any agent ran gives `blocked`; otherwise the verdict is `infrastructure_fault`. The process receipt records any unconfirmed cleanup. |
| 2 | `blocked`; `admission`, `image`, `preflight` or `setup` | no agent stage was launched, and the run was not stopped by one of the stage failures of rows 3 to 6 |
| 3 | `infrastructure_fault`, `cleanup` | a removal was not confirmed in any stage: `termination.reason` or `trigger` is `cleanup_error`, or a stage receipt has `cleanup_confirmed` false |
| 4 | `endpoint_unreachable`, `endpoint_auth_failed`, `endpoint_error`; `preflight` or `agent` | the endpoint preflight failed (before any agent stage, for any reason but `model-not-found` and `context-too-small`), or an agent stage ended without a verified completion on provider errors that the retry policy did not absorb; the reason is `error` |
| 5 | `infrastructure_fault`; `agent` or `check`, or the phase the run was in when its controller was lost | the supervisor lost its controller; the runner failed after launch; a stage receipt carries a supervisor fault (but not the `recovery_error` of a stage that an interrupt stopped); a check command could not be started; a scorer could not be executed |
| 6 | `setup_failed`, `setup` | a setup command ended with a failure |
| 7 | `out_of_memory`; `agent` or `check` | the memory limit killed a stage (`oom`) |
| 8 | `turn_limit`, `token_limit`, `repeated_tool_call`, `agent_timeout`, `log_limit`; `agent` | `termination.reason` is that limit (`timeout` for `agent_timeout`) |
| 9 | `protected_input_changed`, `agent` | `protected_inputs.status` is `changed` |
| 10 | `cancelled`, `agent` | `steer --interrupt` stopped an agent before it had ended, and the run has no verified completion; the reason is `interrupted` |
| 11 | `agent_incomplete`, `agent` | the agent process ended without a verified completion, or a declared completion report is incomplete or invalid |
| 12 | `check_failed`, `check` | a check ran and returned a failing or partial score, or carries the reason `check-target-missing` |
| 13 | `pass`, `pass_recovered`, `pass_assisted` | status `PASS`, `RECOVERED`, `ASSISTED` |

A failed record that no row names is `infrastructure_fault` with the reason
`unclassified`: an unknown failure is never attributed to the model.

Rows 2 to 6 cover runs that can stop before any agent stage. Such a run keeps
status `BLOCKED` and uses the exit in the finalization table. A failed endpoint
preflight and a failed setup command each have exit 2, with an endpoint outcome
and `setup_failed` respectively. `blocked` is the rest, with a preflight that answered
`model-not-found` or `context-too-small`: the server answered, so the endpoint
file or the loaded model has to change. Its phase is taken from
`infrastructure.phase`: `image`, `preflight` and `setup` keep their name and
every earlier phase is `admission`.

A confirmed Docker launch refusal uses the phase and stage listed in
[Container launch refusals](AUTOMATION.md#container-launch-refusals), including `agent` if Docker
refuses the first agent container. If an earlier agent ran and Docker refuses a later agent,
the overall invocation is `invalid` and retains the earlier agent's evidence and attempt count.
The exit code still follows the same status table.

A check that ran and returned a failing score is `check_failed`. A check that
could not run is `infrastructure_fault` with phase `check`: scoring status
`error`, a check that never got a supervisor receipt, or scoring skipped for
`workspace_missing` or `workspace_snapshot_failed`. The one exception is a check
the record gives the reason `check-target-missing`, which is `check_failed`
because the agent removed what the check needs. An unconfirmed removal in a
check stage is row 3 even after a passing score.

Limits of the evidence, stated so that a caller does not read more into an
outcome than was recorded:

- `endpoint_unreachable` and `endpoint_auth_failed` are derived only from a
  recorded reason code (`endpoint-unreachable`, `endpoint-auth-failed`, with
  either separator). A failed preflight without such a code, and every agent
  stage that ended on provider errors, is `endpoint_error`; `chat-failed`,
  `endpoint-redirected`, `endpoint-error` and `preflight-failed` are read as `endpoint_error` too. A preflight
  that fails after an agent stage has run is an endpoint outcome whatever its code. Which stage failed is read
  from the stage rows of `usage_summary`.
- Whether an interrupt stopped an agent is read from the stage receipt
  (`interrupts_applied`) and the trace evidence of its last Pi process. An agent
  whose trace is settled without an abort had ended by itself, whether or not it
  had completed its work. An agent that got the signal, had not ended by itself
  and has no verified completion counts as stopped.
- An interrupt that arrived after the agent had ended by itself is not taken as
  the cause of the outcome. Its message is still recorded as an intervention and
  may start a continuation, so the outcome can be `pass_assisted` (exit 1),
  `pass_recovered` or `infrastructure_fault` (`recovery_error`, when there is no
  session to continue from), and `termination.reason` can still say
  `interrupted`.
- Provider errors of an agent stage are the `error` entries of
  `unsuccessful_messages` in the trace evidence of its last Pi process, less the
  attempts in `provider_retries` when the endpoint allows retries. A model
  server that stops answering without returning an error leaves no such entry;
  the stage ends as `agent_timeout`. For `endpoint_error` in an agent stage, `reason`
  is `error`, the unabsorbed provider stop, rather than the overall run
  termination reason or a later `length` or `aborted` stop.
- The supervisor faults of row 5 are the receipt fields
  `native_tool_budget_error`, `recovery_error`, `observation_error`,
  `budget_error` and `capture_errors`.

### Attribution of a blocked run

`blocked` takes its attribution from `infrastructure.reason` through one closed
table, the column "Attribution" of [REASON-CODES.md](REASON-CODES.md), which lists
every reason code with its meaning and remedy. `configuration` is the caller's
input: plan, project, endpoint, key, image choice and options. `infrastructure` is
the host: Docker, the admission lock, the launch registry, the inference queue and
the runner itself. A reason that is not in the table is `infrastructure`; the four
class names `LabError`, `ScorerError`, `ProfileError` and `JSONDecodeError`, which
records of earlier releases carry for errors without a code, are `configuration`.

`infrastructure.reason`, and the `verdict.reason` taken from it, is always a code
from the table, whatever was raised: a `LabError`, `EnvError`, `SecretError` or
`ControlError` names its own code, and any other exception is mapped by what went
wrong, at the place that raises it: a file the caller names that cannot be read
(a plan, a prompt file, a scorer asset, an agent profile) is that input's code, a
browser policy the profile cannot use is `browser-policy-invalid`, a failed image
build is `image-build-failed`, and a malformed `/models` answer is `endpoint-error`
(`preflight-failed` when the test container of a preflight receives it).
Docker that cannot hold the resource limits is `docker-resources-unusable`, and an
experiment definition that is not valid is `invalid-experiment`.
Ownership or budget accounting that is unavailable is `accounting-unavailable`,
another controller that holds an experiment is `experiment-busy`, and a sealed result
or cleanup state that cannot be trusted is `experiment-state-unsafe`; all three are
`infrastructure`. What the runner did not expect, including an error that carried no
code, is `internal-error`. A class name is never recorded as a reason. For an
`internal-error` that is not a `LabError` or `ControlError` the record also carries
`infrastructure.error_class`, the class name alone and never a message, so that a bug
report still says what was raised. The terminal line for an unmapped `ValueError`
or `OSError` keeps the class after `[internal-error]`. Another unexpected class
prints `INTERNAL [ClassName]: message` with exit code 70. An error that names its
own code prints that code with the outcome, as in `BLOCKED [code]: message` before
launch or `FAIL [code]: message` after an agent ran.
Records of earlier releases, which hold class names as reasons, are still read as
described above. The endpoint reasons are marked `endpoint` in the table but are not
attributed through this section, because row 4 names them before row 2 applies. For a
failure without a remedy of its own, `remedy` is the default remedy of the code.

## Usage summary and run-wide budgets

`result.json` carries `usage_summary`: `"schema": 1` and `stages`, one row for
each stage the runner launched, in launch order. Every row has `stage` (the
label), `kind` (`setup`, `preflight`, `agent` or `check`; the isolation and
browser probes are `preflight`) and `wall_seconds`. An agent row adds `turns`,
`tokens` (`input`, `output`, `total`, and `reported` as true or false) and
`limits` with two views of `timeout_seconds`, `max_turns` and
`max_total_tokens`: `plan`, the values the stage was launched with, and
`effective`, the values after any `extend-budget`. A token count is the sum over
the completed assistant messages of the stage and is given only when the model
server reported it for every one of them; otherwise it is null, never zero, and
`reported` is false. An unrecorded time, turn count or limit is null as well.
The total under `measurement` is unchanged.

`run` accepts `--max-turns`, `--max-total-tokens` and `--agent-timeout-seconds`.
Each replaces the plan's value for every agent stage, within the plan's own
bounds (100 turns, 10,000,000 tokens, 3600 seconds), and the record lists the
ones given under `budget_overrides` with the plan's field names. The plan file
is not rewritten; the run's `plan.json` holds the values used. A value outside
the bounds, a value that breaks a declared native tool budget, and any of the
three options together with `--compiled-plan` are refused before any container
starts, as `blocked` with the reason `budget-override-invalid`.

## Scoring and finalization

The immutable scorer contract fixes ID/version, code and input hashes, argv,
network policy (none by default), finite limits, output schema, score domain,
direction, pass threshold, required assertions, zero-test and all-skipped policy.
Scorer-result schema 1 contains `scorer_id`, `scorer_version`, subject run/attempt
IDs, assertion results, test counts (`discovered`, `passed`, `failed`, `skipped`),
task status and score (null for a command-only adapter). Partial results must be
declared by that scorer; an omitted assertion cannot be silently counted passed.
The MVP uses score [0, 1], higher is better, 1 required to pass, equal weighted
assertions, zero discovered/all skipped = task failure. Scorer error is distinct
from task failure. Malformed/missing output, wrong identity/domain, nonzero scorer
exit or scorer timeout is `scoring.error`, task unknown, score null; retain raw
output as evidence. Even an emitted passing JSON with nonzero exit is an error.

After any attempted agent, stop and confirm all writers terminated, freeze/copy
the scoreable workspace and check protected inputs, then run the independent
scorer even after timeout, budget cutoff, invalid trace or nonzero Pi exit.
Scoring a protected-input violation can be retained diagnostically but is excluded
from attributable comparisons. Missing workspace or uncertain cleanup gives
`scoring.skipped` with `workspace_missing` or `cleanup_unconfirmed` and null score.
Infrastructure blocking all agents gives skipped `agent_not_started`.

Explicit user cancellation stops agents and any active scorer, performs bounded
cleanup and durably writes the available evidence. It never launches another
agent, continuation or scorer by default. If scoring was active, use
`scoring.cancelled`; if it had not started, use `scoring.skipped/user_cancelled`;
if already complete, preserve it. Only an explicit instruction in the active task
authorizing post-cancellation scoring permits a new scorer; record that authority
and keep INTERRUPTED/2. Existing authorization to run a trial is insufficient.

Finalization writes a result even if preparation, launch, scoring, hashing or
cleanup fails. Persist records as each phase completes; seal a final result only
once with finish time and artifact hashes. Unavailable observations remain null
with reasons. Interruption cannot erase prior completed stages. If durable output
itself fails, return nonzero and report its last safe location; never invent a
saved receipt. A sealed run is immutable; later analysis uses a linked record.

Recovery requires parent authorization recorded before a continuation launches.
While unfinalized, a stopped stage may enter a new running revision with a fresh
segment linked to the exact persisted session and prior segment. Validate each
segment independently, including identity and ordering. Earlier completed,
successful required-tool pairs may count toward recovered completion only within
this same stage/session chain; aborted/pending tool calls never count. Every
completed assistant message must retain the selected model/provider identity.
The final segment needs clean lifecycle completion, final stop text, exit 0 and
no pending retry/tool/message. Retain earlier aborts/errors; mark recovered and
assisted. Never validate arbitrary concatenated traces as a clean invocation.
After sealing, any continuation requires a new linked assisted attempt/run.

A check whose working directory no longer exists as a directory in the frozen
workspace (removed, or replaced by a file or by a link that leaves it) is not
started. It is recorded as a failed check: scorer status `error`, reason
`check-target-missing`, a process record with `not_started` and no stage logs
beyond `score.json`. The remaining checks run. The outcome is `check_failed` (see
the verdict rows above), not `infrastructure_fault`.

The scoring copies are working space, not evidence. `score-workspace` is the frozen copy of
`workspace/`, and `score-subject-N` is a full copy of it for check N. Each `score-subject-N` is
removed as soon as the container of its check is confirmed gone (and once its protected paths were
compared): after the check ended, after a check whose directory is missing (it never started), and
after a check that was cancelled when the stage's own record says that its container is gone.
`score-workspace` is removed when scoring has ended, also after a cancellation and also when scoring
failed. A copy that was cut short while it was made (an interrupt, a project that is too large) is removed
as well: no container was started for it. A copy whose container is not confirmed gone stays: a container
may still hold it. `workspace/`, `changes.json` and every log stay; `diff` and `apply` read only `workspace/`,
and scoring after a cancellation makes its own copies from `workspace/`. `run --keep-score-copies`
keeps all of them. The result says what happened under `score_copies`: `kept` (true with the
option), `removed` (names), `failed` (name and errno name) and `stayed`, every copy that is still in
the run directory with its reason: `keep-score-copies`, `cleanup-unconfirmed`,
`cancelled-cleanup-unconfirmed` or `removal-failed`. A copy that cannot be removed never changes how
the run ends; it stays and is named on stderr with what to do: remove it yourself, or fix the cause
and let `runs prune` remove it with the run (a run whose tree `runs prune` cannot read in full is not
removed by it). When an owner proof covers the run directory (a run with an application helper, such as
native tool budgets), the note says to leave the copy and the run as they are instead: later runs under
the same lease check every file of that directory and refuse to start when one of them changed.

`result.json` carries `disk_bytes`, the space the run directory took when it was sealed: the blocks
(512 bytes each, as `lstat` reports them) of every directory, file and link below and including the
run directory, a file with several names counted once, no link followed. It is measured after the
score copies were removed and before `result.json` is written, so it counts neither `result.json`
nor the later rewrite of `summary.json`, and it does not change when files are added to the run later.
It is null when the tree could not be measured.

A run that took defaults from files or the environment records them under `cli_defaults` in `summary.json` and
`result.json` (and in the report of `preflight` and `browser-check`): `keys` has, for each option that the command takes,
its `value` and its `source` (`built-in`, `saved-environment` for a host mapping that `env save --host-gateway` stored, `indexed-inference` for the mapping that a run of indexed inference gives itself,
`user-file`, `project-file`, `config-file`, `environment` or `command-line`) and, as `origin`, the file, the variable or the option; `exclude` lists its patterns, each with the
layer it came from; `resources` also has the `sha256` of the policy that was used when a layer named it (not for a typed `--resources`), and `session` says only `set` (true or
false), never the id. `files` lists every file that was read with its path and SHA-256, `no_defaults` is true under
`PI_LAB_NO_DEFAULTS=1`, and `fixed_by_compiled_plan` the keys that a compiled plan kept. See [Defaults from files and the environment](SECURITY.md#defaults-from-files-and-the-environment).

## Change record

After the agent stages, and only when every removal was confirmed, the runner
hashes the workspace again and writes `changes.json`: one entry per path whose
value differs from the snapshot, `{"before": …, "after": …}`, with the values
that `files-before.json` and `files-after.json` hold (`<mode>:<sha256>` for a
regular file, `symlink:<target>` for a link, null for absent). File contents are
never copied into it. No shape of change blocks a run: whether a change is
acceptable is for the checks and for the caller.

`summary.json` and `result.json` carry `changes` (null until the record exists):

| field | meaning |
| --- | --- |
| `schema` | `1` |
| `added`, `modified`, `deleted` | entries of `changes.json` that are new, differ in content or link target, or are gone |
| `mode_only` | a regular file whose mode changed and whose content did not |
| `type_changed` | a regular file that became a link or back; a directory replaced by a file (the file's path, while the paths that were below the directory count as `deleted`); a file replaced by a directory (the file's path, while the paths below the directory count as `added`) |
| `links` | entries whose before or after value is a link; it overlaps the counts above |
| `omitted` | at most 500 `{path, rule, kind}` entries, sorted by path |
| `omitted_total` | present only when more than 500 paths were omitted |

The counts of `added`, `modified`, `deleted`, `mode_only` and `type_changed` add up
to the number of entries in `changes.json`. After the run one line on stderr gives
the counts and, when `omitted` is not empty, the number of omitted paths and the
first three.

The hashes leave some paths out. `omitted` names them and the rule that kept each
one out:

- `excluded-name:<name>`: the topmost path under one of the excluded names (`.git`,
  `.pi`, `.agents`, `.pi-runtime`, `.pi-lab`, `node_modules`, `.venv`, `venv`,
  `__pycache__`, `.DS_Store`, `.npmrc`, `.netrc`, `.ssh`, `.aws`, `.kube`) that exists
  after the run and not in the snapshot. Nothing below it is walked, and a link is
  not followed. For an in-place run, where excluded names exist before the run, a
  path that existed before is listed only when its own modification time is not
  earlier than the start of the run; a change deeper inside an excluded directory
  that leaves that directory's time unchanged is not seen.
- `special-file`: a path that is neither a regular file, a directory nor a link
  (`kind`: `fifo`, `socket`, `block-device`, `char-device`).
- `unreadable:<ErrorName>`: a file that could not be opened or a directory that could
  not be listed. Hashing continues. A previously recorded file that became
  unreadable appears in `changes.json` as deleted and here with its reason. The
  checks run on a copy that leaves such a path out.

The general change inventory omits empty directories. The secret-name patterns apply to the
project snapshot, not to `changes.json`: a new file named `.env.local` or `api.key`
is an ordinary entry.

`protected-before.json` and `protected-after.json` record directories and special entries in
addition to file modes, hashes and links. The top-level `/schema` key has value `2` in these
records. The reader also accepts historical files without that key. Comparing records of
different formats counts as changed. Each record has a 1 MiB limit. A baseline that exceeds
the limit stops the run before dispatch. If the inventory grows past the limit after dispatch,
the result records the protected inputs as changed and `protected-after.json` reports the
inventory size in bytes under `/overflow`.

## Showing and applying a change

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" report [--run RUN] [--output FILE] [--agent-text]
```

`report` prints a Markdown account of a sealed run: the outcome and exit code (with assistance), a table of the stages with
their access in the sealed plan, model, turns, tokens, wall time, exit code and termination, a table of the checks, the
changed paths from `changes.json`, the limits, and the Pi release, image, model and platform. It reads `result.json`,
`changes.json` and `plan.json` (only for each stage's access, when its digest matches the sealed result). The sealed
record marks no reviewer stage, so the report names none. It refuses a run that is not sealed or whose record is damaged
(also an agent or check whose name or log is no text), and writes nothing then. An older run without a change summary shows
its files with unknown counts. `--output` writes a new file, never replaces one, and refuses a place inside any run directory. Every value is a Markdown code span,
so names cannot make links, images, tables or mentions.

When the record shows a reply cut by the provider, an empty final answer, or a required tool call that did not
complete, the Outcome section gives the affected stage and recovery guidance. For a cut it uses the retained
`length` stop, the configured reply cap when known, and any provider-reported output counts for the cut replies.
The report keeps the checks in their own table and renders the diagnosis without model text.

**What the agents wrote is left out.** The default report has one line instead: the text is left out, `--agent-text` adds
it, and where each `final.txt` is (relative to the run directory). With `--agent-text` the report adds the final text of
each stage, filtered by patterns, with a first line that asks to read it before posting; the same line goes to stderr
whenever the text is written. A quoted line is cut after 2000 characters, the text after 200 lines and after 16 MiB, each cut saying how much was left out. The default report's last section is short on purpose (five bullets and a pointer to this document); with `--agent-text` it also describes the filter and what it does not find. The filter works by patterns and never understands text: it finds the usual forms and not
all of them. The default report does not depend on it for what an agent wrote, because it does not read that text.

**What is in the default report, and why it is safe.** The record holds text that someone chose in only a few fields:

| Field in the report | Who chose it | What it can hold | What the report does with it |
| --- | --- | --- | --- |
| Final text of each agent | the agent | anything | not read; with `--agent-text` the full filter |
| Changed paths (`changes.json`) | the agent (file names) | any characters, also a key or a host | name filter: shown whole |
| Stage names, check names, log labels | the plan | any text of the plan's author | name filter: shown whole |
| Model id | the plan or the endpoint | a model name, or the path of the model file (vLLM and llama.cpp use it as the id) | name filter: shown whole; an absolute path, a `~` path or a Windows path shows only its last part, and the field says `(file name only)` |
| Image reference | the runner | name, tag, digest, maybe a registry host | the registry host (and a scheme or user information) is dropped, then the name filter |
| Scope | the plan | a sentence | full filter |
| Status, verdict, reason, termination, times, platforms, release, image id, network mode, limits, counts | the runner | fixed words, numbers, times | full filter (so an error text with a path or an address loses it) |
| Endpoint URL, check commands, environment values, project and run directory | the runner and the plan | any | never shown |

The name filter removes from a name only: a known token shape and a private address (also behind or in front of an
underscore: `dump_ghp_...txt`), a `NAME=value` with a credential name (the value ends at a `/` or `]`: `src/[token=x]/+page.svelte`),
a web address, the run's own directories (shown as `.` and `~`), and the endpoint's host: a host with a dot, with its
subdomains, and a host of one word (`ollama`) only as an address (`http://ollama`, `ollama:11434`, `user@ollama`), so
`src/ollama_client.py` stays. Control and invisible characters are written out as escapes (`\u200b`), never dropped, also in a name
from which something else is removed. The path and prose rules do not run on names, so `app/[id]/page.tsx`,
`app/(auth)/login/page.tsx`, names with spaces, `&`, `$`, `@`, `#` and `%` stay whole and readable. A table value over 300
characters is cut with the number of characters left out and a digest of the whole name. Two names that would become the same
row after a removal get a number (` #2`), so that every changed file has its own row (a file that is itself named `x #2` can equal such a numbered row).

**A limit of the names: a secret that is itself a file name, without a known shape or the form `NAME=value`, is shown. Look at
the file names before you post a report.**

Nothing is removed without saying so: the notes at the end of the report give the number of removed passages (credential,
address, path, web address), also when it is 0. A registry host, user information of an image and the path of a model id count
as removed; with `--agent-text` only what is shown counts (not the lines behind the 200th, not what lies behind a cut line).

**The filter for the optional text** (`report_filter.py`) runs these steps in this order: line breaks, odd spaces, ANSI sequences,
invisible characters, full-width ASCII and curly quotes are made plain; web addresses go; a private-key block goes (also in
removed diff lines and in quoted or numbered lines: `12: `, `12-`, the number and tab of `cat -n`; a header that is only quoted in a
sentence takes nothing but itself, and no line of prose behind it unless that line starts with 8 or more base64 characters that
hold a digit, `+`, `/` or `=` (a path can), or with a key header such as `Comment:`, `Version:` or `Hash:`, which then goes whole); user information in front of an `@` goes, before host names and
addresses are replaced; Authorization and cookie lines, Basic and Bearer values, known token shapes, `curl -u`, `sshpass -p`,
`docker login -p` and `mysql -pVALUE` go; then every position where a credential name can stand is looked at, whatever stands
before it (also behind a dash, after a `.`, `]` or `)` as in `settings[0].password = "x"`, in typed code such as `api_key: str = "x"`,
and in glued names such as `DBPASS`). A name counts
when one of its parts is a credential word. After a strong name (password, secret, cookie, API key and similar) every value
goes, also a number; after a weak name (key, token, auth, jwt, bearer, session) a value goes after `=` unless it is a number,
and after `:` when the name is compound, quoted or upper case, or the value looks like a secret; a bare PASS goes only when its
value is no number, status word or test name; a file name before a colon is a label. A quoted value goes to its closing quote,
an unquoted one to the next space, a `<`, or one of `;` `&` `,` `}` `)` `]` `|` followed by a space, a quote, a bracket, a dot or
another `name=`. Then the endpoint's host names (any number of subdomains), private and link-local addresses, the run's
directories and every other absolute path go. A second pass changes nothing in the forms the tests combine.

Not recognised in that text, so possibly still shown: a credential under a name with no credential word (a PIN, a code, a
hash); a value after a space only (`password hunter2`, `passwd x`, `x is y`, a netrc line, `set NAME x`, a prompt), in prose
away from its name, below a heading or a code fence, or one per line in a list under a name; a passphrase of several unquoted words; a value that starts with `;` `&` `,` `}` `)`
`]` `|` or `<`; a fallback after a call (`api_key = os.environ.get("K") or "x"`, `?? "x"`, `||= "x"`), a typed `let password: &str = "x"`
or `apiKey?: string = "x"`, glued names such as `userpass` or `authkey`, several values in brackets; a name and its value as two arguments (`define("K", "v")`, `setdefault`), in XML or HTML, or in a table whose
header names the credential; an echoed or encoded value, a key split over lines or written with look-alike characters, a
name of more than 128 characters; the password option of a command that is not listed and combined short options (`curl -su`); a Basic or Bearer value of fewer
than 8 characters; token shapes that are not listed; an address written as a number or in hexadecimal, the range
100.64.0.0/10, a name that resolves to a private address, e-mail addresses, Windows paths, `-I/path` after a letter.
The report prints this list at its end. It never shows the check commands or the project path.

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" diff [--run RUN] [--project DIR] [--stat | --patch FILE]
python3 "$SKILL_DIR/scripts/pi_lab.py" apply [--run RUN] --project DIR [--check] [--allow-failed] [--yes]
```

Both commands read a sealed run that worked on a copy of a project; `--run` defaults to
the latest run. The run does not record where the project is, so `--project` names it
(for `diff` the default is the current directory). They compare `changes.json` with
`workspace/` and with the project, and stop when the copy is no longer what the run
recorded. They never run Git and never follow a link. `--format json` prints one
document (`run_diff` or `run_apply`).

**`diff`** prints a unified diff with `a/` and `b/` prefixes that `git apply` accepts.
A binary file, or one above 16 MiB, is listed without its content, and `git apply`
refuses a diff that holds one rather than leaving it out. On a terminal, control
characters are written out; `--patch` and a pipe get the exact bytes. `--patch FILE`
creates a new file and refuses an existing one, and a place inside any run directory. The run keeps no copy of the original
files. When the project is not in the state that the run copied, `diff` therefore prints
only the changed paths and says so on stderr, and `--patch` is refused.

**`apply`** adds, modifies and deletes exactly the paths in `changes.json`. `--check` does
every check, prints the actions and writes nothing. Without `--yes` it asks once on a
terminal and refuses when there is none, or with `--format json`. A refusal exits with 2
and writes nothing, not even `apply.json`:

| Reason | Refused |
| --- | --- |
| `run-not-sealed`, `run-not-applicable` | a run that has not ended; an in-place, smoke or compiled run, or one without a change record |
| `run-owner-proof` | a run whose directory an owner proof covers, or one for which that cannot be told: `apply.json` would stop later runs under its lease. Take the change with `diff --patch FILE` instead |
| `run-not-passed` | any status but `PASS` (also `ASSISTED` and `RECOVERED`), unless `--allow-failed` is given |
| `change-record-invalid` | a record that is missing, damaged or contradicts the sealed result |
| `workspace-changed` | a copy that differs from the record, for example edited after the run; also a file that the run could not read and so recorded as deleted |
| `project-changed` | a project whose hashes differ from those of the start of the run, so also a second apply of the same run |
| `uncopied-path-exists` | a path that the record calls added while the project has it: the copy leaves out secret names, `--exclude` matches and ignored directories. Also a file in the place of a directory that holds anything the change does not delete |
| `protected-path` | a change to a protected path, to the target of a protected link, to something below one or to a parent of one. No option overrides this |
| `unsafe-change-path` | a path that is absolute, has `..`, passes through a link, or is in `.git`, `.pi-lab`, `.pi-runtime` or an excluded directory; two spellings (case or Unicode form) of what can be one path in the project; a new link that is absolute, leaves the project, passes through another link or leads to something the run did not copy |
| `confirmation-required`, `project-busy` | a change that was not confirmed; another `apply` at work in the project |

Another spelling of a protected or reserved path counts as that path on every file system.
Rename a file by case only yourself when the project's file system ignores case.

Every new content is first written to a temporary file (`.pi-apply-*`) in the project and
then renamed into place. A file that becomes a link or a directory, or the reverse, is a
deletion and then an addition. Of the permissions only the executable bit is taken over;
an existing file keeps its other bits, and a new file is writable for its owner only. A
replaced file is a new file, so its hard links, extended attributes and access lists do
not follow. A directory is removed only when the change emptied it and the copy does not
have it. Paths in `omitted` are counted and not applied.

`apply.json` in the run directory records the outcome: `status`, `counts` and `applied`
for what was done, `not_applied` for what was not, `created_directories`,
`removed_directories` and `error`. `status` is `APPLIED`; `FAILED` when a write failed half
way (exit 2, `apply-failed`); `INTERRUPTED` when a signal stopped it between two steps
(exit 130); or `APPLYING` while it works. A process that is killed outright leaves
`APPLYING` and possibly `.pi-apply-*` files: the lists are then not filled in. After an
incomplete apply, restore the project with your version control. Do not edit the project
while `apply` runs; each file is compared once more just before it is replaced or deleted,
but other programs are not locked out.

## Listing, showing and pruning runs

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" runs list [--results-dir DIR] [--format json]
python3 "$SKILL_DIR/scripts/pi_lab.py" runs show RUN [--results-dir DIR] [--format json]
python3 "$SKILL_DIR/scripts/pi_lab.py" runs prune [--keep N] [--older-than DAYS] [--yes] [--lock-file FILE]
```

`runs list` prints, oldest first, one row for each run directory below `--results-dir`: `id`,
`started_at`, `outcome` (the sealed status; for a run that is not sealed the status of its summary),
`size_bytes` (measured now, as `disk_bytes` is defined), `disk_bytes` (as recorded at the seal, or
null), `sealed` and `protected`. It also counts the other entries that are not runs and names the runs
that are only partly removed. `--format json` prints one document (`run_list`). `runs show RUN` prints
the status view of one run, as `status --run` does: RUN is a run id of the results directory, `latest`
or a run directory (`run_show`).

`runs prune` **deletes evidence for good.** Without `--yes` it only lists what it would delete and
changes nothing; it needs `--keep N`, `--older-than DAYS` or both (`invalid-arguments` otherwise).
Which runs may go is decided by the selector of `run_retention.py`: `--keep N` spares the N newest
runs that may be removed, and `--older-than DAYS` removes only runs that started more than DAYS days
before now. A run that is never selected counts towards neither: so the run that `latest` names is
kept in addition to the N newest. `--yes` does not remove what an earlier listing showed. It takes the
host lease (`--lock-file`, no waiting unless `--lock-wait-seconds`; busy is `host-admission-busy`, a
missing lease is `admission-lock-unavailable` and prune never creates one), reads every run again,
selects, and checks each selected run once more immediately before it removes it. A run that changed
meanwhile is left alone and listed under `skipped`.

Never removed, whatever the rules say; the reason is shown under `protected`. **Unknown protects**: a
directory of the run that cannot be opened, and a record that decides (`identity.json`, `result.json`,
`apply.json`, the stage descriptors, the receipts in `image-probes/`) that cannot be read or has a form that
this version does not write, protect the run. The content of other files decides nothing: a log, a file of
`workspace/` or `summary.json` that cannot be read does not protect. A part that is missing protects unless
the rest of the run agrees that there was nothing: without `apply.json` nothing was applied, and without
`stages/`, or with an empty one, no stage was started only if the result, the number of stages it attempted
and the log directories name none. A lease file that does not exist is held by nobody, and a registry that
does not exist holds no record: neither protects, except as `cleanup-unconfirmed` says.

| Reason | The run |
| --- | --- |
| `unsealed` | has no sealed result, or a result that is damaged |
| `record-damaged` | has an `identity.json` or `result.json` that is missing, unreadable, a link, of another type, too large, not JSON, not sealed, of another document type or schema, without `experiment_id` and `trial_id`, with a start or finish time that is no time, or that does not say which agents and checks ran; or is a directory with a run id as its name and nothing in it |
| `identity-mismatch` | has a name, an `identity.json` and a result that disagree: it was renamed or copied (a moved results directory is no mismatch) |
| `link`, `other-owner`, `other-device`, `unreadable` | is a link, belongs to another user, lies on another file system (or holds a mount), or cannot be opened |
| `unreadable-tree` | has a directory that its owner cannot open, a tree deeper than 200 levels, or a tree that changes while it is read. Nothing is repaired: give yourself access (`chmod -R u+rwX` on the run directory) or, if this is the only reason shown, remove the run yourself |
| `stages-damaged` | has a `stages/` that is no directory or cannot be opened or listed, more than 256 stages, an entry in it that is no directory, a stage directory that cannot be opened, or a `descriptor.json` that is missing, unreadable, no object or without an absolute `admission_lock_file`; or lacks the descriptor of a stage that the rest of the run names: the lease that guards the run is not known. If you only lack access, give yourself access and list the runs again; otherwise leave the run as it is, see below |
| `cleanup-unconfirmed` | says in its result or in a receipt of its image probe that a container was not confirmed gone, while the registry of its lease does not exist, or no stage recorded which lease that is. See whether a container of the run still exists (`docker ps -a`), remove it, then, if this is the only reason shown, remove the run yourself. With a registry that can be read, its records decide |
| `latest`, `latest-unknown` | is named by the `latest` link (a broken link names the run by its last component), or the link cannot be read |
| `experiment` | belongs to an experiment, or the results directory lies inside one (`experiment.json` in it or above, or a path that cannot be looked at) |
| `registry-pending`, `registry-unknown` | is named by a record of the host registry that is not released, or by a released owner-proof or application-helper record; or that registry cannot be read. A pending record of the network of an `endpoint-only` run names no run and does not protect it: the next admission removes that network without the run directory. A record that is not released is settled by the next run or by `registry-recover`; for the others see below |
| `applying` | has an `apply.json` whose status is not `APPLIED`, `FAILED` or `INTERRUPTED` (so `APPLYING`), or that cannot be read |
| `supervisor-active`, `lease-unknown` | recorded a host lease (or runs under the lease of the command) that is held now, or cannot be examined (see that the `admission_lock_file` of its stages is a plain file that you can read) |
| `clock` | started after now, or has a `finished_at` before its start, or a `result.json` written before its start: the host clock cannot be trusted for it |

A directory below the results directory whose name is a run id and that holds nothing is listed as a
run that is `unsealed` and `record-damaged`, and is never removed; a directory with another name and no
`identity.json` is no run and is only counted. `runs prune` leaves no such directory behind.

A run with an owner-proof or application-helper record stays for good: such a record is never compacted.
There is no safe way to free the space of such a run. A later admission reads its files again, with an
owner proof each time and with a helper record alone whenever another record is pending, and refuses to
start when they are gone or differ from the proof. So removing or changing such a run by hand, or its record,
can stop every later run under that lease. Leave it as it is.

The same holds for `stages-damaged`. Such a run can have one of these records in the registry of a lease that
it no longer names, and nothing can rule that out: `registry-inspect --lock-file FILE` answers only for the
lease you give it, so it reports `application_helpers: 0` for one lease while another holds the record, and it
prints launch ids and never the run that a record belongs to.

Age is measured on the host clock, which `runs prune` prints as `reference_time`. A clock that was set
back protects the runs that now lie in its future. A clock that was set forward makes every run old, and
a run from a time when the clock was wrong can look newer or older than it is: read the listing before
you pass `--yes`.

**One at a time.** `runs prune --yes` takes the host lease and, besides, an exclusive lock on the
results directory: a second prune there ends at once with `run-busy` whatever its lease, and hidden
directories are only finished or given back under that lock. It takes an exclusive lock on each run
directory before it looks at the run again, and `apply` (also `apply --check`) takes a shared lock on
the run directory before it reads any record and holds it until its record is written: a run that
`apply` holds is skipped by prune (`skipped`), and `apply` of a run that prune holds ends with
`run-busy`. A file system without locks gives none of this; prune then looks at `apply.json` once more
after the rename and before the seal goes, and gives the name back if an apply has begun. There an `apply`
that begins even later fails with nothing applied, and creates the run directory again with its `apply.json`
alone; it is listed as `record-damaged`, and you can remove it.

A removal goes through open directory descriptors below the results directory and follows no link: a
link inside a run is removed as a link, a directory that is replaced by a link or another directory
while it is read is refused, and a mount point inside a run is refused before anything is changed. Before
the first rename nothing of the run is changed, not even a permission. Then it renames the directory to
a hidden name (`.pruning-` and 32 hex digits), after a marker beside it (the same name with `.json`)
that records which directory it hides, removes `result.json` and `identity.json`, and only then
repairs the permissions of the tree that it condemned, empties it and removes the directory. Signals are
held until the run in hand is gone, so an interrupt leaves whole runs, or none.

**The report.** In every ending the report lists what was removed, what was finished, given back or
skipped, and what failed: when the command ends normally, with a failure, with Ctrl-C or SIGTERM, and when
an exception ends it; in text and in JSON. When the reading of the runs was cut short or failed, `runs list`
and `runs prune` say that the runs were not read: in JSON what is counted by reading (`runs`,
`other_entries`, `selected`, `kept`, `partial_removals`) is null, not empty. The status of a prune is
`DRY_RUN`, `PRUNED`, `INCOMPLETE` (something was begun and something failed or was cut short),
`INTERRUPTED` (exit code 130) or `BLOCKED` (nothing was begun: lease busy, listing failed). It is never
`RUNNING`.

A process that is killed outright can leave one hidden directory that has no seal and is no run; `runs
list` names it and the next `runs prune --yes` finishes it, whatever step the kill came at. Prune knows
such a directory by its marker, which names that very directory; a directory that only has such a name
is another entry and is never touched. A step that the system refuses (a results
directory without write permission, a file of another user, an input/output error) fails that run only:
it is one row under `failed` with the errno name (`EACCES`, `EIO`, ...) or `partial`, the command goes on
with the other selected runs, and ends with exit code 2 and `prune-incomplete` (on stderr `INCOMPLETE
[prune-incomplete]`, not `BLOCKED`). A run that changed since
it was read, or that another command works on, is not a failure: it is listed under `skipped`, with exit
code 0. After the first rename the run is given its name back if a step fails; if even that is refused, it
stays whole, with its seal, under its hidden name (`left` in the row), and the next `runs prune --yes`
gives it its name back (`partial_restored`) instead of removing it. A hidden directory that can be neither
finished nor given back (its `identity.json` is damaged, its name is taken) is one row under `failed`, with
its name under `left`, and never stops the other runs. Hard links lose only their name in the
run.

## Provenance and comparison

Retain source revision plus dirty-tree/snapshot digest and exclusions; original
and normalized plan/configuration hashes; effective prompt/capabilities manifest;
selected integration assets/hashes; scorer code/inputs; runner revision; Pi
package/version/artifact; image reference, immutable ID and architecture; resource
policy and effective limits; sessions, segment traces and process/cleanup logs.
A result carries `"redaction": "skipped_short_key"` when the key of the endpoint was too
short to be removed from output (SECURITY.md); otherwise the field is absent.

Endpoint identity is a redacted logical identifier. Model ID is exact. Record
server revision/weights digest and response IDs when available, otherwise null.

For each reasoning/sampling/seed/token setting store requested value, effective
observed value (nullable), evidence reference and enforcement state
`verified`, `unverified` or `unsupported`. An unsupported requested setting fails
admission, rather than being discarded. A stored seed is not deterministic replay.
Pi identity is process evidence, not proof of served weights; artifact correctness
does not establish that the selected model created it.

Keep every intended matrix cell, including missing, blocked, cancelled, failed
and unscorable trials. Publish counts and these separate quantities:

- Primary autonomous success: clean primary PASS count / all intended cells.
  Nonexecution, assistance and retries never shrink that denominator.
- Artifact task success/score: completed valid scores, including invalid-invocation
  and timeout artifacts, with scored / intended counts and missing reasons. Label
  this diagnostic metric as artifact-only; it cannot establish model success.
- Attributable task scores: only verified primary autonomous invocations with
  unchanged inputs, valid comparable scorer and matching declared configuration;
  report eligible / intended and score coverage. Do not silently condition away
  failures. Compare numeric scores only for the same scorer/version/hash/domain,
  cases and acceptance inputs; incompatible contracts require separate reports.
- Recovery, assisted and retry results: separate cohorts, still linked to their
  primary cells. Timing/usage statistics state their observed denominator; never
  turn unknown usage or missing time into zero.

## Compatibility and reviewed examples

Schema-1 plans/endpoints stay readable with their exact selected version/model.
Existing summaries remain schema-1/legacy observations; do not synthesize a
verified schema-2 invocation or experimental provenance from them. Inspectable
legacy controls lacking unambiguous parent-owned routing reject mutations with
an explicit unsupported-legacy-control reason. No automatic completion downgrade.
The exact source-inspected candidate and its release-specific limits are in
[PI-COMPATIBILITY.md](PI-COMPATIBILITY.md); no runtime qualification is implied.

[outcome-examples.json](outcome-examples.json) contains normative projections of
final results. They omit artifact/UUID details for readability; they are neither
full stored records nor executable schema-1 plans. Each projection must obey the
field semantics and exit precedence above, and carries the expected `verdict`,
which the derivation reproduces from the other fields. They cover clean success, prelaunch
failure, timeout with task pass, scorer error, authorized recovery, fresh retry
(both original and retry), cancellation before/during scoring and assisted success.
