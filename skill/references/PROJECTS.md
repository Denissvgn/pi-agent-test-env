# Adapting projects and environments

Application evaluation scope, the optional `fixture_lookup` integration and the
implemented trial/scorer/provenance contracts are defined in
[EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md). The existing plan examples below
remain schema 1; experiment preparation/execution uses the frozen matrix described
in [EXPERIMENTS.md](EXPERIMENTS.md).

## Discovery contract

Read the repository before writing its plan. Determine runtime and package-manager
versions, lockfiles, generated artifacts, entrypoints, actual test commands,
services, test data, and code-generation steps. Record these in
`assets/task-brief.example.md`. Ask only for genuinely missing acceptance criteria
or permissions; do not infer an absent test as a successful check.

An environment contract is a trusted host-side JSON file:

```json
{
  "schema": 1,
  "required_commands": ["python3", "node"],
  "probes": [
    {
      "name": "python-floor",
      "argv": ["python3", "-c", "import sys; assert sys.version_info >= (3, 10)"],
      "timeout_seconds": 30
    }
  ]
}
```

Probes are offline and key-free. Optional `stdout_regex` enforces a version/output
contract. They run in addition to baseline Pi/Node/Python/Git/Bash/ripgrep checks.
They are executable trusted input, not safe to copy blindly from untrusted tasks.
This contract verifies a supplied image; it does not install missing toolchains. What the runner does to
every container, and what any image must provide (tools open to every uid, a read-only root, no `VOLUME`),
is on [IMAGE-CONTRACT.md](IMAGE-CONTRACT.md); `ensure-image` and `doctor --probe-image` check it.

The stock image provides Node 24, Debian Python with venv support and ripgrep.
From 4.9.1 it also installs a pinned, checksum-verified upstream `fd` 10.5.0
for Pi's `find` tool, so `find` needs no download offline. Images built from the
4.9.0 recipe or earlier have no `fd`: rebuild them, or grant `ls` and `grep`
alongside `find`. A reused image needs Node >=22.19 for the baseline and the
required Pi flags; your project contract can require Node 24, `fd`, another
application interpreter, or exact versions. Outside a git repository, which
includes every snapshot, `find` passes `--no-require-git`, so a reused image
needs fd 8.7.0 or later as `fd` or `fdfind`; Debian bookworm's `fd-find` is
8.6.0.
For a project pinned to an older Node incompatible with Pi, put its runtime behind
an explicit alternate executable in a reviewed image while Pi retains a supported
Node. Do not downgrade the agent runtime to satisfy the application accidentally.

Use `--apt-package` for additional Debian packages; the bundled Dockerfile assumes
a Node/Debian-compatible base with `apt-get`, npm, and a `node` user. It is not a
generic recipe for Alpine or arbitrary images. For Go, Rust, Java, dotnet, pnpm,
uv, browser-specific builds, or proprietary dependencies, build a separate reviewed
image from pinned sources and reuse it, or build through the same bounded executor:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image \
  --image my-project-agent:dev --policy build --pi-version "$PI_VERSION" \
  --dockerfile /absolute/path/env/Dockerfile \
  --build-context /absolute/path/env \
  --environment /absolute/path/environment.json \
  --resources "$SKILL_DIR/assets/resources/balanced.json"
```

A file that only adds tools to an image you already have is shorter: see
[A project image on an admitted image](#a-project-image-on-an-admitted-image).

The custom Dockerfile must use the provided `PI_VERSION` build argument (or its
own reviewed equivalent pinned to the same version) and install all baseline
tools. `BASE_IMAGE`, `WITH_BROWSER`, and `EXTRA_APT_PACKAGES` are also passed; a
custom file only uses them if it explicitly declares/handles them. Do not assume
a custom builder inherits the stock Dockerfile's packages or secret exclusions.
Verify the actual required versions.

## A project image on an admitted image

A project that needs more tools than an admitted image has does not repeat the steps that install Pi and
the baseline. Its Dockerfile starts from `pi-base`, the image named by `--from-image`
([examples/layered-image/Dockerfile](../examples/layered-image/Dockerfile)):

```dockerfile
FROM pi-base
USER root
RUN apt-get update && apt-get install -y --no-install-recommends shellcheck && rm -rf /var/lib/apt/lists/*
USER node
```

The command below builds on the image of the qualified Pi release, 1.12.0, under its own name;
[SUPPORT.md](SUPPORT.md#pi-releases) shows how to build that one.

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image \
  --from-image pi-agent-tests:core-1.12.0 \
  --dockerfile "$SKILL_DIR/examples/layered-image/Dockerfile" \
  --image my-project-agent:dev
```

`pi-base` is not a name in any registry. The runner probes the admitted image, checks it against the
[image contract](IMAGE-CONTRACT.md), saves it with `docker image save` into an owner-only directory under
`~/.cache/pi-agent-test-env` and hands that directory to the build as `pi-base`. The directory is removed
after the build, also when the build fails or is interrupted. It takes up to about two and a half times the
size of the image, which is several gigabytes for a browser image; the command checks the free space first
and names the need when there is not enough. It needs Docker Engine 25.0.3 or later: the saved archive has
to be an OCI image layout that lists the image, which 25.0.0 to 25.0.2 do not always write. An older engine
is refused with `docker-too-old`; the other commands work on 25.0.

- The first `FROM` of the file is `FROM pi-base`; only `ARG` lines and comments may stand before it.
  `--base-image`, `--pi-version` and `--apt-package` are refused with `invalid-layer-dockerfile`: the base
  image decides them. `--reuse` and `--policy reuse` are refused because the command always builds.
- Only that first `FROM` is checked. A file with several stages yields its last stage, which may start from
  another image. The receipt still names the base of the first stage in `from_image`, and such a result
  passes when its Pi release, Node.js version and image contract do.
- The build has the resource limits, the time limit and the pinned BuildKit of every build. Its `RUN` lines
  may use the network and run as root, so build only a file of your own. Keep it in a dedicated directory:
  that directory is the build context unless `--build-context` names another.
- `--image` names the new image and has to be on the command line: a saved `image` default or `PI_LAB_IMAGE`
  does not count. It cannot be the built-in name or a tag of the base, also
  not in another spelling of the same name (`docker.io/`, `docker.io/library/`, `library/`,
  `index.docker.io/`).
- The new image must pass the probe and the image contract, with the same Pi release and Node.js version as
  the base. `--environment` is checked against the new image only. Otherwise the command fails with
  `image-incompatible` and removes what it built; an image that already had the name keeps it.
- The receipt (`--receipt`) has the action `layered`, the id and repo digests of the base, the SHA-256 of
  the Dockerfile and the id of the new image.

Qualification statements apply to the admitted base. A project image is not the image that a campaign
qualified: it is checked by the probe and the image contract only.

## One-command first run

`quickstart` goes from a clone to a first run of the bundled Python demo, or of
`--project DIR --plan FILE`:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" quickstart --base-url http://host.docker.internal:8000/v1 [--model ID] [--no-auth] [--pi-version RELEASE]
```

It prints seven steps as `n/7 name: result` (one JSON document with `--format json`):
host (the Docker version and platform gates), environment (`env discover`, `env save`,
`env confirm`), key, image (`ensure-image --policy auto` for the newest reviewed Pi
release or the one of `--pi-version`, under the name `pi-agent-tests:core-RELEASE`,
profile core, the native platform and `assets/resources/low-impact.json`),
preflight, smoke and run. The newest reviewed release, 1.12.0, is the qualified one
([SUPPORT.md](SUPPORT.md#pi-releases)). The environment step shows the saved context window and reply cap.
See [A reply is cut at the reply cap](TROUBLESHOOTING.md#a-reply-is-cut-at-the-reply-cap) if a reply needs more room. Each step
runs the existing command in the same process. The first step that fails ends the command
with that step's exit code, reason and remedy: 10 with no saved environment and no
`--base-url`, 2 when the server lists several models and `--model` is missing, 3 when the
key is neither exported nor stored (store it with
`secrets set`; `--no-auth` for a keyless server), 11 when the endpoint is not confirmed.

A loopback `--base-url` is refused first, with the reason and remedy of `env save` (`base-url-loopback`).

Confirming the endpoint is the user's decision. On a terminal quickstart shows the
endpoint and the model and asks once. Without a terminal it exits 11 before Docker or the
model server is asked and prints the confirm command: `env confirm --session ID` for the
saved environment, or the same quickstart command with `--yes` for a new one, with
`PI_LAB_SESSION` set in front of it so that it confirms the same session. A parent
agent passes `--yes` only when the user named that endpoint.

A second invocation skips what the real state shows to be done. The saved environment is
reused when `--base-url`, `--host-base-url` and `--model` are left out or equal to it; it is
done when it is also confirmed for this session (`PI_LAB_SESSION`), and one that is only
saved is confirmed again, never saved again. The image is done when `ensure-image` admits
it for that release on the native platform; an image of another release or
platform is built. Preflight, smoke and the run always run. On success quickstart merges
`image`, `resources` and `host_gateway` into the user `defaults.json`, replacing a value that the user set there for one of these three keys (every other key
stays; a damaged file is refused with its path and left as it is). It saves `resources` as `bundled:low-impact`,
not as a path into the clone, so the clone can be moved or deleted. It prints the line that
exports `PI_LAB_SESSION`, the run directory and the next commands. It says which image a
saved default named before, when it was another one, and when `PI_LAB_IMAGE` or a config
file still sets another image for later commands.

## The first run, one step at a time

`quickstart` does the steps below in one command. Do them one by one to see each result, or to choose the model
limits, the image or the resource policy yourself. They build the image of the qualified Pi release, 1.12.0, which is
also the newest reviewed one. Keep one terminal for all of them, and go on only
after a command succeeded.

### Look at the plan

`SKILL_DIR` is the folder that holds `SKILL.md`; in a clone of the repository it is `skill`:

```bash
export SKILL_DIR="$(pwd)/skill"
python3 "$SKILL_DIR/scripts/pi_lab.py" validate-plan \
  --plan "$SKILL_DIR/assets/python-feature.plan.json"
```

This works offline: it starts no container and contacts no model. Read the
[specification](../examples/python-project/SPEC.md) and the [plan](../assets/python-feature.plan.json). The task is to
write `slugify` without changing the specification or the tests.

### Save the model server

A session ID says for which terminal or conversation you confirmed the server:

```bash
export PI_LAB_SESSION=$(python3 "$SKILL_DIR/scripts/pi_lab.py" env new-session)
python3 "$SKILL_DIR/scripts/pi_lab.py" env status
```

`no-environment` (exit 10) is the expected answer on a fresh install. `needs-confirmation` (11) shows settings that
were saved earlier: review them, and to use them again run `env confirm` and go on with the image:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" env confirm
```

For a new server, name both routes to it. This example is for Docker Desktop and a server on port 8000:

```bash
HOST_BASE_URL='http://127.0.0.1:8000/v1'
CONTAINER_BASE_URL='http://host.docker.internal:8000/v1'
python3 "$SKILL_DIR/scripts/pi_lab.py" env discover --base-url "$HOST_BASE_URL"
```

The host route is for discovery and health checks, the container route is the one that Pi uses. For Linux and for a
server in a container see [Separate host discovery and child serving routes](#separate-host-discovery-and-child-serving-routes).
If the server needs a key, and `PI_API_KEY` is neither exported nor stored, store it in your own terminal (hidden
input) and repeat the discovery:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" secrets set PI_API_KEY
```

Take an exact model ID from the discovery. `32768` and `10240` are examples, not detected values: write the context
that your server loaded, and a reply cap below it. A model that thinks before it answers needs a
[large cap](TROUBLESHOOTING.md#a-reply-is-cut-at-the-reply-cap).

```bash
PI_MODEL='replace-with-an-exact-model-id-from-discovery'
python3 "$SKILL_DIR/scripts/pi_lab.py" env save \
  --base-url "$CONTAINER_BASE_URL" --host-base-url "$HOST_BASE_URL" \
  --model "$PI_MODEL" --context-window 32768 --max-tokens 10240
```

You can leave out `--host-base-url` for `host.docker.internal`, and both limits when the server reports the context of
the model; the command prints what it chose and why. For a server without a key add `--no-auth`. `env save` checks the
model list and one small chat request, and confirms the settings for this session. `ready` (0) means that the
environment can be used, `broken` (12) that it needs repair first. Keys stay out of plans and chat.

### Get the image

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image \
  --pi-version 1.12.0 --policy auto \
  --resources "$SKILL_DIR/assets/resources/low-impact.json" \
  --receipt "$HOME/pi-core-image.json"
```

`auto` checks the image `pi-agent-tests:core-1.12.0` when it is there, and builds it when it is not or does not fit.
`--policy reuse` never builds. Before you reuse an image, be sure that you trust where it comes from: the check runs
programs of the image. `--pi-version` holds for both: an image that carries another Pi release is not reused.
Leave `--platform` out: the platform is then the one of your Docker daemon.
[RESOURCES.md](RESOURCES.md) explains the low-impact policy, which also limits the build.

### State the choices once

The image, the resource policy and the session can be stated once, so that no later command needs an option for them.
The built-in image name is the one of the newest reviewed release, 1.12.0. Naming the image keeps it after a later review:

```bash
printf '{"schema": 1, "image": "%s", "resources": "%s"}\n' pi-agent-tests:core-1.12.0 bundled:low-impact > "$HOME/pi-lab-defaults.json"
export PI_LAB_CONFIG="$HOME/pi-lab-defaults.json"
python3 "$SKILL_DIR/scripts/pi_lab.py" defaults show
```

To keep these defaults for every terminal, save the file as `defaults.json` in the directory of the saved environment
(the directory of the path that `env path` prints) instead of naming it with `PI_LAB_CONFIG`. `defaults show` prints
every default and where it comes from; [Defaults from files and the environment](SECURITY.md#defaults-from-files-and-the-environment)
has the order and the rules.

### Test the tools, then run the task

Run these one after the other. `doctor` checks what is there, `preflight` whether a container reaches the model
server, and `smoke` makes real model calls and checks that the model reads, writes and runs a command with the tools:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" doctor
python3 "$SKILL_DIR/scripts/pi_lab.py" preflight
python3 "$SKILL_DIR/scripts/pi_lab.py" smoke
```

Then run the implementer, the read-only reviewer and the independent check:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" run \
  --project "$SKILL_DIR/examples/python-project" \
  --plan "$SKILL_DIR/assets/python-feature.plan.json"
```

The starter project stays unchanged. The plan allows up to 20 minutes for the implementation, 10 for the review and 5
for the check; how long it takes depends on your model and server.

## Generating a plan

`init-plan` writes a validated plan for a project instead of editing a copied
template:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" init-plan --project /absolute/path/project \
  --task "Describe the change" [--check 'python3 -m unittest discover -s tests'] \
  [--protect docs/spec.md] [--no-reviewer] [--output plan.json]
```

Use `--task-file FILE` instead of `--task` for a longer brief. The project kind is
the first match: `pyproject.toml`, `setup.cfg`, `requirements.txt` or a `tests/`
directory with Python files is Python; `package.json` is Node.js; `go.mod` is Go;
`Cargo.toml` is Rust; anything else is generic. The default check is
`python3 /opt/pi-lab/verify-unittest.py --start-dir tests` for Python with a
`tests/` directory, `node --test`, `go test ./...` or `cargo test --offline`. A
generic project, or a Python project without `tests/`, has no default, so `--check`
is required; a default is never guessed, because a check that passes without
testing anything gives false confidence. `--check` replaces the default, may be
repeated and is split into arguments as a shell would quote them. It is never run
through a shell, and a string with a pipe, redirect, list, substitution or subshell
is refused. So is an unquoted wildcard, `~` or `#` comment and a variable outside single
quotes: a shell would replace or drop them. Put such an argument in single quotes to pass
it on literally, or put the command in a script. The check runs in the image, and the core image has no `pytest`: a check that
calls it needs [a project image](#a-project-image-on-an-admitted-image) that installs it.

Protected paths are every `--protect` path, the `tests/`, `test/` and `spec/`
directories when present, and the task file when it lies inside the project. The
plan has an implementer (the Python template's tools and budgets) and, unless
`--no-reviewer` is given, that template's read-only reviewer. Setup is empty: when
the project has a dependency manifest the command says that setup must install the
dependencies and that the network is off unless a stage declares `inherit` and the
run allows it. The command prints how many checks the plan has, validates the plan
before writing and refuses to overwrite an existing file (default `./pi-plan.json`).
Read the generated prompts and checks before running the plan.

## Delegating one task

`delegate` hands one bounded task to the model with one command, the way a parent agent or a developer would otherwise
do with `init-plan`, `run`, `report` and `diff`:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" delegate --project /absolute/path/project \
  --task "Describe the change" [--check 'python3 -m unittest discover -s tests'] \
  [--protect docs/spec.md] [--no-reviewer] [--apply] [--format json]
```

It takes the plan options of `init-plan` and the defaults of `run` (image, platform, results directory and the rest, see
`defaults show`). It needs a saved, confirmed and ready environment and an image that is already present: it builds
no image and confirms no environment. A project with no default check and no `--check` exits 2, and an environment that
is not ready exits with the code of `env status` (10, 11 or 12); both happen before a run directory exists, as does a
missing image. The generated plan is never written into the project: the run keeps it as `plan.json` in its own run
directory, where `validate-plan` accepts it. Beside it the command writes `report.md` (the report of `report`, without the
agents' text) and `changes.patch` (the diff of `diff --patch`; none when the run never copied the project, or when the
project changed during the run: stderr then says `project-changed` and its remedy). It exits with the exit code of the run.

`--apply` applies the change only when the run ended as PASS, by calling `apply --yes` for that run, so every refusal of
`apply` holds and the project is written only when none applies. A refusal, also `project-changed`, ends the command with exit
code 2.

The text output names the outcome, the exit code, the run directory and the paths of the report and the patch. With
`--format json` stdout is one object with exactly these fields: `schema` (1), `outcome` (the status of the run, such as
`PASS`, `FAIL` or `BLOCKED`), `exit_code`, `run` (the run directory), `report` and `patch` (their paths), `changed_paths`
(the project-relative paths that the run changed) and `checks` (a list of `name`, `result` and `exit_code`). A field
that is not known is `null`, and `changed_paths` and `checks` are then empty lists. A failure prints the same fields,
also for a usage error, and its reason, message and remedy as one object on stderr. Read the report and the patch before you accept a change that
passed: a passing check is limited evidence.

## Project layouts and test commands

`required_paths` are exact project-relative paths that must exist before execution.
`protected_paths` are files/directories whose initial/final hashes must match.
The built-in prompt names them, with the targets of links below them that the runner
recorded (none with `--in-place`). It tells an agent with write access that it may update
other existing tests when the task changes the behavior they describe, so protect every
test that an agent must not touch. At most 50 names or 4,000 characters are listed; when
there are more, the prompt says that names are missing and to assume that an existing test
is protected.

An agent whose `tools` leave out `bash` is told that it cannot run commands or tests, that
this is intended, and that it judges by reading and reports what was not run. Its
capabilities list names no command. Do not ask for a test run in its task.

An agent/check `cwd` is relative to `/workspace`, defaults to `.`, and must already
exist. It is a convenience, not a subdirectory sandbox; a read-write agent still
has access to the whole project mount.

Setup commands run once, then sequential agents, then independent checks. Each
stage starts in a fresh container and shell. An environment activation or `cd`
in one stage does not persist into the next. Files inside the snapshot do persist.
Use explicit paths such as `/workspace/.venv/bin/python` in later commands.

Python with third-party packages: create a Linux venv inside the snapshot and use
a reviewed locked installation command. Do not modify system Python or the LLM
server's environment. Node: use its actual package manager and lockfile; a Node
built-in-test project does not need npm. Rust/Go: provide matching compilers and
respect lockfile/module manifests. Do not copy a macOS venv or native node_modules.

`npm ci --ignore-scripts` is a conservative template, not universally sufficient.
Some reviewed dependencies require lifecycle/build scripts; list those preparation
steps explicitly and run them key-free with parent-approved network access. Never
have the model discover this by turning off container restrictions at runtime.
Use job controls appropriate to each test runner, within `PI_TEST_JOBS` and the
Docker CPU quota. Reject a test command that silently discovers zero tests.

## HTTP/API applications

Test-only services can run in the *same* verifier container on loopback, including
when Docker networking is `none`. The helper starts the service, waits for a 2xx
readiness response, runs the test, and terminates process groups on every exit:

```bash
python3 /opt/pi-lab/with-service.py \
  --start-json '["node", "server.mjs", "--port", "4173"]' \
  --ready-url http://127.0.0.1:4173/health \
  --ready-timeout 45 --test-timeout 300 \
  -- node --test tests/api.test.mjs
```

The readiness request follows no redirect: name the address that answers with 2xx itself.
This is an example; adapt the actual service's start arguments. `TEST_BASE_URL` is
set for the service and tests. Use an in-container fake external service only when
the acceptance contract explicitly permits it. The *agent/model invocation*
required by this skill must remain real, not a mocked provider response.

For a database or dependency in another container, the parent prepares that test
infrastructure outside the child, applies its own resource limits, passes only a
test endpoint, and authorizes check networking. This runner does not provision a
Docker Compose stack or manage its aggregate resource budget automatically. Never
pass the Docker socket to Pi or use production credentials in integration tests.

### Authenticated external applications

External-service reachability does not supply authentication. Declare each
worker's application credential through the schema-1 agent `application_secrets`
map and place values in the owner-only host store outside the project. The runner
supplies only that stage's declared `PI_APP_*` variables, separately from the
inference key. Missing/insecure references and incomplete cleanup block dispatch;
independent checks remain application-key-free. Only isolated snapshots are
supported for credential-bearing plans.

For persona onboarding and authenticated effects, retain the application's actual
handoff payload and an independent service-side identity/effects oracle. A local
fake service tests the client contract but does not qualify real application
semantics. The reviewed fixture profile is unrelated to credential delivery.
See [APPLICATION-CREDENTIALS.md](APPLICATION-CREDENTIALS.md) for exact usage,
redaction, snapshot scanning, retention and crash recovery limits.

## Monorepos and multiple agents

`assets/monorepo.plan.json` illustrates separate API/client starting directories.
Agents are sequential and share the same isolated snapshot. Prompts should identify
allowed components and handoff artifacts. A fresh agent does not inherit another
agent's conversation. Read-only review runs with the project mount read-only and a
writable runtime subdirectory. Test helpers and outer logs stay outside the mutable
checkout. Parent-level final approval must read the reviewer's findings; the
mechanical runner does not classify prose as a merge decision.

For independent alternatives, run distinct plans/snapshots serially. Do not launch
multiple writers on one checkout or bypass the host admission lock. Durable human
handoff should identify the run directory and exact changed files, not merge one
agent's entire workspace automatically.

## Snapshots, Git, and secrets

By default the original project is not mounted. The snapshot skips `.git`, `.pi`,
`.agents`, `.pi-runtime`, `.pi-lab`, dependency caches, venvs, typical key files
(`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`,
`id_dsa*`, compared without regard to case) and special files. It materializes
regular files as new inodes, not hard links. A relative symbolic link is copied as
a link when, in the copy, it resolves to a regular file of the copy: a link that
leaves the project, passes through another link or a directory link, points to a
directory, to a skipped file, or nowhere, and every absolute link, is skipped. A
credential-bearing or indexed run copies no link. After the copy one line on
stderr counts the skipped paths by class (symbolic link, version-control
directory, secret pattern, excluded name, `--exclude` pattern, special file,
unreadable path, changed during copy), unless there is nothing to count; the
paths are in `copy.skipped` of `summary.json`, and the copy exceeding
`--max-project-mb` still stops the run.
`--include PATTERN` (repeatable; a file name, or a project-relative path when it
holds a slash; case ignored) takes back a path that a secret pattern skipped, such
as `.env.example`. It never takes back `*.pem`, `*.key` or `id_*`, a
version-control directory, a built-in exclusion, a `--exclude` match or anything
outside the project, also not below a directory it restored; a pattern that restores nothing
is named on stderr. `run --compiled-plan`, `experiment-prepare` and the plain run print the same line
and `run` records the same `copy` section. A path of the project that cannot be read (for example a
directory without search permission) stops the run with `project-unreadable`; fix the permission.
`--exclude` helps only for a directory, because the hashes of the project cover excluded files too. A protected path that is a link, or a directory holding links, also protects the files
the links name: the runner adds them before any agent starts and lists them in
`protected_inputs.link_targets`. The folders and links that such a link passes through are listed
in `protected_inputs.link_passages`: an agent may change other files there, but removing,
replacing or locking one counts as a change of the protected inputs. The
patterns and the paths they restored or were refused are in `copy.includes`,
`copy.included` and `copy.include_refused`; a scored check sees the same files.
`--include` affects snapshots only. These are convenience exclusions, not a complete
secret scanner. Audit fixtures and use a disposable source tree for untrusted
projects.

No `.git` means Git-history/version-derived builds need preparation. Supply a
version artifact, or use a separate disposable standalone checkout with an
explicitly approved `--in-place` workflow. A linked worktree may reference a host
`.git` outside the container and is not automatically portable. Do not blindly
mount the parent repository, home directory, or hidden credentials to fix it.

`--in-place` exposes the complete selected directory, not the snapshot exclusions;
ignored files can still be read and written by a writable stage. Before the first
writable project stage, admission scans every entry, including excluded and
secret-looking directories, without following links. Symlinks, dangling links,
multiply linked regular files and metadata/enumeration errors block admission.
Normal directory link counts are accepted. `--exclude` affects snapshots only;
it cannot narrow this admission scan. The filtered change inventory retains its
existing exclusions and is not a safety scan. The host lease assumes cooperating
writers; admission cannot prevent arbitrary hostile host mutation afterward.
Prefer the default copy, review `copy.skipped`, and apply only verified changes
after acceptance.

## Separate host discovery and child serving routes

Endpoint `base_url` remains the child serving route. Optional `host_base_url`
is used by saved-environment health and host diagnostics. On macOS, when an
endpoint file omits `host_base_url`, `doctor` probes Docker host names
(`host.docker.internal` and `gateway.docker.internal`) at `127.0.0.1` with the
same scheme, port and path. Other hosts and Linux endpoint files use
`base_url` when the override is absent. `preflight` checks the child route
from the container.

For a server on this host, save `--base-url http://host.docker.internal:8000/v1`.
`env save` then checks it at `http://127.0.0.1:8000/v1`, unless `--host-base-url` names
another address, for example because the server does not listen on 127.0.0.1 or its
certificate does not cover it. On Linux add `--host-gateway`: Docker there knows the
name only with that mapping, and the server has to listen on an address that
containers reach, not only on 127.0.0.1. The flag is saved with the environment, not
in the endpoint, and applies to every command that takes its endpoint from the saved
environment; a command with `--endpoint FILE` needs the flag itself. With
`--network container:ID` no mapping is added, because Docker refuses the combination.
The context window that the server reports for the model is asked over the host route, `host_base_url`, not over `base_url`. A container address in `base_url` can lead to another server than the host route does, and that server may report another context; matching model IDs do not show that both routes report the same context.
`env save` refuses a loopback address as `--base-url`, in every spelling, with the
reason `base-url-loopback`. With `--network host` it would be right: describe such an
endpoint in a file and pass it with `--endpoint`.

For a model on a Docker network with a published host port, discover at
`http://127.0.0.1:18080/v1`, then save with
`--base-url http://model-server:8080/v1 --host-base-url http://127.0.0.1:18080/v1`.
Use the server's existing user-defined network via `--network` for runtime calls.
Setup needs a reachable host route before image qualification; a container-only
route without host discovery is not supported. LAN and legacy single-URL setups
need no extra option. Both routes enter the environment fingerprint and run
record; changing either invalidates session confirmation. Host and child check
the exact selected model independently. Matching IDs do not attest identical
weights. No alternate route or model is chosen after a failure.

## Nested Python unittest checks

Invoke `/opt/pi-lab/verify-unittest.py --start-dir tests` from the selected stage
`cwd`, including `services/api`; the helper puts that working directory on the
import path. No global PYTHONPATH is needed. For a package whose import root is
an ancestor, use `--top-level-dir ..` (relative to cwd) and normal package
`__init__.py` files. Zero discovered tests, failed imports and assertions fail
acceptance. The output retains `INDEPENDENT_TESTS_RUN=N` for legacy consumers;
this legacy verifier does not claim structured scorer metrics.

## Indexed inference opt-in

For different implementation/review inference bindings, select standalone plan schema 2 or schema-3 variant-owned maps explicitly. Each stage starts a fresh Pi session; continuation retains that stage’s exact binding. Setup/scorers receive no inference assignment. See [INFERENCE-ENVIRONMENTS.md](INFERENCE-ENVIRONMENTS.md).
