# Changelog

## 4.12.0

Stable release on Pi 1.12.0. It makes a first run short (`quickstart`, `delegate`, `init-plan`), lets you read and
apply the result of a run (`report`, `diff`, `apply`, `runs`), gives every blocked run a fixed reason code and closes
several ways in which a plan, an endpoint file, an agent or another host could reach what it should not. The qualified
Pi release changes from 1.5.2 to 1.12.0, so read [Upgrading from 4.11.0](#upgrading-from-4110) before you install it.

### Stability

- **Stable:** on native ARM64 with Pi 1.12.0, the scope of 4.11.0: serial, parallel and indexed runs, legacy saved and
  explicit endpoints, frozen experiments, the reviewed fixture lookup integration, scoped application credentials and
  sandboxed browser tasks.
- **Newly stable, only as far as the release campaign exercised it:**
  - one transient retry (`transient_retries: 1`) on a direct endpoint, tested with a scripted provider: a dropped
    stream is retried and the stage passes, two dropped streams end the stage as `endpoint_error`, and an indexed
    profile with the field is refused before anything starts;
  - `registry-inspect` on a healthy registry, `registry-recover` after a killed owner left a running container, and
    `registry-compact`, first with `--dry-run`, on released records and one unreleased one.
- **Experimental:** what was experimental in 4.11.0 stays so, apart from the cases above. That includes other values
  of `transient_retries` and other Pi releases with retries, the registry commands in any other state and automatic
  registry compaction. See [EXPERIMENTAL.md](references/EXPERIMENTAL.md).
- **Not part of the qualified scope:** the other new commands and options of this release, such as `quickstart`,
  `delegate`, `diff` and `apply`. The release campaign does not exercise them; offline tests cover them.
- **Not qualified:** Pi 1.5.2 was qualified with 4.11.0 and is not qualified with 4.12.0. Pi 1.11.0 is reviewed, not
  qualified. Pi 0.87.1 and 1.2.0 stay deferred. Native AMD64 is checked in CI with a scripted model only.
- **Known limitation:** the protection of `protected_paths` lists files and links only. So an agent can delete any
  empty folder under a protected path, and the run still counts the protected inputs as unchanged: an empty protected
  folder, one that holds only empty folders, and also an empty subfolder of a protected folder that does hold files.
  Nothing in such a folder is lost, because it holds nothing; a check that needs the folder fails. Put a file into every
  empty folder that has to stay. From reading its code, 4.11.0 behaves the same way. A fix is planned for a later
  release.
- **Known limitation:** `quickstart`, and `env save` without `--max-tokens`, save a reply cap of at most 4,096 tokens.
  A model that thinks before it answers can reach it. One cut reply makes its stage invalid, so a first run can end with
  `FAIL` although its check passed. Save a larger cap first, with `env save ... --max-tokens 10240`, then run
  `quickstart` without options. This needs a context window of at least 32,768 tokens, and a longer reply is still cut.
  See [A reply is cut](references/TROUBLESHOOTING.md#a-reply-is-cut-at-the-reply-cap). A fix is planned for the next
  release.
- **Known limitation:** `--help` marks `registry-inspect`, `registry-recover` and `registry-compact` `(experimental)`,
  also for the cases that are stable (see above), because the help text is part of the qualified program. A fix is
  planned for the next release.

### Qualification

- On 27 December 2026 a native ARM64 campaign on commit `32901fd` passed all 115 planned cell oracles for Pi 1.12.0:
  78 real-model and 37 scripted cells, in 150 Pi segments. All 18 coding pipelines were independently inspected, owned
  cleanup was confirmed and the evidence scans found no key.
- Two earlier campaigns for this release were run and failed, and neither was resumed. See
  [QUALIFICATION.md](QUALIFICATION.md) for what happened, the budgets, the limits and what the campaign does not cover.
- The campaign used another model than the 4.11.0 campaign, so numbers of the two releases do not compare.

### Upgrading from 4.11.0

#### Host, image and saved work

- **Docker Engine 25.0 or later** is required; an older engine is refused with `docker-too-old` (exit code 2). Check
  `docker version` under Server, and update Docker Engine or Docker Desktop first. An engine whose version cannot be
  read is admitted with a message. Podman is refused with `unsupported-engine`.
- **Python 3.12 or later** is required: `doctor` now fails on 3.10 and 3.11 (`python-version`). Install 3.12 or later.
- **Rebuild your images.** The bundled images now build from `node:24-trixie-slim`, pinned by digest. The
  qualification of earlier releases applies to their images only. Build with `ensure-image --pi-version 1.12.0`. The
  bundled Dockerfile has no default base any more: if you run `docker build` on it yourself, pass
  `--build-arg BASE_IMAGE=` with the pin in `docker/pins.json`. `ensure-image` passes it.
- **The built-in image name** is now `pi-agent-tests:core-1.12.0` (it was `pi-agent-tests:core`). If you have only an
  image of the old name, `run`, `smoke` and `preflight` with no image named end with `image-missing`. Either name the
  old image (with `--image`, with `PI_LAB_IMAGE`, or as `{"schema": 1, "image": "pi-agent-tests:core"}` in the
  `defaults.json` that `defaults show` names), or build the new one. `ensure-image --pi-version X` without `--image`
  names its image `pi-agent-tests:core-X`, and `ensure-image --reuse OLD` without `--image` uses the name of the release
  the image carries.
- **Pi 1.5.2 is no longer the qualified release.** An image with it still works when you name it, and `ensure-image`
  says that it is not qualified. An image with 1.5.2 under another name is not picked up by itself; `ensure-image`
  without options no longer tags an older release under the built-in name. To give such an image the name that says so,
  run `ensure-image --image pi-agent-tests:core-1.5.2 --reuse pi-agent-tests:core --pi-version 1.5.2`. What changes for
  a task on 1.12.0: a `find` pattern that contains `/` starts at the search directory, a path with a leading `@` is used
  as written and Pi's own system prompt names the model. Do not mix releases in one comparison.
- **Prepare experiments and compiled application plans again.** Those made with 4.11.0 cannot be run or resumed,
  because the runner changed. Finished experiments can still be reported and exported.
- If you run a project's own image, `ensure-image` and `doctor --probe-image` now check it against
  [IMAGE-CONTRACT.md](references/IMAGE-CONTRACT.md) and refuse it with `image-contract-violated`. Fix the path the
  message names, for example with `chmod -R a+rX` on a tool's folder and `chmod a+rx` on the tool.
- If a run stops with `Gateway readiness deadline exceeded`, the image's Python lacks members that the inference
  gateway needs. Read `docker logs` of the container whose name starts with `pi-lab-gateway-` for the line
  `gateway-python-unsupported:` before you retry, then rebuild the image from the bundled Dockerfile.

#### Run once after the upgrade

- Run `doctor` and read `docker-seccomp` and `docker-vsock`; update Docker when one warns. The warning can stay on a
  daemon with a profile of its own and on some AMD64 hosts; see [SECURITY.md](references/SECURITY.md). A seccomp profile
  that you gave the Docker daemon is no longer used by the containers of this runner: they use Docker's built-in one,
  and `chromium-userns` browser containers the runner's browser policy. BuildKit's containers are its own. A program
  that needs a system call which that profile blocks now fails where the daemon used no profile.
- If you use `--network endpoint-only`, run `doctor --egress-proof` once on each host. The mode now needs Docker's
  `macvlan` driver (on Linux the kernel modules `macvlan` and `dummy`) and blocks with `egress-not-contained` where
  Docker cannot make the network. A network left by a killed run cannot be removed by 4.11.0 on the same registry; start
  a run with 4.12.0, which removes it.
- With 4.11.0 or earlier, a `${NAME}` in an endpoint file or catalog entry could bring an application credential into
  files on disk in clear text. Look at `model`, `base_url` and `host_base_url` in: each experiment's
  `inputs/endpoints/*.json` and `inputs/inference-bindings/*.json`; in each run directory `summary.json`, `result.json`
  and `controls/*/endpoint.json`; each compiled application plan's `inference.json`; the model environment catalog
  (`catalog.json`, or `env inspect ID --private`); and the saved environment file (`env path`). If one is a credential,
  replace it where it was issued (it was also sent to the model server), register again with `env update` or
  `env save`, and delete the experiment, run and plan folders and every copy. Files with addresses and model ids only
  need nothing.

#### Plans, endpoint files, keys and secret stores

- A `prompt_file` must be a relative, regular UTF-8 file of at most 128 KiB inside the plan's directory. A scorer asset
  must lie inside the plan's directory or the project. Both are otherwise refused with `invalid-plan`. Copy the file
  next to the plan and name it relative to the plan (or put the prompt into `prompt`).
- `${NAME}` in an endpoint file is expanded only for names that start with `PI_` or end with `_BASE_URL`, `_HOST`,
  `_PORT` or `_MODEL`, never for a name that says it holds a credential, and never when the value is a key. Rename your
  variable, for example to `LLM_BASE_URL`. [SECURITY.md](references/SECURITY.md) lists the words.
- `api_key_env`, and a catalog credential name, must be `PI_API_KEY` or end with `_API_KEY` or `_TOKEN`. Store the key
  again with `secrets set MY_API_KEY`, then write the new name into the endpoint file, run `env save --api-key-env` and
  confirm, or run `env update` for a catalog entry. `secrets status` says in `refused` what to rename, and `env list`,
  `env inspect` and `env delete` still work on an old entry. A `${NAME}` whose value is a key is refused too.
- A redirect of a request that the runner itself makes, such as the model list, is refused (`endpoint-redirected`; a
  redirect of the optional `/props` request alone is ignored). Put the final address into `base_url` and
  `host_base_url`. Pi's own client still follows a redirect of its chat requests, without the key; see
  [SECURITY.md](references/SECURITY.md). `with-service.py` does not accept a `--ready-url` that redirects.
- `secrets set` and `env save` refuse a key of fewer than eight characters. Use a longer one or pass
  `--allow-short-key`; a short key stays readable in local evidence.
- A secret store that is open to group or others, or is a symbolic link, or holds a key file that is a link or has a
  second name, is refused. Run `chmod 700 <store>`, pass the real folder with `--secrets-dir`, or store the key again,
  as the message says. Stores that `secrets set` made are not affected. What a crashed parallel run of an earlier
  version left in its temporary folder is still recovered only from a shell with the `TMPDIR` of that run.
- `env save` refuses a loopback `--base-url` (`base-url-loopback`): use `http://host.docker.internal:PORT/v1` (on
  Linux with `--host-gateway`) and give the loopback address as `--host-base-url`. With
  `--network host --allow-host-network`, where a loopback address is right, put it into an endpoint file and pass that
  with `--endpoint`. `--reasoning-budget` is refused
  (`unsupported-pi-settings`), also 0; save without it. A `--base-url` on `host.docker.internal` without
  `--host-base-url` is now checked on 127.0.0.1 and saved so, which gives a new fingerprint: confirm it again, or pass
  the address you used before.
- An operation SDK policy that lists `secret_store` or `application_credentials` must also list `key_rules`; one with
  `pi_lab` also `input_rules`, `no_redirects` and `container_route`; one with `lab_env` also `container_route` and
  `pi_contract`.

#### If a script or program reads the runner

- **Exit codes and streams.** 70 is new, for unexpected internal errors (1 stays `FAIL`, `ASSISTED` and `RECOVERED`). A
  `run` or `smoke` without its key now exits 3, not 2 (the record stays `BLOCKED`, `exit_code` 2). `status` for a
  missing run directory exits 2 with `run-not-found` (it printed `UNKNOWN` and exited 0). A blocked `run`, `smoke`,
  `preflight`, `doctor` or `ensure-image` prints its JSON document on stdout. When `run` or `smoke` cannot make or seal
  its evidence directory, its report is on stdout, no longer on stderr. A run that is interrupted during a stage is
  sealed `INTERRUPTED` and exits 2, as before.
- **Key stores and saved environments that cannot be used.** `secrets clear` with a store folder that cannot be read or
  changed exits 2 with `secret-store-insecure` and removes nothing; 4.11.0 printed `"removed": false` and exited 0 for a
  folder at mode 0000, and `BLOCKED: [Errno 13] …` (exit 2) at 0500. `env clear` with a saved environment in a folder
  that cannot be read or changed exits 12 (`environment-corrupt`); 4.11.0 printed `"cleared": false` and exited 0 at
  0000, and `BLOCKED: [Errno 13] …` (exit 2) at 0500. `env status` changes only for a folder that cannot be read: exit
  12, where 4.11.0 on Python 3.14 said `no-environment` (exit 10). `run` exits 2 as before.
- **Plan files and errors.** `validate-plan` now refuses a symbolic link as the plan file, as `run` already did. Blocked
  runs print the phase and the message on stderr, with keys and endpoint URLs hidden; `PI_LAB_DEBUG=1` adds a traceback.
- **`run` checks its command line before it starts.** A command that this check refuses leaves no run directory,
  `result.json` or `latest` pointer: read the document on stdout or the failure object instead. That document has no
  `verdict`, so there is no attribution to read: decide on `infrastructure.reason`. 4.11.0 sealed a record with a
  `verdict` for many of these mistakes. A mistake is reported without waiting for the lease. What depends on Docker, the
  image or the key still stops a run after it started, with a `verdict`.
- **The reason of a blocked run is always a code** from [REASON-CODES.md](references/REASON-CODES.md), never a class
  name, in `infrastructure.reason` and `verdict.reason`. Records of earlier releases are read as before and every 4.11.0
  code keeps its spelling and attribution. Replace the class names `LabError`, `ControlError`, `ValueError`,
  `FileNotFoundError`, `PermissionError`, `IsADirectoryError`, `UnicodeDecodeError`, `JSONDecodeError`, `KeyError`,
  `ScorerError`, `ProfileError`, `PreparationError`, `BudgetError`, `ApplicationExecutionError` and
  `NativeExecutionError` in your scripts:
  - Now `configuration` (were `infrastructure`; where `run` now refuses before it starts, there is no `verdict` and the
    attribution is the one that REASON-CODES lists for the code): an endpoint file that cannot be read is
    `invalid-endpoint`; a prompt file, scorer asset or compiled plan that is missing, unreadable or changed is
    `invalid-plan`; wrong `--compiled-plan` combinations are `invalid-arguments`; with a compiled plan, another image is
    `image-missing`, a missing project `invalid-project` and a project with a symbolic link `application-credentials`;
    then `invalid-agent-profile`, `invalid-environment-file`, `browser-policy-invalid` and `project-unreadable`. An
    image that is simply missing was `configuration` before too.
  - Now `infrastructure` (were `configuration`): Docker with Windows containers is `docker-unavailable`; a Docker fault
    while the image is inspected is `docker-daemon-unavailable`, `docker-permission-denied` or `docker-error` (a daemon
    that is down at `docker info` was `infrastructure` already); a failing host command is `command-failed`; a changed
    helper is `runtime-modified`.
  - Same attribution, new code: the former `LabError` causes have their own codes, among them `invalid-plan`,
    `invalid-arguments`, `path-inside-project`, `path-unsupported`, `root-user-refused`, `image-platform-mismatch`,
    `image-unsafe`, `image-probe-failed`, `project-missing`, `project-too-large`, `network-not-allowed`,
    `isolation-probe-failed`, `browser-probe-failed` and `docker-resources-unusable`. Budget accounting is
    `accounting-unavailable`, a rejected stored key `invalid-secret`, a failed setup `setup-failed`, a wrong build
    request `invalid-build-input`, and experiments use `invalid-experiment`, `experiment-busy` and
    `experiment-state-unsafe`. Stage commands use `steering-refused`, `budget-update-refused` and `run-not-found`. A
    file that is not valid JSON is `invalid-endpoint`, `invalid-agent-profile` or `invalid-environment-file`.
  - What the runner does not map is `internal-error`, with `infrastructure.error_class`.
  - An image whose TypeBox or pi-schema package is not the reviewed one was accepted and now blocks with
    `image-incompatible`. `doctor` and `browser-check` name the real cause where they said `image-missing` or
    `browser-admission-failed`.
  - Stderr lines changed to `BLOCKED [code] phase=...: message` and a `Remedy:` line, also for a blocked `run`, and a
    record with a `verdict` carries `infrastructure.remedy`. For a command that is refused before the start, read the
    stderr lines (they have no `phase=`) or the failure object.
- **A failed endpoint preflight of `run` and `smoke` has another verdict.** 4.11.0 always said `verdict.outcome`
  `endpoint_error`, attribution `endpoint`, with `verdict.reason` `process_error` and `infrastructure.reason`
  `LabError`. Now both reason fields name the cause, and outcome and attribution follow it:

  | Cause and reason | `verdict.outcome` | Attribution | A program that retries should |
  |---|---|---|---|
  | Key rejected (401, 403), `endpoint-auth-failed` | `endpoint_auth_failed` | `endpoint` | stop; a person stores the key |
  | Server not reached, `endpoint-unreachable` | `endpoint_unreachable` | `endpoint` | retry later, a bounded number of times |
  | `model-not-found`, `context-too-small` | `blocked` | `configuration` | stop; correct the model or the context window |
  | Any other, such as `endpoint-error`, `preflight-failed` or `endpoint-redirected` | `endpoint_error` | `endpoint` | read the reason before it retries |

  If your program retried on `endpoint_error`, add `endpoint_unreachable`. If it retried on attribution `endpoint`, it
  now has to leave out `endpoint_auth_failed`. See [AUTOMATION.md](references/AUTOMATION.md) for the reasons that pass
  by themselves. `preflight` gives a reason and a remedy for every failure.
- **Retrying on attribution.** 4.11.0's `EVALUATION-CONTRACT.md` told a caller to try `endpoint` and `infrastructure`
  outcomes again later. For `infrastructure`, only the reasons that
  [AUTOMATION.md](references/AUTOMATION.md#infrastructure-reasons) lists as passing by themselves are worth a retry; for
  `endpoint`, see the table above.
- **A run stopped by `steer --interrupt`** without a continuation is `cancelled` with attribution `operator` (it was
  `agent_incomplete` with `model`, or `infrastructure_fault`); `status` stays `FAIL` and the exit code 1. An earlier row
  of the verdict precedence, such as changed protected inputs, still applies. An agent that had failed before the
  interrupt reached it keeps its outcome, with `verdict.reason` `process_error`.
- **Other changes.** On a daemon that is not native ARM64, native tool budgets, compiled application plans, indexed runs
  with them and `chromium-userns` are refused with `feature-requires-arm64` before any stage. `ensure-image` reports
  Docker's own failure instead of starting a build. `doctor` fails on Podman with `unsupported-engine`. `validate-plan`
  warns on stderr about a plan that needs ARM64. `--network` with the identifier of Docker's `host` network is refused.
  A plan with native tool budgets on AMD64 ended in 4.11.0 with exit 1, `infrastructure_fault` and
  `NativeExecutionError`; it now ends with exit 2, `blocked`, `configuration` and `feature-requires-arm64`.
- **Experiments.** The primary result of a trial is the first attempt that was not blocked before its agent started
  (`blocked_attempts_replaced` counts them), so a report on an older experiment can show other numbers. A serial
  experiment now pauses (`paused_by`, exit 2) on `endpoint-unreachable`, `endpoint-error` or `host-admission-busy`, also
  with `on_failure: continue`; go on with `experiment-resume`, and use `--retry-trial` (which needs `max_attempts`
  above 1) for the blocked trial.
- **`quickstart --base-url` confirm command** starts with `PI_LAB_SESSION=ID`: a program that splits it must set the
  variable instead. Code that calls the example `configure.py` functions passes the Pi release as a second argument.

#### Behaviour that changes without an option

- **Settings can now come from places that 4.11.0 did not read**, and they take effect after the upgrade if they are
  already there: the variables `PI_LAB_IMAGE`, `PI_LAB_PLATFORM`, `PI_LAB_PROFILE`, `PI_LAB_RESOURCES`,
  `PI_LAB_HOST_GATEWAY`, `PI_LAB_RESULTS_DIR`, `PI_LAB_NETWORK` and `PI_LAB_CONFIG` (which names a further file); a
  `defaults.json` in the folder of the saved environment (the one `env path` shows); and a `pi-lab.json` in the current
  folder, which may come with somebody else's project and may set only `profile`, `resources` and `exclude`. What you
  type still wins. `env` and `experiment-*` commands keep their own handling, a compiled plan keeps what it fixes, and
  `pi-lab.json` is not read when `--project` names another folder, or in your home folder or `/`. `defaults show` lists
  every value and where it comes from. `PI_LAB_NO_DEFAULTS=1` reads none of these files and variables. It does not
  switch off `PI_LAB_SESSION`, which 4.11.0 read too.
- Scoring copies of the project (`score-subject-N`, `score-workspace`) are removed after use. Pass
  `--keep-score-copies` to keep them.
- A relative link inside the project that resolves to a file of the copy is now copied as a link (credential-bearing and
  indexed runs still copy no links). A run with a native tool budget must leave such links out with `--exclude`: with a
  link in its copy of the project it ends as `FAIL` with `host-registry-unsafe` and blocks the lease
  ([why](references/REGISTRY-RECOVERY.md#when-an-application-helper-keeps-the-lease-blocked)). Built-in exclusions and
  secret patterns ignore case, `id_ecdsa*` and `id_dsa*` are secret patterns too, and one line on stderr counts what was
  skipped. The copy no longer keeps macOS file flags and extended attributes, needs one open folder per level (raise
  `ulimit -n` for very deep trees) and is refused with `too-many-links` when protected link targets would not fit in the
  run's records; protect fewer paths.
- List every test that an agent must not change in `protected_paths`: the built-in prompt now lets an agent with write
  access update other tests when the task changes the behaviour they describe, unless the list of paths is too long to
  name in full.
- Host registry records are archived automatically once more than half of the 8,192-record limit is in use. Clients
  released before 4.12.0 refuse a registry folder with the archive; keep them off a shared lease.
- Four abbreviations became ambiguous because of the new option `--config`: `ensure-image --c`, `browser-check --c`,
  `run --co` and `apply --c`. Use more letters or the full name.

### Added

- **First run.** `quickstart` goes from a clone to a first passing run: host check, saved and confirmed server, key,
  image, preflight, smoke and a demo (or your project and plan), stopping at the first failure with its remedy.
  Confirming the server stays your decision (exit 11 without a terminal and without `--yes`). `delegate` hands one
  bounded task to the model and returns a checked change, with `report.md` and `changes.patch`; `--apply` applies it
  only if the run passed. `init-plan` writes a validated plan for a Python, Node.js, Go, Rust or generic project.
- **Read and apply results.** `diff` shows the change of a sealed run as a diff that `git apply` accepts; `apply` brings
  it into the project after checking everything, and refuses without writing when something is wrong (not passed,
  project changed, protected or unsafe paths, among others). A write that fails or is interrupted half way leaves part
  of the change applied; `apply.json` records it. `report` prints a Markdown account, without the agents' text unless
  `--agent-text`. `runs list`, `runs show` and `runs prune` manage run directories; `prune` only lists without `--yes`
  and never removes a run that is unsealed, `latest`, or still needed.
- **Defaults.** The image, platform, profile, resources, host gateway, results directory, network, exclusions and
  session can come from the built-in value, the user `defaults.json`, a project `pi-lab.json`, a file named by
  `--config` or `PI_LAB_CONFIG`, `PI_LAB_*` variables and what you type, which wins. `defaults show` says where each
  value comes from. A file must be your own, writable by nobody else and 64 KiB at most, is opened without following a
  link, and an unknown key is refused (`invalid-defaults`). A project `pi-lab.json` may set only `profile`, `resources`
  and `exclude`, within the built-in limits, and counts only in the current folder. A run records under `cli_defaults`
  the SHA-256 of every file read and, for a resource policy that a layer named, of the bytes used.
  `PI_LAB_NO_DEFAULTS=1` turns files and variables off, apart from `PI_LAB_SESSION`. See
  [SECURITY.md](references/SECURITY.md).
- **Saving a server.** `env save` needs fewer values: context window and reply cap come from the server, the host route
  for `host.docker.internal` is filled in, `--host-gateway` is saved for later commands, and
  `--transient-retries N` (0 to 3) writes the retry setting.
- **Running.** `run --dry-run` shows the plan, limits and `docker run` arguments without starting anything.
  `run --include PATTERN` restores a file that a secret pattern skipped (never `*.pem`, `*.key` or `id_*`).
  `status --format json` and `status --watch`. `--format json` on `run`, `smoke`, `preflight`, `doctor`, `ensure-image`
  and `env`. `ensure-image --from-image ADMITTED --dockerfile FILE` builds a project layer on an admitted image (Docker
  Engine 25.0.3 or later).
- **Host and registry.** `doctor` gains `package-integrity`, `state-directory`, `docker-version`,
  `platform-capabilities`, `docker-seccomp`, `docker-vsock` and a registry warning from 75% of the record limit.
  `registry-compact [--dry-run]` archives released records, so that they no longer fill the registry; pending,
  quarantined and owner-proof records still count. `export_skill.py --install HARNESS --install-only` links the skill
  without touching the checkout.
- **Experiments.** Serial experiments with direct endpoints accept `"network": "endpoint-only"`; `experiment-run` and
  `experiment-resume` accept `--lock-wait-seconds` and count `passed_this_call`, `blocked_this_call` and
  `agent_not_started_this_call`.
- **Documentation.** New pages: [AUTOMATION](references/AUTOMATION.md), [MODEL-SERVERS](references/MODEL-SERVERS.md),
  [IMAGE-CONTRACT](references/IMAGE-CONTRACT.md), [TROUBLESHOOTING](references/TROUBLESHOOTING.md),
  [GLOSSARY](references/GLOSSARY.md), [CLEANUP](references/CLEANUP.md), [EXPERIMENTAL](references/EXPERIMENTAL.md) and
  [SUPPORT](references/SUPPORT.md).
- **Pi releases.** Pi 1.11.0 and 1.12.0 are reviewed releases, each with a fixture profile. The built-in image name and
  `quickstart` follow the newest reviewed release, now 1.12.0. See [PI-1.11.0](references/PI-1.11.0.md) and
  [PI-1.12.0](references/PI-1.12.0.md).
- **Project and maintainers.** Security reporting guidance, issue and pull request forms and a code of conduct. A
  release workflow that builds, verifies and attests archives and stages a draft. CI, a weekly matrix, a daily watch for
  new Pi releases and a scripted AMD64 smoke of the core image. Subcommand modules, `pi_lab.py --version`,
  `tools/run_tests.py` (with `--processes` and `--tier fast`), changelog, version and manifest tools,
  `tools/qualification/usage.py`, and contract checks for new helper modules. The indexed campaign also runs loop-guard,
  transient-retry and, on a dedicated lease, registry cells; one release is now 115 cells.

### Changed

- A host or plan that cannot work is refused right after the host check, before a container or build starts. On native
  Windows every command prints one line that points to WSL 2 and exits 2.
- Every blocked run records a reason code; see [REASON-CODES.md](references/REASON-CODES.md).
- `--format json` is settled on every command that has it, also for usage errors and interrupts: a JSON document on
  stdout, a failure object on stderr, or both, as [REASON-CODES.md](references/REASON-CODES.md) lists. A command that is
  stopped before a run has its run directory exits 130 with reason `interrupted`. A usage error never prints the value
  of an unknown argument. A command no longer asks a question when standard input is not a terminal
  (`secrets set --stdin` still reads it).
- `summary.json` and `result.json` record `changes` (counts and paths that are left out) and `cli_defaults`;
  `result.json` records `disk_bytes`.
- `ensure-image --pi-version X` without `--image` does not build under the `core-` or `browser-` name of another release
  that a default sets, and says when it moves a name away from another release (`name_note`). Its receipt names the base
  image, BuildKit image and package list that were used.
- `cleanup`, `steer`, `extend-budget` and `patch-session` add nothing to a finished run directory that an owner proof
  covers (a run with an application helper, such as native tool budgets): `cleanup` writes its receipt beside the
  directory, and the other three refuse the run with `invalid-stage-control`.
- A state, configuration or key folder that cannot be read is no longer passed over for the folder with the earlier
  name.
- The stand-alone `preflight` no longer sends an empty `tools` list, which strict servers answered with HTTP 400.
- A check whose working folder was removed fails with `check-target-missing` and the other checks still run. A record
  keeps at most 200 trace errors and one observation for each command and status, so `steer`, `extend-budget` and a
  cancel work however often an agent answers. `status` shows a heartbeat it cannot read as `unreadable`.
- `status` of a run whose supervisor is gone says so and prints the `cleanup` command; `leftovers` prints it only when
  it can tell that the run is over.
- `--help` describes every command and option, lists commands in workflow order and labels experimental ones.
- The demo reviewer may take 40 turns instead of 16, so that a passing change is less likely to end as `FAIL` for lack
  of turns.
- `SKILL.md` is rewritten for a parent agent; the README starts with the first run.
- The PR review gate no longer requires Copilot by default (`--expect-reviewer`, `--require-check`,
  `--independent-review`), and refuses blank or padded values.
- Release archives hold tracked files only, and a release build (not a `--candidate` one) rejects a dirty checkout,
  stray files and a stale manifest. `latest` moves only after a run gets the host lease.
- Contribution rules: one task per branch and pull request (related tasks may share one), an independent review, green
  checks, and a changelog fragment per change. The campaign tools qualify the newest reviewed Pi unless `--release`
  says otherwise (`--release all` is refused when it exceeds the launch ceiling). Pi releases are adopted with
  `tools/pi_release_adopt.py`. CI also runs the `endpoint-only` proof on ARM64 and AMD64 Linux (AMD64 does not block).

### Fixed

- A project copy can no longer be led out of the project by a directory that is swapped for a link while it is copied,
  and a file that vanishes or changes kind during the copy no longer stops the run.
- A run with a native tool budget or compiled application no longer blocks the runs after it, provided that its owner
  proof can be published. None is published when the copy of the project in the run directory ends up with a symbolic or
  hard link, a file that the group or others can write, a file over 16 MiB, more than 4,096 entries or more than 256
  MiB: such a run ends as `FAIL` with `host-registry-unsafe`, or stays `INTERRUPTED`, and blocks the lease. So do a
  killed supervisor, a cleanup that is not confirmed and a proof that cannot be written. See
  [REGISTRY-RECOVERY.md](references/REGISTRY-RECOVERY.md#when-an-application-helper-keeps-the-lease-blocked). A run
  counts as passed only after its proof is published; until then `status` shows `RUNNING` (`experiment-report` still
  counts a trial by its `result.json`). A lease that an earlier version blocked stays blocked.
- A container is taken as gone only when Docker's inspect fails and a query by label lists nothing, not by the wording
  of an error; the BuildKit builder, which has no label, is still judged by the message. An interrupted run waits up to
  60 seconds for a container that `docker run` is still creating; after that the record stays for the next run.
- Closing the terminal or an SSH drop now cleans up, and a second Ctrl-C no longer skips removal. A run that is
  interrupted during a stage exits 2 as before; a command that is stopped before a run has its run directory exits 130.
  A held control lock no longer freezes the supervisor. A check is also stopped inside its container at its time limit,
  with exit status 124, also when the host cannot remove the container in time.
- A registry record that is replaced while it is read is read again. A `docker info` error with broken text no longer
  ends the run with an encoding error.
- A protected path or folder that an agent makes unreadable counts as changed and the checks still run. A path that
  agents or checks leave unreadable in the workspace no longer blocks scoring or hashing; an unreadable path of the
  project before the first agent stops the run with `project-unreadable`.
- `ensure-image`, `preflight` and `run` no longer end with `Permission denied` when the folder of the image check cannot
  be removed for a moment. A `probe-*` folder can stay in `~/.cache/pi-agent-test-env` or in a parallel run directory,
  usually with empty folders only; it can also hold the probe's `environment.json` (declared probes and command names,
  no key) or, on Linux with a check under another user ID, files the image made. You can delete it.
- For `run` and `doctor`, `--endpoint /dev/stdin` and `--endpoint <(...)` work on Linux as on macOS.
- In text output, what comes from a container or model server is shown as plain text: control and text-direction
  characters are written out, JSON is always valid, a printed command can be pasted safely, and a malformed HTTP
  response of the model server is reported in the runner's own words. A `diff --patch` file holds the bytes as they are.
- The built-in prompt names the protected paths (up to 50 names or 4,000 characters). An agent without `bash`, such as a
  reviewer, is told that it cannot run tests; before, it could use up its turns looking for a way.
- The guard in the agent container no longer blocks commands that only read or mention `/opt` (one that it cannot parse
  and that mentions `/opt` is still refused), and lets write and edit use `$TMPDIR`. The shell check is now a lexer and
  stricter about real writes under `/opt`. It is a lexical check, not confinement.
- `doctor --lock-file` works on a host without a resolvable home folder, and a provider-fatal verdict keeps the last
  provider stop reason. Under `endpoint-only`, a preflight that fails after the relay lost a connection to the model
  server gives `endpoint-unreachable` and names the relay.
- Failures of files, key stores, compiled plans, experiment files, the results folder, or a Docker daemon lost during
  `doctor` name their own cause and remedy.
- `--help` states the default each option uses.
- `export_skill.py --install` refuses a target inside the skill.

### Security

- Containers are started with Docker's built-in seccomp profile by name. Earlier versions used the daemon's default,
  which is no filter on some installations, among them several Docker Desktop versions before 4.42.0.
  `--network endpoint-only` is refused when the daemon reports no seccomp support. On AMD64 the built-in profile does
  not stop a 32-bit program from opening AF_VSOCK sockets, which no network mode controls; use Docker Engine 29.8.0 or
  later with AppArmor or SELinux, or Docker Desktop 4.98.0 with WSL 3.0.3 or later
  ([CVE-2026-112917](https://www.cve.org/CVERecord?id=CVE-2026-112917)). This holds for this version and all earlier
  ones; `doctor` warns (`docker-vsock`) but sees neither the WSL version nor an old SELinux policy.
- `--network endpoint-only` now separates a stage from the engine host itself. In 4.11.0 the engine host was on the
  internal network; do not rely on the mode there. The network is now an internal `macvlan` network without a parent,
  the proof requires that no member owns a gateway or canary address, fails when Docker reports other driver options
  and repeats one silent TCP probe once. It takes about three seconds longer.
- The write and edit guard judges every file that Pi may open for a path, and links by where they lead. Before, such a
  call could write outside the workspace and `$TMPDIR` to the other writable places of the container (the outbox, the
  agent's home and `/tmp`); releases up to 4.11.0 have this gap. It is not confinement: a program that the agent runs
  can write to those places. The guard now refuses a path that starts with `~` or `file://`, a path over 4,095 bytes and
  a link whose end cannot be told, and the shell check blocks a command that writes through such a link under `/opt`.
- A protected path that is a link also protects the file it names, and the folders on the way; 4.11.0 does not protect
  link targets. `apply` refuses changes to them.
- A plan or endpoint file from somebody else can no longer read other files of your host, send other secrets or damage
  evidence in these ways: `prompt_file` and scorer assets stay in the plan's folder, `${NAME}` and `api_key_env` are
  restricted, requests follow no redirect (the key used to go to the target; Pi's own client still follows one without
  the key), `experiment-prepare` and `compile-application-plan` refuse an endpoint that holds a plan's application
  credential, and a short key is neither replaced in output nor fingerprinted. An endpoint file still decides which of
  your variables that end with `_API_KEY` or `_TOKEN` is sent to which server, and a plan runs commands: read both
  before you use them.
- A key of the key store is read only when the store and the file belong to you alone, without following links, and a
  crashed parallel run no longer leaves a key in the system temporary directory: the gateway keeps it in the state
  directory (`gateway-state-unusable` if that folder cannot be made yours). Mode bits are checked, access control lists
  and parent folders are not.
- The `env` commands and failing or warning `doctor` rows hide keys and endpoint URLs in errors. Only keys the command
  has resolved are known; passing `doctor` rows list the endpoint host on purpose, short excerpts of the egress proof's
  own Docker output are cut before redaction (no key is passed to those containers), and a key with control or non-ASCII
  characters is not matched in the escaped form of some HTTP errors.
- A compiled plan refuses the options it fixes also when abbreviated, and a host with unusual characters no longer
  counts as loopback.

### Removed

- The finished application qualification campaign tools and their tests. They remain in tag `v4.10.0`.

## 4.11.0

Stable release for programs that drive the runner unattended. Every child
container gets a writable, non-executable `/tmp`; an `endpoint-only` network
mode, a `verdict` with an attribution, per-stage usage, run budget options, the
lock holder in busy answers and per-run cleanup are added as experimental
features. The stable scope and the qualified Pi release (1.5.2) are unchanged.

### Stability

- **Stable:** unchanged from 4.10.0 in scope, on native ARM64 with Pi 1.5.2:
  serial, parallel and indexed runs, legacy saved and explicit endpoints, frozen
  experiments, the reviewed fixture lookup integration, scoped application
  credentials and sandboxed browser tasks. The writable `/tmp` is part of it.
- **Experimental:** `--network endpoint-only`, `verdict` and `usage_summary`,
  `--max-turns`, `--max-total-tokens` and `--agent-timeout-seconds`, the lock
  holder report, run labels, `leftovers` and `cleanup --run`. The release
  campaign does not exercise them, apart from recording `verdict` and
  `usage_summary` for every run; `endpoint-only` is verified on Docker Desktop
  for macOS only. The features that were experimental in 4.10.0 stay so.
- **Deferred:** Pi 0.87.1 and 1.2.0, as in 4.10.0. Native AMD64 remains
  unqualified.
- **Host Python:** the supported floor moves to 3.12. Python 3.10 and 3.11 are
  deferred: the release checks no longer run on them. `doctor`'s `python`
  check still accepts 3.10 until 4.12.0, which raises it in code.
- **Known limitation:** with an explicit `--lock-file`, `doctor`'s `host-lock`
  check still resolves the default lease path, so `doctor` fails where no home
  directory can be determined (no `HOME` and no passwd entry).

### Qualification

- On 15 November 2026 a fresh native ARM64 campaign on the release code
  (`a241a0a`) passed all 110 planned cell oracles for Pi 1.5.2: 78 real-model
  positive cells and 32 scripted fault oracles, in 146 actual Pi segments. All
  18 coding pipelines were independently inspected, owned cleanup was confirmed
  and evidence scans found no inference keys.
- It was the third frozen campaign for this release. The first, before the
  `/tmp` change, was blocked when an implementer stage exceeded its token limit
  and was not resumed; the second was never run. See
  [QUALIFICATION.md](QUALIFICATION.md) for budgets, limits and what the
  campaign does not cover.

### Upgrading from 4.10.0

- Run the host runner with Python 3.12 or later. It still starts on 3.10 and
  3.11, but those versions are no longer checked.
- Files an image places in `/tmp` are hidden by the new mount. Images built from
  the supplied recipe put nothing there and need no rebuild; the recipe is
  unchanged since 4.9.1.
- `--network host` and `container:<id>` need the new `--allow-host-network`,
  and a named network must exist.
- A caller that parses the stderr of a busy host lock as one JSON document must
  read only its first line.
- Experiments prepared with 4.10.0 cannot be run or resumed by this version,
  because the runner content changed. Prepare new experiments; existing results
  still report.
- If you are upgrading from 4.9.1, also follow the
  [4.10.0 upgrade notes](#upgrading-from-491).

### Changes since 4.10.0

- The documented host Python floor is 3.12, and `tools/docker_ci.py` refuses
  images with an older Python. The 4.11.0 release checks ran on Python 3.12
  only.
- Two maintainer tests failed on Linux and now pass: the relay tests left
  threads blocked in `accept()`, and a doctor test cleared `HOME`. Tests only.
- Every child container now gets a writable `/tmp`: a 256 MiB tmpfs mounted
  `nosuid,nodev,noexec` with mode 1777, inside the container's memory limit. The
  root file system stays read-only. Tools that ignore `TMPDIR`, such as Xvfb,
  which needs `/tmp/.X11-unix`, now work in agent and check stages. The boundary
  stage requires `/tmp` to be writable and `noexec`, the image probe records
  `tmp` (writable, noexec, filesystem), and `doctor --probe-image` reports the
  check `tmp-writable` for the caller's uid and for uid 65534. Upgrade note: files
  an image places in `/tmp` are hidden by the mount.

- New network mode `--network endpoint-only` for `run`, `smoke` and
  `preflight`. Agent and preflight containers are attached to an internal Docker
  network; a relay container forwards TCP only to the host and port of the
  endpoint's container route, so TLS stays end to end and nothing of the stream
  is logged. Before any key enters a container, a proof must show that a probe
  on that network cannot reach a canary on the default bridge, the bridge
  gateway or a public name, and can reach the relay; any other result blocks
  the run with `egress-not-contained`. The record gains `network` (mode, stage
  networks, allowed host and port, proof, cleanup) and each stage's process
  record gains `network_mode`. `doctor --egress-proof` runs the proof alone.
  An `http` route with an IP literal is rewritten to the relay address and
  recorded; an `https` route with an IP literal is refused with
  `egress-route-unsupported`. The mode is refused with `feature-conflict`
  together with experiment commands, indexed or parallel execution, compiled
  application plans and native tool budgets. Verified on Docker Desktop for
  macOS only; see `references/SECURITY.md`.
- `--network host` and `container:<id>` are now refused with
  `network-mode-refused` unless `--allow-host-network` is given, and a named
  network must exist. Experiment definitions refuse `host`. Upgrade note: a
  caller that passed `--network host` must add the new option.
- `result.json` and `summary.json` gain `verdict`: one object with a closed
  list of outcomes and an attribution of `none`, `model`, `endpoint`,
  `configuration`, `infrastructure` or `operator`, plus the phase, stage,
  reason and exit code. A caller can tell a failed check or an exhausted budget
  from a model-server fault, a host fault or a cancelled run without mapping
  the layered fields by hand. No existing field, status or exit code changes.
  `status` prints the verdict. The lists, the precedence and the reason mapping
  are in `references/EVALUATION-CONTRACT.md`.
- `result.json` gains `usage_summary`, one row per stage with its kind and
  wall time and, for agent stages, turns, tokens and the plan's and effective
  limits; a value the model server did not report is null. `run` accepts
  `--max-turns`, `--max-total-tokens` and `--agent-timeout-seconds`, which
  replace the plan's values for every agent stage within the plan's bounds and
  are recorded as `budget_overrides`.
- When the host lock is busy, the failure names its holder under
  `infrastructure.holder` (pid, command, start time, age, run id when known,
  and whether the process exists), and one text line `Held by pid N (op) for S
  seconds` follows the JSON line on stderr. Upgrade note: a caller that parsed
  the whole of stderr as one JSON document must read its first line. `doctor`
  gains the check `host-lock`. `references/RESOURCES.md` states that the
  default lock is shared by every checkout and worktree of one host user.
- Every container and network the runner creates carries the label
  `org.pi-agent-test-env.run=<run id>`, or `none` outside a run. The new
  command `leftovers [--run RUN]` lists what finished or abandoned runs left in
  Docker, and `cleanup --run RUN [--yes]` removes, under the host lock, exactly
  the resources that carry both the managed label and that run id, lets the
  registry reconcile, and seals a run whose supervisor is gone so that it never
  ends as a pass. Without `--yes` it changes nothing. `status` prints how many
  labelled resources of the run still exist. See
  `references/REGISTRY-RECOVERY.md`.

## 4.10.0

Stable release on Pi 1.5.2. It qualifies the stable scope on upstream Pi 1.5.2
and defers Pi 0.87.1 and 1.2.0 from qualification. It also makes each reviewed
Pi release one registry entry, publishes canonical file modes in release
archives and fixes a Linux crash in the parallel engine.

### Stability

- **Stable:** unchanged from 4.9.1 in scope, now on native ARM64 with Pi 1.5.2:
  serial, parallel and indexed runs, legacy saved and explicit endpoints, frozen
  experiments, the reviewed fixture lookup integration, scoped application
  credentials and sandboxed browser tasks.
- **Deferred:** Pi 0.87.1 and 1.2.0 keep their reviewed contracts unchanged but
  were not qualified for this release. Qualified support covers Pi 1.5.2 only.
- **Experimental:** the features that were experimental in 4.9.1. Endpoint
  `transient_retries` is reviewed for Pi 1.2.0 and 1.5.2; the release campaign
  did not opt into retries.
- The repeated-tool-call guard stopped no stage in the release campaign. Native
  AMD64, including the AMD64 `fd` build, remains unqualified.

### Qualification

- On 11 November 2026 a fresh native ARM64 campaign on the release code
  (`626459c`) passed all 110 planned cell oracles for Pi 1.5.2: 78 real-model
  positive cells and 32 scripted fault oracles, in 146 actual Pi segments. All
  18 coding pipelines were independently inspected, owned cleanup was confirmed
  and evidence scans found no inference keys.
- The campaign selected only Pi 1.5.2 and was the release's only attempt. Its
  images were built with Pi 1.5.2 from the image recipe, unchanged since 4.9.1,
  and all 16 of its offline `find` calls succeeded. See
  [QUALIFICATION.md](QUALIFICATION.md) for budgets and limits.

### Upgrading from 4.9.1

- Build images for Pi 1.5.2 with an explicit `--pi-version 1.5.2`, and select
  `profile.pi-1.5.2.json` for the fixture integration. Images and profiles for
  0.87.1 and 1.2.0 keep working with their reviewed contracts, outside this
  release's qualification. The image recipe is unchanged since 4.9.1, so images
  built from it need no rebuild.
- Experiments prepared with 4.9.1 cannot be run or resumed by this version,
  because the runner content changed. Prepare new experiments; existing results
  still report.
- If you are upgrading from 4.9.0, also follow the
  [4.9.1 upgrade notes](#upgrading-from-490); from 4.5.0, follow the
  [4.9.0 upgrade notes](#upgrading-from-450) as well.

### Changes since 4.9.1

- Pi 1.5.2 has a reviewed contract alongside 0.87.1 and 1.2.0 and is the
  release qualified for 4.10.0. [PI-1.5.2.md](references/PI-1.5.2.md) records
  what changed for this runner, including upstream fixes such as bounded memory
  in `read` and `grep` and the rejection of malformed tool-call arguments. Its
  registry entry keeps the TypeBox 1.3.27 schema builder and pins the pi-schema
  1.5.2 validator in a new `pi_schema` field, which is None for the earlier
  releases; their contract identities are unchanged. Native tool declarations
  are now frozen per release, and 1.5.2 differs from 1.2.0 only in `grep`'s
  `glob` description. With three reviewed releases an indexed campaign must
  select releases with `--release`.
- Each reviewed Pi release is one complete entry in the registry in
  `runtime/release_contracts.py`: upstream commit, settlement shape, extra CLI
  flags, reasoning and sampling support, transient-retry review, early session
  file, fixture profile, TypeBox pin and the pinned upstream sources. The native
  tool, application runtime and endpoint contracts, every release list and the
  fixture profile choice derive from it, and an incomplete or out-of-order entry
  is refused when the module loads. A new release no longer inherits 0.87.1
  behavior by omission. Contract identities for 0.87.1 and 1.2.0 are unchanged.
- Release and export archives record a canonical mode for every packaged file:
  0755 when its owner may execute it, otherwise 0644, the rule git uses. Local
  permission drift, such as a file left at 0600 in one checkout, no longer
  changes the published bytes, and `tools/verify_release.py` expects the same
  modes. The Claude Code command entry keeps its 0600 mode. Earlier source
  archives could carry a checkout's private mode for a file.
- The new maintainer tool `tools/pi_release_intake.py` prepares the review of
  an upstream Pi release. It checks the npm tarball and provenance commit,
  hashes every upstream file that the reviewed contracts pin, checks the
  TypeBox schema-builder and pi-schema validator pins, and writes a review
  packet, a JSON receipt and a draft registry entry, with a check of whether
  that entry loads as written. It is read-only and ships only in the
  source archive; it neither admits nor qualifies a release.
- On Linux, a parallel trial worker that exited before reading the controller's
  last message, such as a cancellation after a sibling trial failed, could stop
  the whole collection with `ConnectionResetError`. Linux reports such a close as
  a connection reset instead of end of file. The private trial channel now treats
  a reset like a clean close: the controller finalizes the worker from its sealed
  result, and a worker whose controller is gone records controller loss.
- A maintainer test of queued admission failed whenever the test run started
  with SIGINT ignored, as a shell background job does. It now installs its own
  SIGINT handler for its duration and interrupts the waiter only once it is
  queued for the lock.
- Documentation corrections: the 4.9.1 campaign made 62 offline `find` calls,
  all successful and all in coding reviewer stages, and the 4.9.0 campaign 41,
  all failed. The figures given earlier, 88 and 56, counted calls reached a
  second time through retained `latest` run links. The `transient_retries`
  reference now names Pi 1.5.2 alongside 1.2.0.

## 4.9.1

Stable patch release on 4.9.0. It fixes an indexed inference gateway race that
its own release campaign found, stops stages that keep repeating one tool call,
adds opt-in transient provider retries for direct endpoints and ships `fd` in the
stock image.

### Stability

- **Stable:** unchanged from 4.9.0, on native ARM64 with Pi 1.2.0: serial,
  parallel and indexed runs, legacy saved and explicit endpoints, frozen
  experiments, the reviewed fixture lookup integration, scoped application
  credentials and sandboxed browser tasks.
- **Experimental:** the features that were experimental in 4.9.0, plus the new
  endpoint field `transient_retries`. The release campaign did not opt into
  retries.
- The repeated-tool-call guard is always on. It stopped no stage in the release
  campaign; its stop path is covered by offline tests.
- Pi 0.87.1 keeps its reviewed contract but was not requalified. Native AMD64,
  including the AMD64 `fd` build, remains unqualified.

### Qualification

- On 9 November 2026 a fresh native ARM64 campaign on the release code
  (`51f1134`) passed all 110 planned cell oracles for Pi 1.2.0: 78 real-model
  positive cells and 32 scripted fault oracles, in 146 actual Pi segments. All
  18 coding pipelines were independently inspected, owned cleanup was confirmed
  and evidence scans found no inference keys.
- The campaign images were built from the 4.9.1 recipe, and all 62 of its
  offline `find` calls succeeded (corrected in 4.10.0 from 88, which counted
  some calls twice).
- Three earlier attempts the same day were blocked and not resumed: by a
  reviewer that looped on one tool call, by a stalled model-server request and by
  the gateway race fixed in this release. See [QUALIFICATION.md](QUALIFICATION.md)
  for budgets, limits and the earlier attempts.

### Upgrading from 4.9.0

- Experiments prepared with 4.9.0 cannot be run or resumed by this version,
  because the runner content changed. Prepare new experiments; existing results
  still report.
- Rebuild images with `ensure-image --policy build` to get `fd`. Reused images
  without it keep working, and `find` then reports `fd` as unavailable offline.
- Result readers should accept the new termination reason `repeated_tool_call`
  and the new evidence fields `tool_repetition` and `provider_retries`.
- If you are upgrading from 4.5.0, also follow the
  [4.9.0 upgrade notes](#upgrading-from-450).

### Changes since 4.9.0

- Fixed spurious `401 unauthorized` replies from the indexed inference gateway
  on Docker Desktop for macOS. When the host atomically replaces the gateway's
  active-token file, the file can briefly look missing inside the container.
  The gateway treated that gap as invalid state and rejected every token until
  its next read, up to 50 ms later, which could fail a running stage. It now
  waits up to about 100 ms to observe the replacement and still never authorizes
  state it has not read. A file that stays missing, or is malformed, is still
  rejected.

- A stage that completes more than five consecutive identical tool calls (same
  tool, arguments, result text and error flag) now stops early with the new
  termination reason `repeated_tool_call`. The worker ends Pi; the parent
  recounts the retained trace before classifying the stop. Stage evidence
  reports the longest run under `tool_repetition`. This ends a looping stage
  sooner and makes the cause explicit; it never turns a failure into a pass.
- Direct endpoints can opt into `transient_retries` (0 to 3, Pi 1.2.0 only).
  Pi's agent-level retry then retries provider errors it classifies as
  transient, such as dropped streams, instead of failing the stage on one bad
  request. Every attempt stays in the trace: stage evidence records the attempts
  and error text under `provider_retries`, retrying beyond the budget or
  exhausting it still fails, and the default remains no retries. Indexed
  bindings reject the field because their gateway still quarantines an
  uncertain upstream request.

- The supplied image recipe installs a pinned upstream `fd` 10.5.0, the static
  musl build for ARM64 or AMD64, after checking its SHA-256. Pi's `find` tool
  uses it, so `find` no longer needs a download in offline runs. Debian
  bookworm's `fd-find` (8.6.0) is not used: `find` passes `--no-require-git`
  outside git repositories, and fd added that flag in 8.7.0. Existing images keep
  working without `fd` until rebuilt with `ensure-image --policy build`. The
  4.9.1 release campaign used it natively on ARM64; the AMD64 build is
  unqualified.
- Two maintainer tests no longer depend on timing. One compared floating-point
  times inexactly, and the other could read a test server's record before the
  server wrote it; both could fail under `tools/docker_ci.py` on Linux.

## 4.9.0

First stable release since 4.5.0. It contains the changes from the 4.6.0, 4.6.1,
4.7.0 and 4.8.0 prereleases (entries below) and the changes listed here.

### Stability

- **Stable:** the capabilities qualified for 4.5.0, on native ARM64 with Pi
  1.2.0: serial, parallel and indexed runs, legacy saved and explicit endpoints,
  frozen experiments, the reviewed fixture lookup integration, scoped
  application credentials and sandboxed browser tasks.
- **Experimental:** the compiled application client and native call budgets
  (4.6.0), `registry-inspect` and `registry-recover` (4.6.1),
  `application-owner-inspect` and `application-owner-recover` (4.7.0), the
  legacy owner proof (4.8.0) and the operation SDK. They are opt-in and outside
  this release's qualification.
- Pi 0.87.1 keeps its reviewed contract but was not requalified for this
  release. Native AMD64 remains unqualified.

### Qualification

- On 8 November 2026 a fresh native ARM64 campaign on the release code
  (`9a80496`) passed all 110 planned cell oracles for Pi 1.2.0: 78 real-model
  positive cells and 32 scripted fault oracles, in 146 actual Pi segments. All
  18 coding pipelines were independently inspected, owned cleanup was confirmed
  and evidence scans found no inference keys. See
  [QUALIFICATION.md](QUALIFICATION.md) for budgets, limits and earlier attempts.
- Known limitation: the supplied image has no `fd`, so Pi's `find` tool reports
  `fd is not available` in offline runs. Agents in the campaign fell back to
  `ls` and `grep`.

### Upgrading from 4.5.0

- Application helpers launched by 4.7.0 or later write schema-3 registry
  records, which 4.5.0 and 4.6.x clients reject before dispatch. Upgrade every
  client that shares a host lease at the same time, and do not roll back after
  running application helpers. Never downgrade or delete records to satisfy an
  older client.
- Experiments prepared with 4.5.0 cannot be run or resumed by this version,
  because the runner content changed. Prepare new experiments; existing results
  still report. Saved environments, plans and historical results stay readable.
- New commands, all experimental: `compile-application-plan` with
  `run --compiled-plan`, `registry-inspect`, `registry-recover`,
  `application-owner-inspect` and `application-owner-recover`.
- An absolute `PI_LAB_LOCK_FILE` selects a dedicated host lease, with its own
  registry, for every command. Clients exclude each other only when they use
  the same lease file; leave it unset to keep the shared per-user lease.
- Maintainers: the regression suite needs Node.js 24 or later on `PATH`, and
  `tools/build_release.py` builds only when this changelog's top entry names the
  package version (`--candidate` makes an unpublishable verification build).

### Changes since 4.8.0

- Add an experimental fixed-operation SDK with independent code/runtime/policy
  approval, fresh workers, private framing, exact-reference reads, bounded
  redaction and create-only registration. Initial execution support is Linux
  ARM64 CPython 3.12.13; native-host and real application integration remain
  separate qualification gates.
- Preserve legacy validation APIs while adding explicit bounded dependency and
  project-metadata readers for the SDK. Validation does not execute a plan or
  freeze scorer assets. Existing releases and historical evidence are unchanged.
- SDK dependency reads clamp fixed provider requests to the approved grant and
  file cap, so legacy plan validation works under caps below 1 MiB. Larger
  files are still refused, never truncated.
- The SDK worker waits for its bootstrap frame with `poll`, accepting inherited
  descriptor numbers above `FD_SETSIZE`. The registration receiver checks the
  stored file's owner, 0600 mode, single link and value size itself.
- The SDK pattern forecast is recalibrated to 259 bytes per protected byte, a
  proven bound for three escape layers; protected references can total about
  32 KB. Registration size remains bounded by the call forecast (about 4 KB).
- Add `resources.existing_admission_lock` and the trusted-library
  `run_suite(existing_lease_identity=...)` binding for native hosts that must
  keep an already selected lease. Ordinary CLI admission is unchanged.
- Add `Reader.read_requirements()` for separately reviewed consumer policies and
  the `artifact_tool_observation` consumer role for the diagnostic adapter.
- Registry and owner-proof reads use bounded descriptor IO without a second
  file wrapper; registry records reject growth beyond 1 MiB after observation.
- `application-owner-inspect` and `application-owner-recover` have distinct
  help text. The `tools/qualification` registration modules are aliases of the
  installed SDK modules.
- Release builds refuse unless this changelog's top entry names the package
  version (`--candidate` builds are marked unpublishable), and archives are
  byte-reproducible. `tools/docker_ci.py` repeats the offline checks in a
  bounded native Linux container; the maintainer suite requires Node.js 24+.
- An absolute `PI_LAB_LOCK_FILE` selects a dedicated host lease (and its own
  registry) as every command's default; unset keeps the shared per-user lease.
  The indexed qualification campaign can freeze a fresh dedicated lease with
  `--lock-file` and exports it to every phase and child command.
- The indexed campaign can qualify a subset of reviewed Pi releases with
  `--release`; its cell, segment, inspection and launch totals are derived from
  the selected matrix (the default for both releases is unchanged), and the
  infrastructure checks use the first selected release's core image.
- Container cleanup after a run has its own 60-second window, and each
  `docker inspect` or `docker rm -f` call may take up to 30 seconds. Previously
  each call had 5 seconds, taken from the remaining process grace (10 seconds
  for an unstaged run such as a preflight), so a loaded Docker daemon could turn
  a completed run into `cleanup_error`. In-run signals keep the 5-second bound,
  and unconfirmed cleanup still fails closed.

## 4.8.0 (experimental candidate)

- Add the versioned `legacy_derived_v1` owner-proof method and
  `application_owner_legacy_1` cohort without rewriting historical records,
  original failure accounting, waits or intent encodings.
- Validate complete original source/instance, launcher, host-root, retained
  namespace and authority closure. Keep standard-workspace and diagnostic
  disposable scopes distinct. The enabled real source family is the reviewed
  artifact diagnostic; standard vectors are synthetic interface conformance.
- Bind fresh writer/daemon/label/holder checks and descriptor-relative removal
  to the original lease, exact roots, protected inputs and namespace identities.
  Preserve strict privacy, byte/reference/entry limits and original removal facts.
- Publish create-only intent, independent anchor, selection, terminal and index
  with explicit durability ordering. Partial or lost selected state blocks;
  failure records never rewrite a terminal or grant adoption/retry authority.
- Add identifier-free inspection summaries, closed cleanup diagnostics and a
  version-1 SDK reader specification with 37 sanitized conformance vectors.
  Unsupported/frozen consumers remain extension-required before provider import.
- Retain Python 3.10 support for queryless browser requests and authenticated
  fixture pagination while preserving strict parsing of nonempty queries.
- Keep real owner cleanup, extended SDK consumption and downstream integration
  qualification pending. Offline/native synthetic checks, source review and
  release metadata do not qualify original evidence gaps or a live campaign.

## 4.7.0

- New ordinary helper records use schema 3 with owner cleanup contract 1.
  Older readers reject these records; use one compatible controller cohort.
  Historical records and outcomes remain unchanged. Native integration and
  extended SDK proof-read qualification remain separate requirements.

- Add read-only application-owner inspection and explicit retained-terminal
  cleanup for already released ordinary helpers. Preserve original failed
  accounting and keep cleanup receipts separate from sealed results.
- Record normal helper custody before dispatch and bootstrap, then publish
  proof after final stage cleanup. Revalidate selected proof, private-path
  absence and retained metadata, including all-released admission.
- Refuse unsupported authority scopes and frozen SDK policies without proof
  read authority. No new model, application or container dispatch is performed
  by owner cleanup.
- Preserve failed credential accounting through dependent generic recovery,
  compare related identities independently of directory order, and enforce
  read limits/privacy across complete proof graphs. Recognize the runner's
  browser stage and avoid allocating receipts before runner identity is available.
- Block file cleanup while another pending registered owner holds an overlapping
  run root or mount, including read-only and aliased paths, without taking over
  unrelated cleanup.

## 4.6.1

- Diagnose blocked host-registry admission with closed phase, condition,
  filesystem operation, OS-error category and possible partial effects in both
  standalone CLI failures and sealed run results.
- Add offline `registry-inspect` and explicit `registry-recover` commands under
  the existing host lease. Recovery records a separate durable intent and
  terminal receipt without dispatching a fresh probe, participant or model call.
- Bind receipt publication to held directory descriptors; reject replaced
  namespaces, linked or tampered receipts and unbounded output. Preserve terminal
  interruption evidence and distinguish lease failures from body/timer failures.
- Keep diagnostic context current when exception objects are reused, while
  preserving the original inner operation through nested error wrappers.
- Freeze the diagnostics dependency in application-helper bundles and preserve
  the exact historical bundle shapes and cleanup evidence. Ownership, writer,
  inference and sensitive-cleanup admission predicates remain enforced.
- Record a bounded, configurable extracted-source release-test budget and retain
  partial stdout/stderr when verification times out.
- Verification covers synthetic Docker/model boundaries, native temporary
  filesystem/lease operations and local service fixtures. Native qualification
  of the changed admission/recovery scope remains deferred; previous measurements
  retain their original source/runtime identities. The experimental application
  and native-budget limits described for 4.6.0 still apply.

## 4.6.0

- Add an opt-in compiled application-client profile with typed API/browser
  operations, helper-owned credential references, automatic evidence receipts
  and bounded explicit pagination. Unsafe requests reject before effects;
  workflows and mutations are never implicitly replayed.
- Independently validate exact participant identity, required artifacts and
  publication receipts after settlement. Diagnose incomplete reports without
  automatically continuing the participant or repairing its output.
- Compile and validate the same final representation used for dispatch,
  including runtime, dependencies, credentials, rendered prompts and contracts.
  Integrate the compiled route with serial, indexed and parallel preparation.
- Centrally account native calls and reserve reporting capacity; close new
  business admission monotonically at the reporting threshold.
- Add an authenticated application example with an independent root oracle and
  correct current harness-version documentation while retaining dated evidence.
- Preserve root-array API result projections, screen known credentials hidden
  by standard JavaScript Unicode code-point escapes, respect declared aggregate
  host budget fractions and report valid compiled stage identifiers up to
  64 characters. Keep historical test fixtures independent of host PID state.
- Native qualification of the new application-client/native-budget scope is
  partial. Authenticated browser acceptance and affected runtime safety/admission
  qualification remain deferred. Offline source/package checks and independent
  code review do not establish live execution, cleanup or model quality. All
  historical measurements retain their original executable and environment
  identities; no new native diagnostics are claimed for this candidate.

## 4.5.0

- Add opt-in indexed inference environments with explicit credential sources,
  exact-authority confirmation, revocation and frozen per-stage assignments.
- Keep upstream credentials outside indexed Pi workers through a bounded broker
  with scoped capabilities, all-selected-key redaction, isolated snapshots and
  networks, one cooperating inference slot and durable uncertainty quarantine.
- Integrate discovery, selection, confirmation, qualification and recovery into
  the installed skill, with single/serial/parallel and role-map examples and
  allowlisted public exports. Preserve legacy schemas and Pi 0.87.1/1.2.0 support.
- Reject ownership intents before registry capacity exhaustion, preserve cleanup
  updates and retained history, and check campaign headroom before dispatch.
- Qualify the recorded executor on native ARM64 across both Pi releases: all
  220 cell oracles passed, with 292 actual Pi segments, 36 inspected coding
  pipelines and confirmed physical/private cleanup. Live profiles used two
  credential references on the same backend/model; broader compatibility and
  downstream application acceptance remain separate claims.

## 4.4.0

- Add explicit schema-2 two-trial scheduling with weighted reservations, private
  host controllers, durable ownership recovery, isolated snapshots/networks and
  a bounded one-slot inference gateway. Schema 1 remains serial.
- Preserve scoped application credentials, cleanup/redaction and exact Pi
  0.87.1/1.2.0 contracts. Keep uncertain cleanup or inference termination blocked.
- Expand developer onboarding with runnable Python/Node examples and endpoint,
  image, qualification and result-inspection guidance.
- Qualify the experimental two-trial contract on native ARM64 for both reviewed
  Pi releases: 124 planned cell oracles and 172 actual Pi segments, with real-model
  and scripted fault evidence separated and owned cleanup confirmed.
- Enforce cumulative inference deadlines through DNS/TLS/headers and response
  metadata; incomplete chunk/trailer framing cannot release an uncertain slot.
- Exact-head configured review must be completed before promotion.

## 4.3.0

- Retain typed, whitelisted host-busy, invalid-policy and insecure/unavailable-lock
  diagnostics with bounded nonsecret guidance, sealed accounting and real lease tests.
- Reject Copilot quota/error/empty submissions as completed review; require the
  recognized completion overview before exact-head review readiness.
- Add exact reviewed Pi 1.2.0 support alongside preserved 0.87.1 behavior and
  fixture declaration/asset identities, with shared host/worker admission.
- Validate release-specific cancellation settlement, reject live legacy fallback,
  and bind continuation to image/release/contract identity.
- Retain profile and tool-policy violations across authorized recovery.
- Freeze release contracts in experiments while preserving historical reading.
- Cover nested client/tool JSON credential escaping without general transformed
  secret guarantees; retain scoped delivery, stopped cleanup and snapshot scanning.
- Add a separately bounded maintainer ARM64 qualification harness with private
  evidence and independent protocol, model, credential, browser and fault oracles.

## 4.2.1

- Require observed sandboxing for browser-check; trusted opt-out runs cannot
  qualify sandbox admission. Reject hidden GPU sandbox-disabling arguments.
- Verify the daemon architecture for native ARM64 browser policy/admission;
  selected or emulated image architecture is insufficient.
- Discard credential snapshots on scan exceptions through the same fail-closed
  inspection path used after stages.
- Add exact-head asynchronous review completion and finding triage before merge,
  with a read-only paginated GitHub readiness gate and regression fixtures.

## 4.2.0

- Add an explicit pinned native ARM64 Chromium user-namespace seccomp policy,
  retaining non-root/no-capability/read-only/resource isolation and no-new-privileges.
- Add credential-free browser-check admission with actual Chromium namespace and
  seccomp observations; default container policy never silently changes.
- Freeze/recheck selected policy bytes and retain identity in run/experiment evidence.
- Reject hidden sandbox opt-outs in browser-options; distinguish environment
  admission from application/model correctness and preserve blocked-run history.

## 4.1.0

- Add per-agent application-secret references resolved from the owner-only host
  store, with isolated `PI_APP_*` delivery and no inference-key/persona fallback.
- Redact exact application values and JSON-escaped forms from capture/diagnostics;
  exclude sensitive emitted files and untrusted live credential-stage heartbeats.
- Remove sensitive stage sessions, resume copies, runtime and outbox on stopped
  success/failure/cancellation; scan shared snapshots before later dispatch and
  fail closed on contamination, unknown coverage or uncertain cleanup.
- Purge registered sensitive material after owned-container crash reconciliation.
- Test two-persona onboarding/authenticated effects with actual local HTTP clients
  and independent service observations. Docker/Pi fixtures do not establish live
  downstream application, container or model qualification.

## 4.0.1

- Scan the complete tree before in-place writable admission, including ignored
  directories; reject symlinks, hardlinks and inspection failures.
- Preserve stop-after-failure across cleanup recovery, controller loss and
  successful diagnostic retries. Keep explicit cancellation behavior separate.
- Use collision-checked UUID paths for frozen case/variant plans while preserving
  unambiguous legacy reporting.
- Reject source-contained exports before manifest, archive or installer mutation,
  including canonical and filesystem aliases.
- Use standard Agent Skills name/description frontmatter.
- Separate maintainer tests and stored validation output from the installable
  skill. Publish clean source and skill archives without internal planning history.

## 4.0.0

- Preserve existing project installations with explicit clean, repeated,
  conflicting and failed outcomes.
- Provide universal, Claude Code, Codex and Antigravity archive layouts with
  complete runtime resources and integrity manifests.
- Document version-scoped parent discovery separately from direct CLI execution.

## 3.0.0

- Add frozen repeated application experiments, independent structured scoring,
  accountable comparison denominators and retained failed attempts.
- Add an opt-in fixture lookup profile with immutable assets and observed tool use.
- Add durable separated outcomes, parent-owned stage controls, bounded budget
  revisions and linked authorized recovery.
- Pin the Pi 0.87.1 CLI/event contract and distinguish source inspection, offline
  fixtures and exact live qualification.

## Earlier versions

Established portable English instructions, project/environment/resource contracts,
Python and Node examples, per-stage working directories, native architecture
checks, bounded image builds and serial host admission. Legacy plan/endpoint
schemas remain readable; current safety and compatibility requirements apply.
