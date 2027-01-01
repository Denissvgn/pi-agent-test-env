# Drive the runner from a program

This page is for a program that calls the runner again and again without a person: a scheduler, a wrapper or a
CI job. It names the commands, the JSON document each one prints, the fields to read and what to do for each
outcome. The parent agent in a chat reads [SKILL.md](../SKILL.md). For the model server and an example CI job read
[MODEL-SERVERS.md](MODEL-SERVERS.md).

The commands run `$SKILL_DIR/scripts/pi_lab.py` with `python3`, where `SKILL_DIR` is the folder that holds this
skill. Replace the words in capitals with real values.

## Rules for a program

- Ask for JSON: `--format json` on the five commands below and on `diff` and `apply`, `--json` on `cleanup` and
  `leftovers`. A command then prints its document on stdout; where there is none, stop and report. A command that fails
  can also print one object on stderr with `status`, `reason`, `phase`, `message`, `remedy` and `exit_code`. Read the
  document first. Failures such as a failed `doctor` check or a check that ran and scored a failure can have no stderr object.
- Without `--format json`, a command line that the parser refuses prints no document: stdout is empty.
- Read the exit code first, then the document. For `run` and `smoke`, `verdict` says the outcome.
- Pass the same `--environment FILE` to `doctor`, `preflight`, `smoke` and `run`. Without it `run` probes only the
  baseline capabilities. Pass the same `--image` to `ensure-image`, `doctor`, `preflight`, `smoke` and `run`, so that
  a later default does not change the call.
- Give every call its own new results directory (`--results-dir`), for example one per task. A run's `latest` link is
  set only when the run is admitted in that directory. In a directory that holds an earlier run, a run killed before
  its admission leaves the earlier run's `latest` in place, so a program would read that earlier result. In a new
  directory, `latest` can only name a run of that directory; no `latest` means that no run was admitted there. The
  admission registry is kept beside the lease file, not in the results directory, so a new directory does not change
  admission. The cost: the `leftovers` command with `--results-dir` lists the containers of that directory's runs only; containers of
  other runs appear as unclassified (`run_directory_not_found`).
- Pass the same `--lock-file` to every call that must not run together with another (see [Host lease and busy runs](#host-lease-and-busy-runs)).
- Never print a key, never read a key file and never pass a key on the command line.
- Retry only as the tables below say, a bounded number of times with a growing pause, then stop and report the last
  document. The number and the pauses are the program's choice; for example, 3 tries with pauses of 60 and 300 seconds.

## The five commands

| Command | `document_type` | `schema` | What it does |
|---|---|---|---|
| `ensure-image` | `image_receipt` | 1 | Reuses an admitted image or builds one. `--receipt FILE` also writes the receipt; an existing file is overwritten. |
| `doctor` | `doctor_report` | 1 | Checks prerequisites. After its checks `status` is `READY` or `BLOCKED`; `checks` holds one row per check with `status` `ok`, `warn`, `fail` or `skip`. |
| `preflight` | `preflight_report` | 1 | Checks model access from the test container. A pass has no `status`: read the exit code. A failure has `reason` and `remedy`; a failed container also gives `process.exit_code`. |
| `smoke` | `run_result` | 2 | Runs a built-in tool-use test as one run. The same document as `run`. |
| `run` | `run_result` | 2 | Runs a plan on a project and records the result. |

`run_result` is the record described in [EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md). It is also written as
`result.json` in the run directory (`run_dir` in the document).

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image --format json --image pi-agent-tests:core-1.12.0 --pi-version 1.12.0
python3 "$SKILL_DIR/scripts/pi_lab.py" doctor --format json --image IMAGE --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --lock-file LOCK_FILE
python3 "$SKILL_DIR/scripts/pi_lab.py" preflight --format json --image IMAGE --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --results-dir RESULTS_DIR --lock-file LOCK_FILE
python3 "$SKILL_DIR/scripts/pi_lab.py" smoke --format json --image IMAGE --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --results-dir RESULTS_DIR --lock-file LOCK_FILE
python3 "$SKILL_DIR/scripts/pi_lab.py" run --format json --image IMAGE --project PROJECT_DIR --plan PLAN_FILE --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --results-dir RESULTS_DIR --lock-file LOCK_FILE
```

`smoke` runs its own plan in its own workspace, so `--project` and `--plan` are left out. `doctor` has no
`--results-dir`. `doctor --probe-image` adds the rows `image-probe`, `pi-release-contract`, `tmp-writable` and
`image-contract`. `doctor --skip-network` skips the host model-list probe. Pi 1.12.0 is the default and the
qualified release.

## Where the reason is

A failed command names its reason in one field, which depends on the document. Read that field and its remedy:

| Document | Reason | Remedy | Notes |
|---|---|---|---|
| `image_receipt` (`ensure-image`) | `reason` | `remedy` | Top level, on a failure. |
| `preflight_report` | `reason` | `remedy` | Top level, on a failure. `stderr_tail` holds the end of the container's log. |
| `run_result` (`run`, `smoke`) | `infrastructure.reason` | `infrastructure.remedy` | Set for infrastructure failures, including a refused launch. If `verdict` is missing, read the stderr object for the remedy. |
| `doctor_report` | none at top level for a failed check | `next_steps`: one line `[check] remedy` for each blocking check | Each check row with `status` `fail` has `reason` when the code names one, and `remedy`. A `doctor` that stops before its report, such as a busy lease with `--probe-image`, has `reason` and `remedy` at top level and no `checks`. |
| `run_cleanup`, `run_leftovers` (refusals) | `reason` | `remedy` | Top level. |

With `--format json` a refused command line still prints the command's own document, with `status` `BLOCKED` and the
reason `invalid-arguments`. `ensure-image`, `doctor` and `preflight` give `reason` and `remedy` at top level. `run` and
`smoke` give `infrastructure.reason` and no `verdict`; the remedy is in the stderr object.

`verdict.reason` is a different field. A program decides on `verdict.outcome` and `verdict.attribution`, and reads
`infrastructure.reason` to choose the row of the reason tables below. `verdict.reason` names where the outcome came
from: a check failure gives `task_fail`, and a blocked run, like an endpoint outcome of a preflight, gives its reason
code.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | `run` or `smoke` ended `PASS`; `doctor` `READY`; `ensure-image` or `preflight` succeeded. | Go on. |
| 1 | `run` or `smoke` ended `FAIL`, `RECOVERED` or `ASSISTED`. | Read `verdict` and act on its outcome. |
| 2 | Blocked, interrupted, a refused command line, a failed `doctor` check, or a failed `preflight`. | Read the reason in the field the table above names, and act on it. |
| 3 | A key is missing. | Stop. A person stores the key ([below](#never-without-a-terminal-and-what-a-person-must-do)). |
| 10 | No environment saved. | Stop and ask the person for the server and model. |
| 11 | The saved environment is not confirmed for this session. | Stop. A person confirms it. |
| 12 | The saved environment is broken. | Stop and report `reason` and `detail`. |
| 70 | Internal error of the runner. | Stop and report it. Do not change the model or options to get past it. |
| 130 | A signal stopped `ensure-image`, `doctor`, `preflight`, `cleanup` or `leftovers`, or arrived when a `run` was already complete. | Stop. The document, where there is one, has `status` `INTERRUPTED`; the one of a complete `run` has its result and its own `exit_code`. |

A run that is signalled during a stage exits 2 with `status` `INTERRUPTED` and `verdict.outcome` `cancelled`
with attribution `operator`. The stage's exit 130 is recorded in `termination.process_exit_code`.
Codes 10 to 12 come from `env status`, `quickstart` and `delegate`; `run`, `smoke` and `preflight` report the same
states with their reason and exit 2. Invalid plans, refused networking, unavailable evidence destinations, missing
Docker and busy leases give `BLOCKED` and exit 2. A missing key for an explicit endpoint gives `BLOCKED` and exit 3.
With the saved environment they report a missing key as `environment-broken` and exit 2.

For `run` and `smoke`, the result's `exit_code`, `verdict.exit_code` when sealed, and the stderr failure object's
`exit_code` when emitted match the command exit. An `INTERNAL` diagnostic can accompany a `BLOCKED` or `FAIL` run
result with exit 70. When a signal stops the command after sealing, exit 130 describes the interrupt and the sealed
document describes the completed run. Older results retain their recorded exit codes. The stage and Docker process
codes remain in their receipts and `termination.process_exit_code` when observed.

## Verdict

`run` and `smoke` write a `verdict` object once the run has sealed its record:

```json
"verdict": {"schema": 1, "outcome": "pass", "attribution": "none", "phase": null,
            "stage": null, "reason": "completed", "exit_code": 0}
```

| Field | Values |
|---|---|
| `schema` | 1 |
| `outcome` | one of the 19 values in the table below |
| `attribution` | `none`, `model`, `endpoint`, `configuration`, `infrastructure`, `operator` |
| `phase` | `admission`, `image`, `preflight`, `setup`, `agent`, `check`, `cleanup`; `null` for a pass |
| `stage` | the label of the stage the outcome comes from, or `null` |
| `reason` | the code the outcome came from (see [Where the reason is](#where-the-reason-is)) |
| `exit_code` | the run's `exit_code`, repeated |

Outcomes and their attribution:

| `outcome` | `attribution` |
|---|---|
| `pass`, `pass_recovered`, `pass_assisted` | `none` |
| `check_failed`, `agent_incomplete`, `protected_input_changed`, `turn_limit`, `token_limit`, `repeated_tool_call`, `agent_timeout`, `log_limit` | `model` |
| `endpoint_unreachable`, `endpoint_auth_failed`, `endpoint_error` | `endpoint` |
| `setup_failed`, `out_of_memory` | `configuration` |
| `blocked` | `configuration` or `infrastructure`, by its `reason` (the Attribution column of [REASON-CODES.md](REASON-CODES.md)) |
| `infrastructure_fault` | `infrastructure` |
| `cancelled` | `operator` |

What a program does for each outcome:

| Verdict outcome | Program does |
|---|---|
| `pass`, `pass_recovered`, `pass_assisted` | Go on. Accept the run by your own gate; `pass_recovered` and `pass_assisted` are not plain passes. |
| `check_failed`, `agent_incomplete`, `protected_input_changed`, `turn_limit`, `token_limit`, `repeated_tool_call`, `agent_timeout`, `log_limit` | For `agent_incomplete` and `check_failed`, read the reply evidence and the guidance for older run records below. Then change the model or the task, and start again. Do not run the same model unchanged again. |
| `endpoint_unreachable` | Retry later with the same model, within the bounded tries. |
| `endpoint_error` | Call `preflight` once with the same inputs and act on its reason (see [Preflight reasons](#preflight-reasons)). A passing `preflight` means the error was transient: retry later, within the bounded tries. |
| `endpoint_auth_failed` | Stop and report. A person stores the key. |
| `setup_failed`, `out_of_memory` | Stop and report. Do not retry until the input changes. |
| `blocked`, `infrastructure_fault` | Look at `infrastructure.reason`: a code in the first list below means retry later, bounded; any other code means stop and report. |
| `cancelled` | Stop and report. A person or program cancelled the run, or stopped an agent with `steer --message TEXT --interrupt` (`verdict.reason` `interrupted`; `status` is then `FAIL`, exit 1). The model did not fail, so do not change it. |

Before acting on `model` attribution, review the evidence for the failed stage.

- **A cut reply**. Look for `"length"` in `agents[].process.segments[].evidence.unsuccessful_messages`
  (or `agents[].process.evidence.unsuccessful_messages` in a record without segments). Check all segments,
  even when the last reply completed or the checks passed. The existing verdict, termination, score and exit code
  retain their meanings. A person checks context headroom and the provider output limit before adjusting the
  configuration. [A reply is cut](TROUBLESHOOTING.md#a-reply-is-cut-at-the-reply-cap)
- **A refused container in 4.11.0 or 4.12.0.** Records from these releases can show `agent_incomplete` or
  `check_failed` with attribution `model` after Docker refuses a launch. In `result.json`, inspect the row in
  `agents[]` or `checks[]` for the process exit code and read the stage's `stderr.log` (in `segments/` for an agent)
  for Docker's message. An absent `process.container_state` or a Docker start error in `container_state.Error`
  can help explain a reserved CLI exit such as 125. A check that itself exits with 125 can record 125 in
  `container_state.ExitCode`. When the receipt includes `launch_failure`, follow [Container launch refusals](#container-launch-refusals).

A stage that continues after an interrupt has the outcome of the continued run, for example `pass_recovered`. When the
interrupt stopped the agent and no continuation follows, the outcome is `cancelled`, unless an earlier row of the
precedence in [EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md#verdict-for-callers) applies, for example
`protected_input_changed` or an endpoint outcome. An interrupt that arrived after the agent had ended by itself does not
make the run `cancelled`. Its message is still recorded as an intervention and may start a continuation, so the outcome
can be `pass_assisted` (exit 1) instead of `pass`, `pass_recovered` after an agent that had failed, or
`infrastructure_fault` (`recovery_error`) when there is no session to continue from. Read `verdict.outcome` first, then
the stop reason (`termination.reason`).

For newer results, a trace with a cut reply can include `requested_reply_cap` (the stage's configured `max_tokens`)
and `length_stop_output_tokens` (one provider-reported output count or `null` per `"length"` stop, in order).
The usage counts do not measure the cap sent on the wire. `empty_final_reply: true` records a normal stop with no
answer text. These fields are optional. A legacy length stop is still evidence of a cut when the cap is unknown.

With `--format json`, `status`, `quickstart` and `delegate` can add a `reply_diagnostics` array for finished runs
with a reply diagnostic. Read each row's `stage`, `kind` and `remedy`.
The kinds are `reply_truncated`, `empty_final_reply` and `required_tool_missing`. A `reply_truncated` row
also has `stop_reason`, `count`, `requested_reply_cap` (or `null`) and `reported_output_tokens` (distinct known
counts, or an empty array). In the same case, the status document includes `task_result` from the sealed run.
Continue using the run status and exit code to decide whether it passed.

This excerpt from a finished status document shows a failed reviewer stage with a passing check outcome.

```json
{
  "status": "FAIL",
  "exit_code": 1,
  "task_result": {"status": "pass", "score": null, "test_counts": null},
  "reply_diagnostics": [{
    "stage": "agent-2-reviewer",
    "kind": "reply_truncated",
    "stop_reason": "length",
    "count": 1,
    "requested_reply_cap": 1024,
    "reported_output_tokens": [768],
    "remedy": "Check the provider’s output limit and the remaining context. Shorten the prompt or use a larger loaded context window if space is tight."
  }]
}
```

A failed run that no row names is `infrastructure_fault` with reason `unclassified`, never a model failure. `verdict`
is listed as experimental in [EXPERIMENTAL.md](EXPERIMENTAL.md).

## Usage and budgets

A `run_result` with a `verdict` has `usage_summary`, one row for each stage the runner launched, in launch order:

```json
{"schema": 1, "stages": [
  {"stage": "agent-1-dev", "kind": "agent", "wall_seconds": 12.3, "turns": 2,
   "tokens": {"input": null, "output": null, "total": null, "reported": false},
   "limits": {"plan": {"timeout_seconds": 900, "max_turns": 24, "max_total_tokens": 500000},
              "effective": {"timeout_seconds": 900, "max_turns": 24, "max_total_tokens": 500000}}}]}
```

`kind` is `preflight`, `setup`, `agent` or `check`. A token count that the model server did not report is `null`,
never `0`; `tokens.reported` says whether the total is known. `limits` appear for agent stages only.

Where the budgets are set:

- In the plan, per agent: `timeout_seconds`, `max_turns` and `max_total_tokens`.
- In `run`, for every agent stage: `--max-turns` (1 to 100), `--max-total-tokens` (1 to 10000000) and
  `--agent-timeout-seconds` (1 to 3600). Without them the plan values stay.
- While a stage runs, `extend-budget` adds to or sets its ceilings: `--turns`, `--timeout` and `--tokens` take `+N`
  or a new ceiling; `--stage` and `--run` select the stage and the run; `--wait-seconds` waits up to 10 seconds.

The run budget options are experimental and are refused with `--compiled-plan` ([EXPERIMENTAL.md](EXPERIMENTAL.md)).

## Host lease and busy runs

Every run takes one host lease. Its default is the shared lease of the user account, so every checkout of the runner
on that account waits for the same lease. `PI_LAB_LOCK_FILE` sets another default; `--lock-file` sets one call's
lease. Calls that must not run together must use the same lease file.

- `--lock-wait-seconds N` waits up to N seconds (0 to 3600; default 0, which fails at once).
- A busy lease gives `reason` `host-admission-busy` (exit 2). A run document then has `infrastructure.holder` with
  `pid`, `op`, `started_unix`, `age_seconds` and `alive` (and `run_id` when the holder had one), or `null` when the
  holder cannot be told. `preflight` gives the same reason at top level. The holder report is experimental
  ([EXPERIMENTAL.md](EXPERIMENTAL.md)).
- `alive` false means that no process with that pid exists: the record is stale and does not say who holds the lease.
  Do not delete the lease file or use another lease to get past a busy result.

## After a killed supervisor

A killed `run` can leave its containers and networks, and a run directory with or without a sealed result. A stage that
was running can go on using the model until its own time limit, and longer if a tool in the container interferes with
that limit, so do these steps at once. The program
needs the results directory it passed to that call:

1. `readlink RESULTS_DIR/latest` gives the run directory. If there is no `latest`, no run was admitted in that
   directory: do step 2, then stop and report. A `preflight` never sets `latest`, so a killed one ends here too.
2. `leftovers --results-dir RESULTS_DIR --lock-file LOCK_FILE --json` lists the containers and networks that remain, as
   one `run_leftovers` document. It changes nothing. Pass the lock file the run was admitted under: before a run's first
   stage, it is what tells a run that still works from a lost one.
3. Before any `cleanup` with `--yes`, look for `RUN_DIR/result.json`. If it is there and its `infrastructure.reason` is
   not `controller_lost`, the run had finished: judge it as any other run, with its `exit_code` field as the exit code.
   In every other case the run is lost.
   A run with a native tool budget or a compiled application needs one more look: a `PASS` in `result.json` does not
   count when `status --run RUN_DIR --format json` shows the run as `RUNNING`; report such a run as lost
   ([why](REGISTRY-RECOVERY.md#when-an-application-helper-keeps-the-lease-blocked)).
4. Clean up after a finished run and a lost one; either can leave containers.
   `cleanup --run RUN_DIR --results-dir RESULTS_DIR --lock-file LOCK_FILE --json` reports the managed Docker resources
   of that run as one `run_cleanup` document (`dry_run` true). Repeat it with `--yes` to remove them. Pass the lock file
   the run was admitted under. Once a stage has recorded its lease, another lock file is refused with
   `cleanup-lease-mismatch` and the lease to repeat with. Before that the lock file is not compared, so the rule is the
   same file.
5. Report a lost run. Do not act on the `verdict` that `cleanup` writes: neither "change the model" nor "retry the
   endpoint" follows from it. A new run is a new call.

How `cleanup` ends:

| Exit code and document | Program does |
|---|---|
| 0, `status` `DRY_RUN` | Repeat with `--yes`. |
| 0, `status` `CLEANED` | Go on: the run's managed containers and networks are gone. |
| 2, `status` `INCOMPLETE`, no `reason` | Stop and report. Not everything was confirmed: see `failed`, `remaining`, `docker_error` and `finalization`; with `--yes`, `receipt` is `null` when the receipt could not be written, and stderr names the path. |
| 130, `status` `INTERRUPTED` | Stop and report. |
| 2, `status` `BLOCKED`, with `reason` | A refusal. A reason of the first list below: repeat, within the bounded tries. Any other: stop and report. |
| no document | Stop and report. |

`cleanup` with `--yes` writes `result.json` for a lost run when it can, with `infrastructure.reason` `controller_lost`;
that is why step 3 comes first and reads the reason. `report`, `diff` and `apply` refuse a run without `result.json`
with `run-not-sealed`. `cleanup` selects only the managed containers and networks of the run it is given, but its
admission, like a run's, first removes what dead runs left under the same lease. The run directory stays.

With `--yes`, `receipt` in the document is the path of the file that holds the same document: `cleanup.json` in the run
directory. When an owner proof covers the run directory (a run with an application helper), or whether one does cannot be
told, it is `RUN_ID.cleanup.json` beside the run directory instead, because later runs refuse to start once a file is
added there. For the same reason such a run is then not sealed: `status` is `CLEANED`, and `finalization` has `action`
`deferred` and `reason` `run-owner-proof`. Without `--yes`, `receipt` is `null`.

`cleanup` and `leftovers` are experimental ([EXPERIMENTAL.md](EXPERIMENTAL.md)). [CLEANUP.md](CLEANUP.md) covers the
rest of what the runner keeps on the host.

## Network modes and the proof record

`--network` selects the container network:

| Value | Meaning |
|---|---|
| `bridge` | The default. |
| `none` | No network. |
| `endpoint-only` | Stage containers reach only the model endpoint, through one relay. Experimental. Read [SECURITY.md](SECURITY.md) before you use it; Docker needs the `macvlan` driver. A failed containment proof gives `egress-not-contained`. |
| a Docker network name | An existing user-defined network. |
| `host`, `container:ID` | Refused unless `--allow-host-network` is given: `network-mode-refused`. |

A run document has `network.mode` and, per stage, `network.stages`; a run that stopped early can lack both. For `endpoint-only` the containment proof is in
the run directory as `egress/proof.json`: `passed` (true or false), `failed` (the names of the checks that failed)
and `incomplete` (the step that could not run). A run whose proof did not pass is blocked before any stage starts.

## The change record

`changes` in a `run_result` is the record of what the run wrote into its workspace. For a run that stopped early it is
`null` or not there at all. When it is there, it has:

- counts: `added`, `modified`, `deleted`, `mode_only`, `type_changed`, `links`;
- `omitted`: up to 500 entries `{path, rule, kind}` that the hashes leave out, sorted by path, and `omitted_total`
  when there are more than 500.

The rules are `excluded-name:NAME`, `unreadable:EXCEPTION` and `special-file`; the full table is in
[EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md).

`report --run RUN_DIR --results-dir RESULTS_DIR` prints a Markdown account of a run. The text that the agents wrote
is left out unless `--agent-text` is given; it is filtered by patterns, so read it before you post it.

To show or apply the change of a run, pass the run directory (`run_dir` in the document) to `--run`, not the run
ID, and the project the run copied:

- `diff --run RUN_DIR --results-dir RESULTS_DIR --project PROJECT_DIR --format json`, or
  `diff --run RUN_DIR --results-dir RESULTS_DIR --project PROJECT_DIR --stat` for the changed lines per file.
  `--patch FILE` writes the diff to a new file. `--project` defaults to the current directory.
- `apply --run RUN_DIR --results-dir RESULTS_DIR --project PROJECT_DIR --check` prints the actions and writes nothing.
- `apply` without `--check` refuses a run whose `status` is not `PASS` (`run-not-passed`) unless `--allow-failed` is
  given. Without `--yes` and without a terminal it refuses with `confirmation-required`. With `--yes` it writes into
  the project without asking anyone.

The `--run` option of `cleanup` takes the run ID or the run directory. `report`, `diff` and `apply` take the run directory only: with a run ID they refuse with `run-not-found`.

## Image receipts, digests and the image contract

`ensure-image` prints an `image_receipt` (`schema` 1). Its `action` is `reused` (an admitted image was found under the
name, or another trusted name given with `--reuse`), `built` (`--policy build`, or no image was found; it needs
`--pi-version` of an exact reviewed release) or `layered` (`--from-image`). Its fields:

- `alias` (only on a `reused` receipt), `id`, `reference`, `platform`, `created`, `default_user`, `host`;
- `repo_digests`, the Docker `RepoDigests` list. It can be empty for an image built on this host;
- `release_contract`: `release`, `id`, `revision`, `sha256` of the Pi release the image carries;
- `image_contract`: `schema`, `uids`, `default_user`, `clauses` (each `passed` or `failed`), `violations`, and
  `unobserved` (true when the probe reported no observation for the contract, so no clause could be judged);
- `package_list_sha256`;
- `qualification_note`, a sentence, on a `layered` receipt and on a receipt whose Pi release is not the qualified one;
- `name_note`, a sentence, when the command moved an existing name away from an image whose version label or probe
  names another Pi release, or from one whose release cannot be read, or when Docker did not say what had the name.
  If the command then fails or is interrupted, the sentence is in the `message` on stderr.

A built receipt also has `base_image`, `base_digest` and `buildkit`. A layered receipt has `from_image` with
`reference`, `id` and `repo_digests`. `--receipt FILE` writes the receipt to that file and overwrites an existing
file.

`ensure-image --from-image ADMITTED --image NAME --dockerfile FILE` builds the project's Dockerfile on top of an
admitted local image. It needs Docker Engine 25.0.3 or later, `--image` typed on the command line (a saved default
does not count), and a Dockerfile that starts with `FROM pi-base`. It always builds: do not combine it with
`--reuse` or `--policy reuse`.

The image contract ([IMAGE-CONTRACT.md](IMAGE-CONTRACT.md)) is checked by `ensure-image` and by `doctor --probe-image`
(row `image-contract`). `ok` passes, `warn` passes with a note (the image's own user is root; the runner starts the
container as the caller), and `fail` blocks: `reason` `image-contract-violated` (attribution `configuration`), with
the failed clauses in `detail` and `remedy`. A failed clause changes the exit code. If `unobserved` is true, no
clause could be judged: the clauses fail, `ensure-image` and `doctor` report `image-contract-violated`
(configuration), and the program stops and reports.

## Never without a terminal, and what a person must do

Some steps need a person. A program never answers for them:

- `quickstart` without `--yes` and without a terminal asks no Docker and no model server. With `--base-url` it exits 11
  (`environment-needs-confirmation`) and prints the command that a person runs to confirm; with no saved environment
  and no `--base-url` it exits 10. Its `--yes` confirms a model server and a model that a person named.
- With `--endpoint`, `run --prompt-secret` asks for a missing key on the terminal; without the option the run fails with
  exit 3. With the saved environment the option does not ask, and a missing key is exit 2.
- `apply` asks on a terminal; without one it needs `--yes`.
- Left to a person: confirming a saved model environment (`env confirm`, after the person has seen the server and
  model with `env status --no-check`), and storing a key (`secrets set NAME`, typed into the person's own terminal).
  A program reads neither, and never writes a key into a file or onto a command line.

## Preflight reasons

`preflight` gives one reason for a failure. The codes below are read from what its test container reports. The reasons
it gives before its container starts (for example an image, Docker or endpoint input problem) have the attribution
of their row in the lists below and in [REASON-CODES.md](REASON-CODES.md). `run` and `smoke` test the server the same
way, without the chat request that `preflight` sends, and give the same reason in `infrastructure.reason`. A failure
that only the chat request meets, such as `chat-failed`, comes from `preflight` alone.

| `reason` | Program does |
|---|---|
| `endpoint-unreachable` | Retry later with the same model, within the bounded tries. |
| `endpoint-auth-failed` | Stop and report. A person stores the key. |
| `model-not-found` | Stop and report. A person loads the model on the server or corrects the endpoint file. No other model is used. |
| `context-too-small` | Stop and report. A person loads the model with a larger context window or lowers `context_window` in the endpoint file. |
| `endpoint-redirected` | Stop and report. A redirect is never followed. |
| `endpoint-error`, `chat-failed`, `preflight-failed` | Retry later with the same model, within the bounded tries; then stop and report. `stderr_tail` holds the end of the container's log. |
| any other reason | Its attribution: `configuration` means stop and report; `infrastructure` means the first or second list below. Every `endpoint` reason has a row above. |

A `preflight` that passes has no `reason` and exits 0.

## Container launch refusals

When Docker refuses a launch, the process receipt records `started: false`, a `launch_failure` reason and the
evidence for the decision. Docker writes a container ID before it asks the engine to start a container. The
supervisor uses that ID receipt and the engine's recorded start time to distinguish a refusal from an exit
inside a started container. A zero engine start timestamp confirms a refusal regardless of the Docker CLI's
exit code. Cancellation and supervisor failures retain their own outcomes. A child exit of 125 keeps its
normal stage outcome.

| Refused stage | `infrastructure.phase` | `infrastructure.stage` |
|---|---|---|
| Image capability probe | `image` | `image-probe` |
| Filesystem isolation or browser probe | `preflight` | `boundary` or `browser` |
| Endpoint preflight | `preflight` | `preflight` or the numbered preflight label |
| Setup | `setup` | The setup label |
| Agent or agent continuation | `agent` | The agent label |
| Check | `check` | The check label |

Use the Docker reason in `infrastructure.reason` and its remedy. Stop on a Docker refusal and leave any next
attempt to the person who fixes the host. A refusal before any agent ran exits 2 (`BLOCKED`). A refusal after an
agent ran exits 1 (`FAIL`). The Docker CLI's own exit remains in `termination.process_exit_code` when available.
If a later agent is refused, the overall invocation is `invalid`. Completed agents keep their individual
evidence. The refused stage adds to `invocation.attempted_stages` only if an earlier segment of that stage ran.
With JSON output, the stderr failure object gives the same phase, reason and run exit code as the result.
If cleanup is unconfirmed, `termination.reason` is `cleanup_error` and `termination.trigger` is `not_started`.
The verdict still names the refused launch and its phase. Resolve the ownership record through the normal
host admission and recovery paths.

An image-probe refusal in standalone `ensure-image` or `preflight` exits 2. The stdout document and JSON stderr
both carry `phase: image`, `stage: image-probe` and the `process` receipt. When the endpoint preflight itself
is refused, the same fields identify `preflight` as the phase and stage.

## Infrastructure reasons

Every infrastructure reason belongs to exactly one of these two lists. The attribution of a failed `ensure-image`,
`doctor` or `preflight` is the Attribution column of its reason's row in [REASON-CODES.md](REASON-CODES.md).

| Reasons that pass by themselves | What the program does |
|---|---|
| `host-admission-busy`, `experiment-busy`, `project-busy`, `run-busy` | Wait, then repeat the call, within the bounded tries. |

| Group of reasons a person must fix | Reason codes | Who acts |
|---|---|---|
| Docker on this host | `docker-cli-missing`, `docker-context-invalid`, `docker-daemon-unavailable`, `docker-error`, `docker-permission-denied`, `docker-remote`, `docker-too-old`, `unsupported-engine`, `docker-unavailable`, `docker-resources-unusable` | Install, start or configure Docker, then the person repeats the call. |
| Host lease and runner state | `admission-error`, `admission-lock-insecure`, `admission-lock-unavailable`, `host-registry-capacity`, `host-registry-unsafe`, `control_lock_busy`, `accounting-unavailable`, `session-unusable`, `runtime-modified`, `experiment-state-unsafe` | The owner of the state fixes it; do not bypass the lease. `host-registry-unsafe` can also mean that Docker cannot be reached while an earlier run is still on record: check Docker first. |
| Image and stage | `image-build-failed`, `tmp-not-writable`, `browser-admission-failed`, `check_not_started`, `command-failed`, `gateway-python-unsupported` | Fix the image or the cause the message names. |
| Egress of `endpoint-only` | `egress-cleanup-unconfirmed`, `egress-not-contained`, `egress-proof-unavailable`, `egress-relay-exited` | Read the proof and the relay log; do not use `endpoint-only` on that Docker. |
| Inference queue | `inference-quarantined`, `inference-queue-expired` | Reconcile the upstream state; an adjustment needs an approval. |
| Run and evidence | `controller_lost`, `evidence_destination_unavailable`, `evidence_finalization_failed`, `protected-record-invalid`, `apply-failed`, `prune-incomplete`, `unclassified`, `verdict_unavailable`, `internal-error` | Read the record and report it; `internal-error` and `unclassified` are runner defects. |

## When a field is missing

- A `run_result` has no `verdict` when its run did not seal its record, for example: a refused command line or option
  value; a plan, project, endpoint, environment, resources or agent profile file that is missing or not valid; a root
  user; a refused network mode; or an evidence directory that cannot be written. Use the exit code and
  `infrastructure.reason` (or the stderr object); a reason in the first list means retry later, any other stops.
- A `FAIL` run can have only the result document. Read its verdict and infrastructure fields.
- When a command gives an exit code that no row of this page covers, stop and report it.

## Stop reasons

`termination.reason` in a `run_result` says how the stage process of the run ended. The list of this release:

| `termination.reason` | Meaning |
|---|---|
| `not_started` | The run stopped before its next stage or segment started. |
| `completed` | The stage process exited by itself with status 0. Whether the work was verified is the verdict's decision: a process that wrote no trace gives `agent_incomplete`. |
| `process_error` | The process ended with an error exit and no other reason. |
| `timeout` | The stage reached its time limit. |
| `turn_limit`, `token_limit`, `repeated_tool_call` | The stage reached a turn limit, a token limit, or repeated one tool call too often. |
| `log_limit` | The stage wrote more log than allowed. |
| `oom` | The memory limit killed the container. |
| `interrupted` | An interrupt that `steer --message TEXT --interrupt` applied reached the stage, and its process then ended with an error exit. |
| `cancelled` | The run was cancelled. |
| `cleanup_error` | A container could not be confirmed removed. |
| `application_startup_failed`, `application_credential_cleanup` | Application runs only (experimental). |

When `termination.reason` is `interrupted`, a person or program interrupted the stage. Decide on the verdict, not on
this field: the verdict is `cancelled` when the interrupt is what ended the agent and no earlier row of the precedence
applies, and then do not change the model. This field can also say `interrupted` when the agent had already ended with a
failure before the interrupt reached it: the run can then be `agent_incomplete`, or `infrastructure_fault`
(`recovery_error`) when there is no session to continue from.

`termination.trigger` holds the reason that a later `cleanup_error` or `cancelled` replaced, or `controller_lost`
when the process that ran the stage was lost.

The list is closed for a release and grows only in a minor release.
