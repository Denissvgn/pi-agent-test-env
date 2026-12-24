# CPU, memory, builder, and concurrency budgets

## What is enforced

Every child launched by `pi_lab.py` has a finite Docker CPU quota, memory limit,
combined memory-plus-swap limit equal to memory (no additional swap), and a PID
limit. This includes capability probes, preflight, setup, Pi, Chromium, and tests.
The entire process tree shares its container quota; launching extra subprocesses
does not multiply its CPU or memory allowance. Linux counts threads as tasks for
PID limits, so a browser can hit the PID limit even with few visible processes.

The built-in defaults request:

```json
{
  "schema": 1,
  "runtime": {"cpus": 2, "memory": "4g", "pids_limit": 256, "jobs": 2},
  "build": {"cpus": 2, "memory": "4g", "max_parallelism": 2, "timeout_seconds": 1800},
  "host_budget": {"cpu_fraction": 0.5, "memory_fraction": 0.5}
}
```

Use `--resources path/to/policy.json`. Unknown fields, zero/unlimited CPU,
negative/unlimited RAM, nonfinite numbers, and out-of-range process/time settings
are rejected. CLI runtime overrides are `--cpus`, `--memory`, `--pids-limit`, and
`--jobs`. Image-build overrides are `--build-cpus`, `--build-memory`,
`--build-parallelism`, and `--build-timeout`.

Requested CPU and memory for runtime and build are independently capped against
Docker's **total allocated** `NCPU` and `MemTotal`, not the host physical CPU count
or a promise of currently unused capacity. Both default fractions are 0.5. A
policy can explicitly change them up to 0.9; never increase them just to hide a
failure. Small allocations may produce too little RAM for Chromium or compilation;
report the shortfall and request a bounded adjustment.

Examples (assuming at least 8 GiB allocated to Docker):

| Docker allocation | Runtime request | Effective CPU cap |
|---|---|---|
| 8 logical CPUs | 2 | 2 CPU-equivalents |
| 2 logical CPUs | 2 | 1 CPU-equivalent |
| 1 logical CPU | 2 | 0.5 CPU-equivalent |

`--cpus 2` means the time budget of two logical CPUs, not 2% of the computer,
exclusive physical cores, CPU affinity, or a reservation. Docker may schedule
threads across multiple cores and throttle their aggregate CPU time. `--cpu-shares`
alone is a relative weight, not a hard cap; this runner does not rely on it.
`--cpuset-cpus` is intentionally not guessed from macOS core IDs.

`assets/resources/low-impact.json` requests 1 CPU, 2 GiB, 256 PIDs and 1 job, and
limits an image build to match. `ensure-image --policy reuse` never builds; a
build needs an exact reviewed Pi release (`--pi-version`), has its own finite
budget and sends only the build context, which for the bundled Dockerfile is the
`docker/` directory. Do not move to a newer Pi release or replace an image that
was already qualified without saying so.

## Workload parallelism

Each trial executes one stage at a time. An implementation agent, reviewer, and
independent verifier within that trial do not run concurrently. Schema-2 mode
permits overlap between two independent owned trial snapshots. All subcommands that touch Docker
also take the same-user host lock:

```text
~/.local/state/pi-agent-test-env/operation.lock
```

A second cooperating invocation exits busy by default, or waits with
`--lock-wait-seconds 300`. The lease stays held by cooperating host controllers until they exit;
the file remains to avoid unlink races. Registry-aware clients reconcile surviving
ownership after lease release instead of assuming all containers stopped. Do not select different lock files merely
to bypass the budget. An absolute `PI_LAB_LOCK_FILE` replaces the default for every
command's `--lock-file`; its adjacent `.registry` is a separate ownership history.
Use it only for a deliberately dedicated lease, such as one qualification campaign.
Clients on different leases do not exclude each other, and a dedicated lease never
reads, resolves or bypasses the shared registry's retained ownership.
This is not a scheduler for other users, other tools, or the
whole Docker daemon. If you introduce separate parallel jobs, the aggregate
ceiling is approximately `parallel jobs * per-job CPU/RAM limit`; use a real parent
scheduler or cgroup budget before doing that. Explicit schema-2 collections use a weighted parent scheduler for two independent
trials; see [PARALLEL-AGENTS.md](PARALLEL-AGENTS.md). Serial remains default.

There is one lease per host user. It is not kept in a project's state directory:
every checkout and every Git worktree, of this or of any other project, that runs
as the same user with the same home directory shares the file above, so their
operations exclude each other. Another file is selected in only two ways: an
absolute `PI_LAB_LOCK_FILE` in the environment, or `--lock-file` on one command,
which wins over the variable. Separate lease files do not exclude each other and
must not be used to run two operations against one model server.

While an operation holds the lease it keeps one JSON line in the lease file: its
`pid`, `started_unix`, the command name as `op` and, for a run, its `run_id`. A
caller refused with `host-admission-busy` reads that line without the lease, at
most 4096 bytes and never through a symbolic link, and reports it as
`infrastructure.holder` in the sealed run result or in the `admission_failure`
line: `pid`, `op`, `started_unix`, `age_seconds`, `run_id` when recorded, and
`alive`, which only says whether a process with that pid exists. It also prints
`Held by pid N (op) for S seconds` as a further stderr line. An empty, malformed,
oversized or replaced record gives `"holder": null` with the same exit code and
reason. `doctor` reports the check `host-lock` as free or held with the same
holder, names the path of the lease in effect and says whether
`PI_LAB_LOCK_FILE`, `--lock-file` or the default selected it; it does not enter
or create the lease. The line stays in the file after release, and the registry
commands and `existing_admission_lock` hold the lease without writing it, so a
record whose pid no longer exists is stale. It is not a stuck lock: the kernel
releases the lease when the holding process dies. Never delete the file.

Known admission failures use a closed nonsecret diagnostic catalog:
`host-admission-busy`, `resource-policy-invalid`, `admission-lock-insecure` and
`admission-lock-unavailable`. Run/smoke retain sealed BLOCKED/2 outcomes with zero
dispatch when rejected before execution. Other admission CLI failures emit a
structured `admission_failure` on stderr with exit 2. Guidance is static and
bounded; raw exception details remain represented only by their SHA-256 digest.
Unknown errors are not classified by matching messages or digest values.

Registry failures additionally retain a closed `registry_diagnostic` identifying
the phase, condition, operation, OS-error category and possible partial effects.
Use [registry diagnostics and recovery](REGISTRY-RECOVERY.md) for the schema and
the separate `registry-inspect` and `registry-recover` commands. Inspection is
offline and read-only; recovery uses the existing lease and predicates without
dispatching a fresh probe or participant. Neither report grants admission.

Qualification preworker cleanup checks controller absence when its owner receipt
is written and again before release. Admission can replay the exact attached
receipt of an already released record without probing that historical numeric
PID, which may have been reused. Replay still validates the complete frozen
identity, lineage, terminal, CID and private/control cleanup evidence. It reads
the referenced evidence and is not a metadata-only observation. It does not prove
an unavailable individual process wait, a complete holder census or memory erasure.
Pending helpers remain quarantined until their owned cleanup is established.

The worker hints are set from the effective job count; their names are in
[IMAGE-CONTRACT.md](IMAGE-CONTRACT.md#environment-variables). These are **advisory**, not a second security
boundary. A tool can ignore them. The Docker quota still applies. Some test
runners need an explicit project-specific worker flag; inspect their installed
help rather than assume a universal `--workers` syntax. Do not use `make -j$(nproc)`
or unconstrained worker auto-detection in plans on shared machines.

## Image-build limits are separate

`docker run --cpus` does not constrain a later `docker build`. The runner therefore
creates an ephemeral Buildx builder with the `docker-container` driver and:

```text
cpu-period=100000
cpu-quota=<effective_build_cpus * 100000>
memory=<effective_build_memory>
memory-swap=<effective_build_memory>
restart-policy=no
```

Its BuildKit configuration sets `[worker.oci] max-parallelism`. The parent boots
this builder, inspects the underlying Docker container to verify quota and memory
settings, invokes `buildx build --builder NAME --load`, and removes the builder in
`finally`. The user's selected builder is not changed (`--use` is never used).
If Buildx is missing, limits do not appear in inspection, or the build times out,
there is no unrestricted fallback. The browser/extra-package build runs as trusted
parent infrastructure, not an untrusted Pi child.

Buildx's container driver convention `buildx_buildkit_<builder-name>0` is used for
limit verification. If a future driver changes that convention, this runner stops
instead of claiming a verified cap. The builder has a cold cache each time;
prefer reusing a suitable already-built image. Both the BuildKit image and the
base image of the bundled Dockerfile are pinned by digest in `docker/pins.json`,
which the runner reads; `--buildkit-image` and `--base-image` override them for one
build. The `ensure-image` receipt records the base (`base_image`, `base_source`,
`base_digest`), the BuildKit image (`buildkit`: reference, digest, `id`,
`repo_digests`) and a hash of the installed Debian package list
(`package_list_sha256`, over the `dpkg-query` list of installed packages). For a
project's own `--dockerfile` the base is not known: `base_image` is null,
`base_source` is `dockerfile` and `base_references` lists the image references of its
`FROM` lines as written. A `--base-image` given with such a file is still forwarded
as the `BASE_IMAGE` build argument; the receipt records it only as `base_argument`,
with `base_argument_in_from` telling whether a `FROM` line uses it. A fresh image
probe must report the installed TypeBox and pi-schema versions, and one that does not
is refused, as is a mismatch with the selected Pi release, as `image-incompatible`.
Saved receipts without that report are still read as before.

The wall-time limit covers the build invocation; builder bootstrap has its own
300-second bound. Docker daemon/buildx-client overhead and image transfer are not
fully contained in the build container quota. Ctrl+C triggers cleanup; after a
hard kill of the parent, inspect leftover named builders manually:

```bash
docker buildx ls
docker ps -a --filter name=buildx_buildkit_pi-agentic-build-
# Remove ONLY the specific confirmed abandoned builder, not all builders:
docker buildx rm --force EXACT_ABANDONED_BUILDER_NAME
```

## Runtime observation

Before final cleanup, `process.json` records a subset of container state and
HostConfig (`NanoCpus`, `CpuPeriod`, `CpuQuota`, `Memory`, `MemorySwap`, `PidsLimit`),
when inspection is available. OOM status is retained and cannot become exit 0.
A killed/timed-out container may have been removed before observation; the missing
observation is recorded rather than invented.

While a stage runs, use these on the parent host:

```bash
docker ps --filter label=org.pi-agentic-development.managed=1
docker ps --filter label=org.pi-agent-test-env.managed=1
docker stats --no-stream
docker inspect CONTAINER_ID --format \
  'CPU={{.HostConfig.NanoCpus}} memory={{.HostConfig.Memory}} swap={{.HostConfig.MemorySwap}} pids={{.HostConfig.PidsLimit}}'
```

For an *already running* container you own, a separate manual change is:

```bash
docker update --cpus 1.5 CONTAINER_ID
```

This changes only that container's CPU quota. It is not persistent policy for
future `docker run` commands. Do not lower a running process's memory limit below
its usage; recreate it with a reviewed memory setting instead. The packaged runner
sets limits on every new container and never edits unrelated running containers.

## Limits of these limits

The local LLM server is separate. A request can consume CPU, RAM, GPU memory, and
GPU compute there regardless of the Pi client's quota. Configure server-side
request concurrency, context limits, and CPU/GPU budgets independently. Default
sequential agents reduce overlapping requests but are not a server-wide limit.
For a local model server, keep the default one-stage-at-a-time
execution and do not add parallel agents until its parallel-request and loaded-context
settings have been checked; a 262144-token context multiplies memory use
per concurrent request.

Docker Desktop's Settings > Resources controls the whole VM's CPU/RAM allocation.
Leave capacity for the desktop and model server. Per-container headroom does not
guarantee responsiveness when other applications are already consuming it.
CPU throttling may cause legitimate tests to need longer wall-time budgets.

This package does not enforce disk quotas or network egress bandwidth. Snapshot
input size and captured logs are bounded, but generated workspace files and
package caches can grow. Use a quota-backed working volume/VM where disk exhaustion
is a concern. Do not describe these controls as limiting *all* host resources.

Primary references:
- https://docs.docker.com/engine/containers/resource_constraints/
- https://docs.docker.com/build/builders/drivers/docker-container/
- https://docs.docker.com/build/buildkit/configure/
- https://docs.docker.com/reference/cli/docker/container/update/
- https://docs.docker.com/desktop/settings-and-maintenance/settings/

Registry-aware admission also reports `host-registry-unsafe` with bounded guidance
when ownership, daemon identity, writer absence or sensitive/inference cleanup
cannot be reconciled. Do not delete the registry or bypass its host lease. For the
one case that needs a new lease, see "When an application helper keeps the lease
blocked" in [REGISTRY-RECOVERY.md](REGISTRY-RECOVERY.md).

Native host integrations that must preserve an already selected lease can use
`resources.existing_admission_lock(path, expected_identity, wait_seconds=0,
before_registry=None)`. The expected identity is an exact `device`/`inode` mapping
from independently approved native configuration. The lease and adjacent registry
must already exist. The primitive opens the lease read-only and never creates,
truncates, chmods or replaces it. It retains normal registry reconciliation,
current-registry context and terminal closure; unresolved ownership still blocks
entry. Named/held lease identity is rechecked around the preflight, reconciliation,
caller body and closure, and a close failure vetoes final success.

This primitive is separate from the ordinary CLI's lease metadata behavior. It
does not authorize historical maintenance, dispatch agents, select credentials or
implement a host-to-guest carrier. Guest inode numbers are not native lease
identities. Keep any dependent execution route disabled until its complete source,
placement, admission and effect contract has been separately qualified.

`host-registry-capacity` means the finite ownership inventory cannot admit another
intent or the planned collection's headroom. The registry retains at most 8192
committed records; observation separately bounds 32 secure atomic temporary files.
New container, network and builder intents reject before creation at capacity;
existing-record cleanup updates remain possible. Released records that no pending,
quarantined, application-helper or owner-proof record needs are archived to
`released-archive.jsonl` in the registry directory and then removed: a normal
close does this once more than half of the limit is in use, and
`registry-compact [--dry-run]` does it on demand. `doctor` and `registry-inspect`
warn with `registry-nearly-full` from 75% of the limit. Admission never reads the
archive. See [registry compaction](REGISTRY-RECOVERY.md#compact-released-records).
Never delete records by hand or select another lock to continue. This host
metadata bound does not increase Docker worker or inference concurrency.

## Indexed inference opt-in

Indexed execution reserves the inference helper even for a single worker. `assets/resources/indexed-workers.json` selects 1 CPU, 1536 MiB and 512 PIDs per worker; the helper requires another 0.25 CPU, 128 MiB and 64 PIDs. Selected route queue plus upstream deadlines must fit every effective Pi-stage budget; see [INFERENCE-ENVIRONMENTS.md](INFERENCE-ENVIRONMENTS.md).
