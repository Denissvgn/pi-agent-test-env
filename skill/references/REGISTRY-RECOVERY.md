# Registry admission diagnostics and recovery

Host admission reconciles prior owned execution under the same-user lease before
dispatch. A failed prerequisite remains `host-registry-unsafe`, `BLOCKED`, exit 2.
Capacity exhaustion and a busy lease retain their separate reasons. The default
lease selection, including the existing legacy-path compatibility, is unchanged.

## Qualification scope

The [native ARM64 release campaign](../QUALIFICATION.md#stable-4120-release-campaign)
used an existing dedicated lease on the same host for three registry cases:

- `registry-inspect` reported a healthy, nonempty registry with no pending records
  and left it unchanged.
- `registry-recover` used a new output directory after a killed owner left a
  running container. It removed the container, released its records and wrote
  the recovery receipt. The next admission succeeded.
- `registry-compact --dry-run` selected released records and changed nothing.
  Manual `registry-compact` then archived the released records and preserved the
  one unreleased record. The next admission reconciled that record and succeeded.

Other registry states, including damaged, quarantined or application-helper
records and interrupted compaction, remain experimental. Automatic compaction
at a terminal close, `leftovers` and `cleanup --run` are also experimental.
See the [stability table](../QUALIFICATION.md#stability) and
[experimental features](EXPERIMENTAL.md).

## Diagnostic contract

Standalone admission failures and sealed run/smoke infrastructure failures can
include an additive `registry_diagnostic` object with schema 1. It does not replace
the run-level infrastructure phase or change invocation/task scoring.

```json
{
  "reason": "host-registry-unsafe",
  "registry_diagnostic": {
    "schema": 1,
    "phase": "persist_absent",
    "condition": "filesystem_operation_failed",
    "operation": "directory_fsync",
    "os_error": "io_error",
    "effects": "may_have_occurred"
  }
}
```

All diagnostic strings come from closed host catalogs. They contain no paths,
keys, command output, prompts, receipt payloads or raw exception messages.
`error_digest` is a correlation value; matching guessed messages or hashes does
not establish a cause. Invalid diagnostic objects cannot supply public fields.

| Field | Meaning |
| --- | --- |
| `phase` | Registry initialization/inventory, qualification service/preworker cleanup, ordinary application cleanup, daemon observation, inference termination, writer inspection/termination, absent persistence, network cleanup, sensitive recovery, private-store cleanup, release persistence, registry write, terminal close, recovery receipt, or registry compaction; `unspecified` is a bounded fallback |
| `condition` | The failed closed prerequisite, such as `application_cleanup_pending`, `owned_application_cleanup_required`, `daemon_changed`, `ownership_mismatch`, `cleanup_proof_invalid`, or `filesystem_operation_failed` |
| `operation` | The enclosing operation: validation, inventory/record/proof read, temporary creation, file write/fsync, atomic replacement, temporary cleanup, directory open/fsync, daemon info, container/network inspection/removal, purge, archive open/read/append, or record removal |
| `os_error` | `none`, `permission_denied`, `read_only`, `storage_exhausted`, `io_error`, `missing`, `unsafe_link`, `invalid_operation`, `unsupported`, `resource_exhausted`, or `other` |
| `effects` | `none_observed` or `may_have_occurred`; an attempted mutation remains visible even if its error is caught and rethrown later |

Atomic replacement may succeed before directory fsync fails. An error does not
mean the registry was unchanged. Diagnostics do not authorize skipping checks on
a later admission, and `none_observed` is scoped to the reported operation rather
than a claim about every other host process.

## When a container counts as absent

A container of this runner counts as absent only when two observations agree: the
inspect of its recorded name or id did not succeed, and the query of all containers
for the label `org.pi-agent-test-env.launch` with the recorded launch id succeeded and
listed nothing. The wording of Docker's error does not matter. A container that was
renamed is found by its label: it is neither absent nor removed, so remove it yourself
after you have identified it. When the query fails, times out or cannot be read, or
while the `docker run` command of the launch is still at work, the answer stays
unknown and the record stays pending.

The BuildKit builder is created by buildx and carries no launch label; its absence is
still read from Docker's message. The recovery of application owner records keeps its
own, stricter rule; see [APPLICATION-OWNER-CLEANUP.md](APPLICATION-OWNER-CLEANUP.md).

## Inspect without recovery

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" registry-inspect --lock-wait-seconds 30
```

Inspection opens the existing lease without creating it, changing permissions,
rewriting its header or replacing its inode. It holds exclusive flock while
reading so cooperating mutating controllers cannot overlap. Missing, insecure,
replaced or busy leases deny the operation. `--lock-file` must identify the
original reviewed lease; selecting another lease cannot bypass a safety block.

Inspection performs bounded registry and retained-history validation. It uses no
Docker, model or application requests, does not quarantine records, and does not
purge or update anything. The JSON includes counts and validated launch UUID
references for pending records and released application helpers, never private
paths. Required referenced cleanup evidence is still read.

The report also carries `capacity` (committed records, the 8,192 limit and the
warning threshold) and `warnings`. From 75% of the limit (6,144 records) the
warning has reason `registry-nearly-full` and the remedy to run
`registry-compact`; `doctor` reports the same warning in its `host-registry`
check, which counts record names beside the lease without taking it.

`OBSERVED` / exit 0 means those passive checks completed. The report always has
`admission_authorized: false` and lists untested daemon/writer observations,
inference termination, sensitive recovery, writes/fsync and durable release.
`BLOCKED` / exit 2 includes the available closed diagnostic. Inspection is not a
qualification receipt or proof that reconciliation will succeed.

## Recover prior ownership without fresh dispatch

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" registry-recover \
  --lock-wait-seconds 30 --output-dir /path/to/new-owner-recovery
```

Explicit recovery uses the original existing lease and the ordinary
reconciliation predicates. It can stop positively owned abandoned containers,
clean dependent resources and sensitive snapshots, and commit record transitions
only as permitted by those predicates. It has no force-release option. It never
launches a new container, probe, participant or inference request and performs no
automatic retry. No model environment is needed for these registry commands.

The output directory must be new and outside the lease, registry and retained
execution/mount/private paths. Recovery creates an owner-only directory and
durably writes `recovery.json` before attempting reconciliation. If this initial
receipt cannot be persisted, reconciliation does not start. Keep recovery
evidence separate from old campaign results and receipts.

The receipt directory and its parent remain bound to open directory descriptors
throughout recovery. Publication and temporary cleanup use those descriptors;
replacing a path with a symlink or another directory cannot redirect a write.
Before each publication, the original namespace, owner-only modes and previous
receipt identity/content are rechecked. Changed, linked or tampered receipts
block publication instead of being overwritten. Receipt size is bounded to 4 MiB.

The report records a new invocation UUID, runner content hash, lease device/inode,
registry identity, before/after counts, changed launch UUID/status transitions
and reconciliation outcome. It is informational, not authority for a later
admission. After-observation or final receipt failures remain explicit; a second
failure cannot replace an already recorded primary denial. A hard process kill
may leave the initial `RUNNING` receipt; it does not establish completed cleanup.
An interruption during the final registry observation still attempts one terminal
receipt under the held lease. An interruption during receipt publication is
reported as unconfirmed and is not retried automatically.

| Outcome | Meaning |
| --- | --- |
| `RECONCILED` / 0 | Existing reconciliation completed; a fresh operation must still pass normal admission |
| `BLOCKED` / 2 | A prerequisite or receipt-persistence requirement failed; inspect phase/condition and possible partial effects |
| `INTERRUPTED` / 130 | Explicit interruption; partial transitions may be recorded, and no automatic continuation follows |

All reports retain `admission_authorized: false`. A final receipt persistence
failure can block the command even when `reconciliation` is `completed`; this
does not imply that successful physical cleanup was rolled back.

## Compact released records

Every container start and every network leaves a record, and the registry holds
at most 8,192. Compaction keeps a long-running host below that limit by moving
released records into an archive:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" registry-compact --dry-run
python3 "$SKILL_DIR/scripts/pi_lab.py" registry-compact --lock-wait-seconds 30
```

It takes the existing lease exactly as inspection does: it never creates the
lease or the registry, and a busy lease is `host-admission-busy`. It uses no
Docker or model requests. A record is selected only when all of these hold:

- its status is `released` and its kind is container, network or builder;
- it is not an application-helper record (`application_helper`, schema 3, an
  owner cleanup contract or a qualification cleanup field) and has no owner
  proof (index, selection, anchor or custody entry) in the owner-proof stores;
- no pending, quarantined, application-helper or owner-proof record shares its
  generation or run root or names its launch id.

Each selected record is appended, with an `archived_at` time, as one JSON line
to the owner-only `released-archive.jsonl` in the registry directory. The archive
file and the directory are synced to disk, and only then are the record files
removed. A crash between the two steps leaves records that are both archived and
present; the next compaction recognises them by launch id, removes the files and
writes no second line. A torn final line, which a crash during the append can
leave, is cut back to the last complete line; its records were never removed. An
archived copy that differs from the present record, a malformed line or an
insecure archive blocks compaction with `host-registry-unsafe` in phase
`registry_compaction`, and nothing is removed.

Admission, reconciliation and history validation never read the archive; it is
the durable record of what was compacted, not ownership authority. Pending,
quarantined, application-helper and owner-proof records stay byte for byte.

Automatic compaction at a normal terminal close is experimental. It runs when
more than half of the limit (4,096 records) is in use. A refused automatic
compaction leaves every record in place and does not fail the run.
`registry-compact` then reports the cause.

| Outcome | Meaning |
| --- | --- |
| `COMPACTED` / 0 | `before`, `after`, `selected`, `archived` and `already_archived` give the counts |
| `DRY_RUN` / 0 | With `--dry-run`: `selected` is what would be archived; nothing changed and no archive is created |
| `BLOCKED` / 2 | The lease, the registry or the archive refused; no record was removed unless `effects` says it may have been |
| `INTERRUPTED` / 130 | Explicit interruption; the next compaction completes an interrupted removal |

Clients released before compaction refuse a registry directory that contains
`released-archive.jsonl` as an unknown entry and dispatch nothing. Keep older
clients that share the lease quiesced, as for other registry format changes.

## What one run left behind

`leftovers` and `cleanup --run` are experimental.

A supervisor removes each container it started. When the supervisor itself is
killed, or Docker restarts, a container can stay. The next operation that takes
the lease reconciles it, and so does `registry-recover`. Two commands answer the
question for one run without starting anything.

Every container the runner starts with the worker image carries
`org.pi-agent-test-env.managed=1` and `org.pi-agent-test-env.run=<run id>`. The
value is `none` for a container outside a run: an image probe of `ensure-image`
or `doctor`, or the shared inference gateway of an experiment. Networks the
runner creates carry both labels as well. Application helper containers carry
the run label only, because their cleanup needs the owner's proof. The BuildKit
container of an image build carries no label, because the buildx
`docker-container` driver has no option for one. The run label names a run; the
launch and registry labels and the registry records remain the only ownership
authority.

```bash
docker ps -a --filter label=org.pi-agent-test-env.run=RUN_ID
python3 "$SKILL_DIR/scripts/pi_lab.py" leftovers [--run RUN] [--json]
python3 "$SKILL_DIR/scripts/pi_lab.py" cleanup --run RUN [--yes] [--json]
```

`RUN` is a run id or a run directory. A run id is looked up in `--results-dir`.

`leftovers` reads Docker and the run directories and changes nothing. It lists
each labelled container and network with its name, state, age and run id when
its run is sealed (`result.json` exists) or when no operation holds the lease of
an unsealed run: the lease that its stages recorded, else the one of
`--lock-file`. Such a run is listed as `supervisor_gone`. That is certain only
for a recorded lease whose file is still there. Otherwise the run may still be
going under a lease that this test does not see: `status` then does not say that
the supervisor is gone, and `leftovers` prints no `cleanup` command. `leftovers`
tests a lease with a momentary shared probe and never creates or writes the
lease file. Resources of an active run are counted, not listed. Resources
labelled `none`, and resources whose run directory is not in `--results-dir`,
appear under `unclassified`.

`cleanup` without `--yes` prints what it would remove and changes nothing: no
lease is taken and the registry is not reconciled. With `--yes` it:

1. takes the host lease without waiting; a busy lease is `host-admission-busy`,
   exit 2, because an operation is active;
2. lets the registry reconcile, exactly as any admission does; a registry that
   refuses is `host-registry-unsafe`, exit 2, and nothing is removed;
3. removes the containers and then the networks that carry both the managed
   label and this run id, by Docker ID and never by a name pattern;
4. confirms their absence with `docker ps -aq` and `docker network ls -q`
   filtered by both labels;
5. seals an unsealed run as a lost controller, with the cleanup recorded in
   `controller_interruption`; such a run never ends as `PASS`;
6. writes the receipt, `cleanup.json`, into the run directory and prints its
   path. `reconciled` lists what the registry's reconciliation removed and
   `removed` what the label pass removed.

When an owner proof covers the run directory, or whether one does cannot be told,
steps 5 and 6 add nothing to it, because later runs refuse to start once a file is
added there: the run is not sealed (`finalization` is `deferred` with the reason
`run-owner-proof`), and the receipt is `RUN_ID.cleanup.json` beside the directory.

| Outcome | Meaning |
| --- | --- |
| `DRY_RUN` / 0 | Without `--yes`: the selection is reported and nothing changed |
| `CLEANED` / 0 | Nothing with both labels remains for this run |
| `INCOMPLETE` / 2 | A removal failed, absence was not confirmed, or Docker could not be asked; the run is not sealed by this attempt |
| `INCOMPLETE` / 2, `receipt` is `null` | The receipt could not be written; stderr names its path. The report says what was removed |
| `INTERRUPTED` / 130 | Explicit interruption; the receipt records what was removed so far |

Cleanup deletes and edits no registry record. It refuses a run whose stages
recorded another lease (`cleanup-lease-mismatch`) and names the `--lock-file` to
use. A run killed before its first stage records no lease; cleanup then trusts
the selected lease. It leaves alone anything that lacks either label, including
application helper containers; those need
[retained application ownership cleanup](APPLICATION-OWNER-CLEANUP.md). It does
not seal an experiment attempt, which `experiment-resume` reconciles, or a
`preflight` or `browser-check` directory, which has no attempt record.

`status` prints one line with the number of containers and networks that still
carry the run's label, or `unknown` when Docker cannot be asked.

## When an application helper keeps the lease blocked

A run with a native tool budget or a compiled application uses an application helper. When
such a run ends, the runner seals it and then publishes an owner proof, which lists every file
of the run directory; the next operation starts only with that proof. After a killed supervisor,
a cleanup that was not confirmed or a proof that could not be written, and after a change of
the run directory, every operation under the lease ends with `host-registry-unsafe`. Versions up
to 4.11.0 left the lease like that after every run with an application helper, also after one
that passed.

Before a native tool budget or compiled application starts a stage, the runner checks the actual
workspace copy against the owner proof's rules. Entries must belong to the runner user and be on the
workspace filesystem. Symbolic links, hard links, special files, and entries writable by the group or
others are unsupported. The workspace may contain up to 4,096 entries and 256 MiB of file data, with
at most 16 MiB per file. A refusal with `owner-proof-workspace-unsupported` gives a workspace-relative
path or the limit where available. Fix the entry, exclude it from the copy with `--exclude`, or use a
smaller checkout. Retry with the same lease. This refusal leaves no application helper custody record.
The compiled application's credential checks also apply.

The runner checks custody again at the end of the run. Growth or changes during a run can still leave
its workspace or retained evidence outside what the proof can record. If the proof cannot be published,
the run fails or stays `INTERRUPTED`, and the lease blocks later runs.

A runner that is killed between the seal and the proof leaves a `result.json` that says `PASS`, and a blocked lease.
That result does not count: `status` and `runs list` show such a run as `RUNNING`, and `report`, `diff` and `apply`
refuse it with `run-not-sealed`. `experiment-report` does not look for the proof: it counts a trial by its
`result.json`. A trial of a parallel experiment is shown as `RUNNING` too until the experiment gives its lease back,
because its proof is published then.

Nothing repairs such a lease: `registry-recover` and `cleanup` are refused for the same reason, and
`application-owner-recover` needs records that an ordinary run does not keep. Go on with a new lock file,
after these steps. `LEASE` is the blocked lock file; `doctor` names it in its check `host-lock`.

1. Run `registry-inspect --lock-file LEASE`. `host-admission-busy` means that an operation is still
   going: wait for it. Go on only when the status is `BLOCKED` and the `phase` in
   `infrastructure.registry_diagnostic` is `application_cleanup`. Note the `registry_id`.
2. List the containers and networks of this lease that still exist, in the Docker context that the runs used:

   ```bash
   docker ps -a --filter label=org.pi-agent-test-env.registry=REGISTRY_ID
   docker network ls --filter label=org.pi-agent-test-env.registry=REGISTRY_ID
   ```

   Remove each listed container with `docker rm -f NAME`, then each listed network with
   `docker network rm NAME`, and list again. Go on only when both commands succeed and list nothing.
3. Choose a new file outside every project, for example `operation-2.lock` beside `LEASE`, and set
   `PI_LAB_LOCK_FILE` to its absolute path for every later call, or pass it as `--lock-file`. Everything
   that shared `LEASE` has to change to the new file: two lock files do not exclude each other.
4. Leave `LEASE`, `LEASE.registry` and `LEASE.registry.owner-proofs` as they are. The old runs stay readable.
   `runs prune` keeps those with an application helper. Once nothing uses `LEASE` any more, you may delete their
   directories yourself; do so for a run whose supervisor was killed, because it can still hold private files
   of its helper.

## Choosing the next action

- For filesystem errors, inspect the actual host access/storage condition for
  the reported operation. A successful passive read does not prove write/fsync
  access. Preserve the lease and registry while correcting the condition.
- For historical qualification or ordinary application-cleanup failures, use the
  owning cleanup procedure and retained evidence. A `released` label or missing
  container does not replace required proof. Generic recovery does not authorize
  unresolved application helpers.
  [Retained application ownership cleanup](APPLICATION-OWNER-CLEANUP.md) describes
  the explicit inspection, typed terminal/snapshot evidence and separately
  retained ordinary-helper cleanup receipt. Unsupported owner scopes stay blocked.
- For daemon, writer or inference uncertainty, establish the exact required
  identity and termination evidence. Never remove a mismatched writer.
- For capacity failure, run `registry-compact` with the same lease. It archives
  released records that no retained ownership needs and never raises the limit.
  When pending, quarantined or owner-proof records themselves fill the registry,
  resolve them with `registry-recover` or the owner cleanup procedure first.

Run-level preflight exceptions can leave physically absent records for the next
admission because normal terminal close follows a successful context-body exit.
Reconciliation intentionally revalidates those records. When pending records
exist, older released ordinary application helpers may also require retained
cleanup evidence. A run with an application helper is closed normally however it
ended, because the next admission needs its proof; without a confirmed cleanup no
proof is published. Changing this lifecycle requires a separate reviewed contract.

A later successful recovery does not change the old campaign's outcome or resume
paused testing. After authorized environment recovery, use a fresh ordinary
preflight with the same exact endpoint/model/image and original lease. An
unavailable API must retain its own failure with zero participant stages.
