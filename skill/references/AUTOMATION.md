# Drive the runner from a program

This page is for a program that calls the runner again and again without a person: a scheduler, a wrapper or a
CI job. It names the commands to call, the JSON document each one prints, the fields to read and what to do for
each outcome. The parent agent in a chat reads [SKILL.md](../SKILL.md) instead. For the model server itself and for an
example CI job read [MODEL-SERVERS.md](MODEL-SERVERS.md).

The commands run the script `$SKILL_DIR/scripts/pi_lab.py` with `python3`, where `SKILL_DIR` is the folder that holds
this skill. In the text, a command name such as `diff` stands for that command line. Replace the words in capitals
with real values.

## Rules for a program

- A program always passes `--format json`. With it, a command that runs prints its document on stdout, and a command
  that fails also prints one object on stderr with `status`, `reason`, `phase`, `message`, `remedy` and `exit_code`.
  Without it the five commands print the same document on stdout, but a command line that the parser refuses prints
  no document: stdout is empty and stderr holds the usage line.
- `doctor` prints nothing on stderr, even with `--format json`: its reasons are in its checks (see
  [Where the reason is](#where-the-reason-is)).
- Read the exit code first, then the document. The exit code does not say which outcome a run had; the
  `verdict` does.
- Pass the same `--environment FILE` (the reviewed environment JSON) to `run`, `doctor`, `preflight` and `smoke`.
  Without it `run` probes the baseline capabilities only (`run --help`).
- Never print a key, never read a key file, and never pass a key on the command line.

## The five commands

| Command | `document_type` | `schema` | What it does |
|---|---|---|---|
| `ensure-image` | `image_receipt` | 1 | Reuses an admitted image or builds one. `--receipt FILE` also writes the receipt. |
| `doctor` | `doctor_report` | 1 | Checks prerequisites. `status` is `READY` or `BLOCKED`; `checks` holds one row per check with `status` `ok`, `warn`, `fail` or `skip`. |
| `preflight` | `preflight_report` | 1 | Checks model access from the test container. A failure has `reason` (for example `endpoint-unreachable`) and `remedy`; `process.exit_code` is the container's exit code. A pass has no `status` field: read the exit code. |
| `smoke` | `run_result` | 2 | Runs a built-in tool-use test as one run. Same document as `run`. |
| `run` | `run_result` | 2 | Runs a plan on a project and records the result. Its `status`, `verdict` and `usage_summary` are read as described below. |

`run_result` is the record of [EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md). The same document is written as
`result.json` in the run directory (`run_dir` in the document).

Basic calls. `--endpoint FILE` uses a file in place of the saved environment and skips the session confirmation;
[SKILL.md](../SKILL.md#rules-for-the-parent) says a person must agree to it first. On a host without the image, the
first call builds it, because a build needs `--pi-version`. `--image` names the image, so a later default does not
change the call. Pi 1.11.0 is the default, reviewed and not qualified, and 1.5.2 is the qualified release.

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image --format json --image pi-agent-tests:core-1.11.0 --pi-version 1.11.0
python3 "$SKILL_DIR/scripts/pi_lab.py" doctor --format json --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --lock-file LOCK_FILE
python3 "$SKILL_DIR/scripts/pi_lab.py" preflight --format json --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --results-dir RESULTS_DIR --lock-file LOCK_FILE
python3 "$SKILL_DIR/scripts/pi_lab.py" smoke --format json --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --results-dir RESULTS_DIR --lock-file LOCK_FILE
python3 "$SKILL_DIR/scripts/pi_lab.py" run --format json --project PROJECT_DIR --plan PLAN_FILE --endpoint ENDPOINT_FILE --environment ENVIRONMENT_FILE --results-dir RESULTS_DIR --lock-file LOCK_FILE
```

`smoke` runs its own built-in plan in its own workspace, so `--project` and `--plan` do not apply to it and are left
out. `doctor` has no `--results-dir`. `doctor --probe-image` adds the rows `image-probe`, `pi-release-contract`,
`tmp-writable` and `image-contract` (see [Image receipts and the image contract](#image-receipts-digests-and-the-image-contract)).
`doctor --skip-network` skips the host model-list probe.

## Where the reason is

A failed command names its reason in one field, which depends on the document. Read that field, and the remedy
next to it, and not a top-level field that the document does not have:

| Document | Reason | Remedy | Notes |
|---|---|---|---|
| `image_receipt` (`ensure-image`) | `reason` | `remedy` | Top level. |
| `preflight_report` | `reason` | `remedy` | Top level, on a failure only. `process.exit_code` is the container's exit code. |
| `run_result` (`run`, `smoke`) | `infrastructure.reason` | `infrastructure.remedy`, when the failure has one | The `verdict` repeats the reason in `verdict.reason`. A refused command line (`invalid-arguments`) has no remedy in the document: with `--format json` it is on stderr. |
| `doctor_report` | none at top level | `next_steps`: one line `[check] remedy` for each blocking check | Each check row with `status` `fail` has `reason` when the code names one, and `remedy`. |
| `run_cleanup`, `run_leftovers` (refusals) | `reason` | `remedy` | Top level. |

A failing `doctor` has no `exit_code` field: it exits 2 when a check fails, and 3 when the only failure is a missing key.

## Exit codes

The five commands share these exit codes.

| Code | Meaning | What to do |
|---|---|---|
| 0 | Pass: `run` or `smoke` with `status` `PASS`; `doctor` `READY`; `ensure-image` or `preflight` succeeded. | Go on. |
| 1 | `run` or `smoke` ended `FAIL`, `RECOVERED` or `ASSISTED`. | Read `verdict`; act on its attribution. |
| 2 | Blocked, interrupted (`status` `INTERRUPTED`), a wrong command line (`reason` `invalid-arguments`), or a failed `doctor` or `preflight` check. | Read the reason and the remedy in the field that [Where the reason is](#where-the-reason-is) names. Fix the input, or act on the attribution. |
| 3 | A key is missing. | Stop. A person stores the key (see [Left to a person](#never-without-a-terminal-and-what-a-person-must-do)). |
| 10 | No environment saved. | Stop and ask the person for the server and model. |
| 11 | The saved environment is not confirmed for this session. | Stop. A person confirms it. |
| 12 | The saved environment is broken. | Stop and report `reason` and `detail`. |
| 70 | Internal error of the runner. | Stop and report it. Do not change model or options to get past it. |
| 130 | Interrupted by a signal. | Stop. A run that was interrupted has `status` `INTERRUPTED`; clean it up (see [After a killed supervisor](#after-a-killed-supervisor)). |

Codes 10 to 12 come from the environment commands (`env status`, `quickstart`) and from `delegate`. A run reports
the same states with `reason` and exit 2.

## Verdict

`run` and `smoke` write a `verdict` object after the run is sealed. It is the one answer a caller acts on:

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
| `reason` | the reason code or the termination reason the outcome comes from |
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

What a program does with each attribution:

| `attribution` | What to do |
|---|---|
| `none` | Nothing to fix. Accept the run by your own gate; `pass_recovered` and `pass_assisted` are not plain passes. |
| `model` | Give the task to another model, or change the task. Do not retry the same model unchanged. |
| `endpoint` | Try again later with the same model. |
| `infrastructure` | Try again later with the same model. |
| `configuration` | Stop and report. Do not retry until the input changes. |
| `operator` | Stop and report. A person cancelled the run. |

The verdict is derived from the record: a failed run that no row names is `infrastructure_fault` with reason
`unclassified`, never a model failure. A run that stops before any agent stage has status `BLOCKED` and exit 2, even
when its outcome is an endpoint or setup outcome: the exit code does not tell which outcome it is, the `verdict` does. `verdict` is listed as experimental in [EXPERIMENTAL.md](EXPERIMENTAL.md).

## Usage and budgets

Each `run_result` has `usage_summary`, one row for each stage the runner launched, in launch order:

```json
{"schema": 1, "stages": [
  {"stage": "agent-1-dev", "kind": "agent", "wall_seconds": 12.3, "turns": 2,
   "tokens": {"input": null, "output": null, "total": null, "reported": false},
   "limits": {"plan": {"timeout_seconds": 900, "max_turns": 24, "max_total_tokens": 500000},
              "effective": {"timeout_seconds": 900, "max_turns": 24, "max_total_tokens": 500000}}}]}
```

`kind` is `preflight`, `setup`, `agent` or `check`. A token count that the model server did not report is `null`,
never `0`; `tokens.reported` says whether the total is known. Limits appear for agent stages only.

Where the budgets are set:

- In the plan, per agent: `timeout_seconds`, `max_turns` and `max_total_tokens`.
- In `run`, for every agent stage of the run: `--max-turns` (1 to 100), `--max-total-tokens` (1 to 10000000) and
  `--agent-timeout-seconds` (1 to 3600). Without them the plan values stay.
- While a stage runs, `extend-budget` adds to or sets its ceilings: `--turns`, `--timeout` and `--tokens` take
  `+N` or a new ceiling; `--stage` and `--run` select the stage and the run; `--wait-seconds` waits up to 10
  seconds for the supervisor to apply it.

The run budget options are experimental, and they are refused with `--compiled-plan`
([EXPERIMENTAL.md](EXPERIMENTAL.md)).

## Host lease and busy runs

Every run takes one host lease. Its default is the shared per-user lease, so every checkout of the runner on
the account waits for the same lease. `PI_LAB_LOCK_FILE` sets another default; `--lock-file` sets one call's
lease. Calls that must not run together must use the same lease file.

- `--lock-wait-seconds N` waits up to N seconds (0 to 3600; default 0, which fails at once).
- A busy lease gives `reason` `host-admission-busy` (attribution `infrastructure`, exit 2). The run document
  then has `infrastructure.holder` with `pid`, `op`, `started_unix` and `age_seconds` (and `run_id` when the holder
  had one). The holder report is experimental ([EXPERIMENTAL.md](EXPERIMENTAL.md)).
- A holder whose process no longer exists is stale only in the record: the operating system releases the lease
  when its process ends. Do not delete the lease file or use another lease to get past it.

## After a killed supervisor

If the process that ran `run` was killed, its Docker containers and networks can remain. For that one run:

1. `cleanup --run RUN_ID --results-dir RESULTS_DIR --lock-file LOCK_FILE --json` reports the managed Docker resources
   of the run as one `run_cleanup` document, on success as well as on a refusal (`dry_run` is true without `--yes`).
2. `cleanup --run RUN_ID --results-dir RESULTS_DIR --lock-file LOCK_FILE --json --yes` removes the managed Docker
   resources of that run only. The run itself stays. It removes nothing else.

Pass the same `--lock-file` as the run was admitted under. Otherwise cleanup refuses with `cleanup-lease-mismatch`, and
its remedy names the lease to repeat with.

`leftovers --results-dir RESULTS_DIR --json` lists the containers and networks that remain, as one `run_leftovers`
document. Both commands are experimental ([EXPERIMENTAL.md](EXPERIMENTAL.md)). The steps are the ones of
[CLEANUP.md](CLEANUP.md).

## Network modes and the proof record

`--network` selects the container network. Its values:

| Value | Meaning |
|---|---|
| `bridge` | The default. |
| `none` | No network. |
| `endpoint-only` | Stage containers reach only the model endpoint, through one relay. Experimental. Read [SECURITY.md](SECURITY.md) before you use it. Docker needs the `macvlan` driver for it. |
| a Docker network name | An existing user-defined network. |
| `host`, `container:ID` | Refused unless `--allow-host-network` is given (`reason` `network-mode-refused`). |

The run document has `network.mode` and, per stage, `network.stages`. For `endpoint-only` the containment
proof is in the run directory as `egress/proof.json`: `passed` (true or false), `failed` (the names of the checks
that failed) and `incomplete` (the step that could not run). A run whose proof did not pass is blocked before
any stage starts (for example with `egress-not-contained`).

## The change record

`run_result` has `changes`, the record of what the run wrote into its workspace:

- counts: `added`, `modified`, `deleted`, `mode_only`, `type_changed`, `links`;
- `omitted`: up to 500 entries `{path, rule, kind}` that the hashes leave out, sorted by path, and `omitted_total`
  when there are more than 500.

The rules are `excluded-name:NAME` (a path under an excluded name such as `.git` or `node_modules`),
`unreadable:EXCEPTION` and `special-file`. Paths in `omitted` are counted and not applied. The full table is in
[EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md).

`report --run RUN_ID --results-dir RESULTS_DIR` prints a Markdown account of a run. The text that the agents wrote
is left out unless `--agent-text` is given, and then it is filtered by patterns: read it before you post it.

To show or apply the change of a run:

- `diff --run RUN_ID --results-dir RESULTS_DIR --format json` (`--stat` or `--patch FILE` for other output).
- `apply --run RUN_ID --results-dir RESULTS_DIR --project PROJECT_DIR --check` prints the actions and writes
  nothing.
- `apply` without `--check` refuses a run whose `status` is not `PASS` (`run-not-passed`) unless `--allow-failed`
  is given. Without `--yes` and without a terminal it refuses with `confirmation-required`. With `--yes` it
  writes into the project without asking anyone.

## Image receipts, digests and the image contract

`ensure-image` prints an `image_receipt` (`schema` 1). Its `action` is `reused` (an admitted image was found
under the name, or another trusted name given with `--reuse`), `built` (`--policy build` or no image was found;
it needs `--pi-version` of an exact reviewed release) or `layered` (`--from-image`). Its fields:

- `alias` (the name the image runs under), `id`, `reference`, `platform`, `created`, `default_user`;
- `repo_digests`, the Docker `RepoDigests` list. It can be empty for an image built on this host;
- `release_contract`: `release`, `id`, `revision`, `sha256` of the Pi release the image carries;
- `image_contract`: `schema`, `uids`, `default_user`, `clauses` (each `passed` or `failed`), `violations`;
- `package_list_sha256`; `host`.

A built receipt also has `base_image`, `base_digest` and `buildkit`. A layered receipt has `from_image` with
`reference`, `id` and `repo_digests`. `--receipt FILE` writes the receipt to a new file.

`ensure-image --from-image ADMITTED --image NAME --dockerfile FILE` builds the project's Dockerfile on top of an
admitted local image. It needs Docker Engine 25.0.3 or later, `--image` typed on the command line (a saved default
does not count), and a Dockerfile that starts with `FROM pi-base`. It always builds: do not combine it with
`--reuse` or `--policy reuse`.

The image contract ([IMAGE-CONTRACT.md](IMAGE-CONTRACT.md)) is checked by `ensure-image` and by `doctor --probe-image`
(the row `image-contract`). `status` `ok` passes, `warn` passes with a note (the image's own user
is root; the runner starts the container as the caller), and `fail` blocks: `reason` `image-contract-violated`
(attribution `configuration`), with the failed clauses, their paths and remedies in `detail` and `remedy`. Only a
failed clause changes the exit code.

## Never without a terminal, and what a person must do

Some steps need a person. A program never answers for them:

- `quickstart` without `--yes` and without a terminal contacts nothing and exits 11. Its `--yes` confirms a model
  server and a model that a person named.
- `run --prompt-secret` asks for a missing key on the terminal. Without it, a missing key fails with exit 3.
- `apply` asks on a terminal; without one it needs `--yes` (see [The change record](#the-change-record)).
- Left to a person: confirming a saved model environment (`env confirm`, after the person has seen the server
  and model with `env status --no-check`), and storing a key (`secrets set NAME`, typed into the person's own
  terminal). A program reads neither, and never writes a key into a file or a command line.

## Stop reasons

`termination.reason` in a `run_result` says how the stage process of the run ended. The list of this release:

| `termination.reason` | Meaning |
|---|---|
| `not_started` | The run stopped before any stage started. |
| `completed` | The process ended with a verified completion. |
| `process_error` | The process ended with an error exit and no other reason. |
| `timeout` | The stage reached its time limit. |
| `turn_limit`, `token_limit`, `repeated_tool_call` | The stage reached a turn limit, a token limit, or repeated one tool call too often. |
| `log_limit` | The stage wrote more log than allowed. |
| `oom` | The memory limit killed the container. |
| `interrupted` | The stage was ended by an interrupt that `steer --message TEXT --interrupt` applied. |
| `cancelled` | The run was cancelled. |
| `cleanup_error` | A container could not be confirmed removed. |
| `application_startup_failed`, `application_credential_cleanup` | Application runs only (experimental). |

When `termination.reason` is `interrupted`, a person or program interrupted the stage, so don't change the model
because of it. The verdict can still say `agent_incomplete` with attribution `model`.

`termination.trigger` holds the reason that a later `cleanup_error` or `cancelled` replaced, or `controller_lost`
when the process that ran the stage was lost.

The list is closed for a release and grows only in a minor release.
