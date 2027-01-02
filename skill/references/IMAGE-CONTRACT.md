# Image contract

What the runner does to every container it starts, and what an image must provide so that a run works
the first time. Read it before you build a project image. `ensure-image` and `doctor --probe-image` check
the parts of it that a probe can observe, before any run.

An image carries the project's toolchain next to Pi. The runner decides everything else: the user, the file
system, the mounts, the environment and the network. The image's own `USER`, `ENTRYPOINT`, `WORKDIR` and
`ENV` do not decide how it runs.

## What the runner does

The same options go to the container of every stage: the image probe, `boundary`, `preflight`, `browser`,
setup steps, agents and checks. Arguments that differ between stages are named where they differ.

### Docker options

| Option | What it does and why |
| --- | --- |
| `--name` | A unique name, so the runner can remove the container and prove that it is gone. |
| `--cidfile` | A host-side receipt where Docker records the container ID before startup. The supervisor uses it to interpret [launch refusals](AUTOMATION.md#container-launch-refusals). |
| `--init` | A reaper as process 1, so that processes a tool leaves behind do not outlive the stage. |
| `--platform` | The selected platform. An image of another platform is refused. |
| `--label` | Marks the container as the runner's, and the run and launch it belongs to, for cleanup and recovery. |
| `--read-only` | The root file system is read-only. |
| `--user` | The caller's uid and gid (`--uid`, `--gid`), never the image's `USER`. The container has no `passwd` entry for it unless the image happens to define that uid. |
| `--cap-drop` | `ALL`: no capability. |
| `--security-opt` | `no-new-privileges=true` and `seccomp=builtin`, Docker's built-in seccomp profile, whatever the default of the daemon is. The browser profile with `--browser-sandbox-policy chromium-userns` has its own seccomp profile instead. |
| `--ipc` | `none`: no shared memory with other containers or the host. |
| `--pids-limit`, `--memory`, `--memory-swap`, `--cpus` | The resource limits; see [RESOURCES.md](RESOURCES.md). Memory and swap are equal. |
| `--network` | See [Network](#network). |
| `--workdir` | `/workspace`. |
| `--entrypoint` | `python3`: the runner replaces the image's entry point with the helper `/opt/pi-lab/worker.py`, so `python3` must be on `PATH`. |
| `--tmpfs` | `/tmp` as `rw,nosuid,nodev,noexec,size=256m,mode=1777`. It is for tools that ignore `TMPDIR`. It holds no program, counts against the memory limit and disappears with the container. |
| `--mount` | See [Mounts](#mounts). |
| `--env` | See [Environment variables](#environment-variables). |
| `--add-host` | With `--host-gateway`: maps `host.docker.internal` to the host gateway. With `--network endpoint-only` an agent or preflight container gets the endpoint's host name mapped to the relay instead. |
| `--dns` | Only with `--network endpoint-only`, when the engine's resolver would answer for outside names, or the proof's control probe cannot resolve one: names the relay, which has no resolver, so they stay unresolved. |

### Mounts

| Target | Source and access |
| --- | --- |
| `/workspace` | The project copy (or the project, with `--in-place`). Writable for a stage with write access, read-only for a stage without it (reviewers, checks with a scorer). |
| `/opt/pi-lab` | The frozen helpers of the skill. Read-only. |
| `/opt/pi-control` | The stage's task, endpoint file and inbox. Read-only. |
| `/opt/pi-control/outbox` | The one writable place under `/opt/pi-control`: the stage's answers to the runner. |
| `/pi-state` | Fresh runtime state of the stage: home, caches, `TMPDIR`, sessions. Writable. |
| `/opt/pi-scorer` | A frozen scorer, for a check that has one. Read-only. |
| `/opt/pi-profile` | The files of a custom agent profile, for an agent stage that uses one. Read-only. |

### Environment variables

The runner sets these on top of the image's own `ENV`; where a name appears in both, the runner's value wins.

| Variable | Value and why |
| --- | --- |
| `HOME`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_RUNTIME_DIR`, `PI_CODING_AGENT_DIR` | Directories under `/pi-state`: the image's home directory is never used. |
| `TMPDIR`, `TMP`, `TEMP` | `/pi-state/tmp`: the place for files that must be executed. |
| `npm_config_cache`, `PIP_CACHE_DIR`, `PUPPETEER_CACHE_DIR` | Package caches under `/pi-state/cache`. |
| `PUPPETEER_SKIP_DOWNLOAD`, `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD` | Nothing downloads a browser at run time. |
| `PUPPETEER_EXECUTABLE_PATH`, `CHROME_BIN` | The Chromium that the image reports (`/usr/bin/chromium` until it has reported one). |
| `CHROME_NO_SANDBOX`, `CHROME_SOFTWARE_WEBGL` | `1` only with `--allow-browser-no-sandbox` and `--software-webgl`. |
| `PI_LAB_READONLY_PROJECT`, `PI_LAB_STAGE_ACCESS` | Whether the stage may write to `/workspace`. |
| `PI_LAB_NETWORK_MODE` | The stage's network mode. |
| `PI_LAB_ROOT_READONLY`, `PI_LAB_RUNTIME_PATH` | `1` and `/pi-state`: what the helper checks against. |
| `PI_LAB_RUN_ID`, `PI_LAB_ATTEMPT_ID` | The run and attempt of a stage that is not an agent. |
| `PI_LAB_STAGE_CONTEXT` | The stage description of an agent stage. |
| `PI_LAB_API_KEY` | Empty, except for the stages that call the model (preflight and agents), which get the key by name from the runner's environment. It never comes from the image. |
| `PI_APP_*` | An application credential, by name, for an agent stage that was assigned one. The image may not declare any. |
| `HOST_ARCH`, `CONTAINER_ARCH` | The daemon's platform and the container's. |
| `PYTHONDONTWRITEBYTECODE`, `PYTHONUNBUFFERED` | `1`: the root is read-only and output is not buffered. |
| `PI_OFFLINE` | `1`: Pi does no start-up network work. It is not a network control. |
| `NO_PROXY`, `no_proxy` | `*`: no proxy. |
| `USER`, `LOGNAME` | `pi-lab`: a name for tools that insist on one. |
| `PI_TEST_JOBS`, `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMEXPR_NUM_THREADS`, `VECLIB_MAXIMUM_THREADS`, `UV_THREADPOOL_SIZE`, `CMAKE_BUILD_PARALLEL_LEVEL`, `MAKEFLAGS`, `CARGO_BUILD_JOBS`, `RAYON_NUM_THREADS`, `GOMAXPROCS`, `npm_config_jobs` | The effective job count, as a hint to tools that start workers. A tool may ignore it; the quota still applies. |

### Writable places

A container can write to `/workspace` (only a stage with write access), `/pi-state`, `/opt/pi-control/outbox`
and `/tmp`. Every other path is read-only, whatever its owner and mode in the image.

### Network

The image probe, `boundary`, `browser`, and setup steps and checks that do not ask for the network run with
`--network none`. Preflight and agent stages use the run's `--network` (`bridge` by default). A setup step or
check that asks to inherit the run's network gets it only when the run allows it. With `endpoint-only`, a
preflight or agent stage joins the relay's internal network and reaches the model endpoint and nothing else.

## What an image must provide

Each item is a clause. The probe judges those with an identifier; the others are what the probe cannot see
and what a first run shows.

| Clause | The image must |
| --- | --- |
| `platform` | Be built for the selected platform. |
| `python3` | Have `python3` on `PATH`: it is the entry point. |
| `baseline-tools` | Have `node` (22.19 or later), `npm`, `pi` with the flags of its release, `git`, `bash` and `rg` on `PATH`, and `chromium` for the browser profile. The project's own `required_commands` and probes (`--environment`) are tools too. |
| `tools-any-uid` | Make every tool of the previous clauses readable and executable by any uid, including the directories that lead to it: the container runs as the caller's uid, which the image does not know. |
| `read-only-root` | Allow no new file in `/`, `/usr/local`, `/opt` or `/home`. |
| `writable-tmp` | Allow a new file in `/tmp`. |
| `no-volume` | Declare no `VOLUME`. |
| `no-credential-variables` | Have no variable whose name looks like a credential and has a value. |
| `no-reserved-variables` | Have no variable whose name starts with `PI_APP_`. |
| (not probed) | Rely on no `passwd` entry, no home directory outside `/pi-state` and no writable root file system. The probe runs under these conditions, so a tool that needs them fails `baseline-tools` or `tools-any-uid`; a project tool that is not probed fails at its first run. |

`platform`, `no-volume`, `no-credential-variables` and `no-reserved-variables` are refused by their own
reasons (`image-platform-mismatch`, `image-unsafe`) before a container starts; the check lists them as passed
when it gets as far as the probe.

The image's own `USER` does not matter, because the runner always overrides it. An image whose default user is
root gets a warning from `doctor`, never a blocker.

## How it is checked

- `ensure-image` probes the image as the caller's uid before it admits it, judges the clauses and records them
  in the receipt (`image_contract`: the uids that were observed, the default user and each clause as `passed`
  or `failed` with its remedy). A violated clause refuses the image with `image-contract-violated`; the message
  names the clause, the path and its mode. This holds under every policy: an image that exists and violates a clause
  is never built over, so fix it or ask for a build with `--policy build`.
- `doctor --probe-image` runs the probe twice, as the caller's uid and as uid and gid 65534, and reports the row
  `image-contract`. A tool that one uid can run and the other cannot fails the check with the tool's path and
  mode. The default user is reported in the row. The second container gets control directories that uid can read
  and write, and nothing else on the host is widened for it.
- What `ensure-image` tags:
  - An image that already carries the selected name gets no tag. The receipt's `alias` is that name.
    [Support](SUPPORT.md#pi-releases) describes how `--image`, defaults and `--pi-version` select it.
  - `--reuse X` with `--image Y` or with `--pi-version` tags an accepted X with the selected name.
  - `--reuse X` with neither, and the image name is the built-in one: X is tagged `pi-agent-tests:core-<release>` after the Pi release it carries. When the image name comes from a defaults layer (`defaults.json`, a `--config` file or `PI_LAB_IMAGE`), X is tagged with that name.
  - A build tags the new image with the name it was asked for and has no alias.

  `run` without `--image` uses the built-in name, `pi-agent-tests:core-` and the newest reviewed release.

An image built by an earlier release of the bundled Dockerfile passes. A project's own image that worked
before and violates a clause is refused now; the remedy in the message is the fix.
