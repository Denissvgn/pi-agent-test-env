# pi-agent-test-env

[![Version](https://img.shields.io/badge/version-4.11.0-blue)](skill/CHANGELOG.md)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](skill/README.md)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-compatible-7B61FF)](skill/SKILL.md)

Run real [Pi coding agents](https://github.com/earendil-works/pi) against your chosen
OpenAI-compatible Chat Completions endpoint, give them a bounded Docker workspace,
and evaluate their work with checks you control.

Use it from the terminal or install it as a skill for a parent development agent.
The host runner uses the Python standard library; Pi and the task toolchain run
inside the selected image. You provide the model server separately.

## Stability

Version 4.11.0 is a stable release with the same stable scope as 4.10.0, on Pi
1.5.2: the capabilities qualified for 4.5.0, namely serial, parallel and
indexed runs, legacy saved and explicit endpoints, frozen experiments, the
reviewed fixture lookup integration, scoped application credentials and
sandboxed browser tasks. Every child container now has a writable,
non-executable `/tmp`. On 15 November 2026 a fresh native ARM64 campaign on the
release code passed all 110 planned cell oracles for Pi 1.5.2. Qualified support
covers Pi 1.5.2 only: Pi 0.87.1 and 1.2.0 keep their reviewed contracts but were
deferred from this release's qualification, and native AMD64 remains unqualified; its
core image is verified in CI with a scripted model.

These opt-in features are experimental and outside that qualification:

- the [compiled application client](skill/references/APPLICATION-CLIENT.md) and its native call budgets
- [application owner cleanup](skill/references/APPLICATION-OWNER-CLEANUP.md) and the [legacy owner proof](skill/references/OWNER-CLEANUP-COMPATIBILITY.md)
- the offline `registry-inspect` and `registry-recover` commands
- the [operation SDK](skill/references/OPERATION-SDK.md)
- [transient provider retries](skill/references/PI-COMPATIBILITY.md#transient-provider-retries) for direct endpoints, new in 4.9.1
- the additions for unattended callers, new in 4.11.0: the `--network endpoint-only` mode (its proof passed on Docker Desktop for macOS and on hosted Ubuntu 24.04 runners; runs were tried on macOS only, see [SECURITY.md](skill/references/SECURITY.md)), `verdict` and `usage_summary` in results, the `--max-turns`, `--max-total-tokens` and `--agent-timeout-seconds` options, the lock holder in busy answers, run labels, `leftovers` and `cleanup --run`

Qualification applies only to the recorded image, model and configuration; see
[QUALIFICATION.md](skill/QUALIFICATION.md). Before upgrading, read the upgrade
notes [from 4.10.0](skill/CHANGELOG.md#upgrading-from-4100) and, for older
installs, [from 4.9.1](skill/CHANGELOG.md#upgrading-from-491),
[from 4.9.0](skill/CHANGELOG.md#upgrading-from-490) and
[from 4.5.0](skill/CHANGELOG.md#upgrading-from-450).

## What can you try?

| Goal | Starting point | What you get |
|---|---|---|
| Implement and review a small Python feature | [Slug helper specification](skill/examples/python-project/SPEC.md) and [Python plan](skill/assets/python-feature.plan.json) | An implementer, a read-only reviewer, and fresh protected acceptance checks; no third-party Python dependencies |
| Try the same workflow with JavaScript | [Node specification](skill/examples/node-project/SPEC.md) and [Node plan](skill/assets/node-cli.plan.json) | A normalization function checked with Node's built-in test runner; no npm install |
| Compare two prompts on fixed tasks | [Application baseline walkthrough](skill/examples/application-baseline/README.md) | Native ARM64 baseline/candidate trials, an independent external oracle, and JSON/Markdown comparisons including failures |
| Measure use of an explicitly supplied tool | [Fixture lookup walkthrough](skill/examples/integration-baseline/README.md) | Native ARM64 built-in retrieval versus the one supported fixture tool, with actual tool-use evidence and independent scoring |
| Add browser acceptance to your own app | [Browser plan template](skill/assets/browser-ui.plan.json) and [browser guide](skill/references/BROWSER.md) | A plan to adapt to your server, locked dependencies and real Chromium assertions |
| Exercise an authenticated API as distinct workers | [Application credential recipe](skill/references/APPLICATION-CREDENTIALS.md) | Per-stage credential delivery, redacted capture and sensitive cleanup; you supply the application, disposable identities and effects oracle |
| Run a typed authenticated application participant | [Reviewed application client](skill/references/APPLICATION-CLIENT.md) | Compiled API/UI grants, application keys held in an owned helper, automatic evidence, native call reserves and independent completion validation |

The Python and Node projects are runnable starter tasks. Browser and authenticated
API recipes require project-specific setup. The fixture integration is optional;
legacy application/coding baselines can use Pi's built-in tools.

The compiled `application-client` path uses a separate source/plan contract.
Declare exact participant identity, typed operations, artifacts, publication
receipts and all six budgets; `compile-application-plan` freezes the effective
prompt, schemas and runtime before `run --compiled-plan` dispatches it. Original
application credentials stay in the parent-owned helper. Each action is explicit;
the runner never retries a mutation or repairs a participant report. A settled
model and passing task score can still fail the independent completion gate.
See the [compiler, tools and experiment guide](skill/references/APPLICATION-CLIENT.md).
The [authenticated participant example](skill/examples/authenticated-application/README.md)
provides explicit API/browser plans, disposable personas and a key-free root oracle.
Offline protocol tests and existing coding/fixture qualification do not establish
native application-client/model qualification.
The application client and its native call budgets remain experimental with
partial native qualification. Authenticated browser workflows and the affected
runtime admission/cleanup scope remain unqualified; see the
[current qualification boundary](skill/QUALIFICATION.md).

The experimental legacy owner proof, added in 4.8.0, provides a versioned
cleanup and read-only reader contract with immutable sidecar publication. It
preserves failed history and requires genuine original custody. Only the
reviewed diagnostic-disposable producer is enabled; standard-workspace vectors
are synthetic interface checks. Real owner/SDK/integration qualification remains
pending. See [owner compatibility](skill/references/OWNER-CLEANUP-COMPATIBILITY.md).

## How a run works

1. You review a JSON plan: allowed tools, protected inputs, stages, checks and budgets.
2. The runner copies the subject into an isolated workspace and starts Pi stages
   sequentially against the exact selected model.
3. A separate check container tests the resulting files. Reviewer prose remains
   available for your inspection; it is not parsed into approval.
4. The runner retains traces, check output, the changed workspace and a result
   outside the subject project. You review the change with `diff` and bring it back
   with `apply`, which refuses when the project is no longer what the run copied.

CPU, RAM, process and time limits apply to children and image builds. The model
server has its own separate resource budget. Read the
[security contract](skill/references/SECURITY.md) before live execution.

## First run: the Python demo

With Docker and a model server running, one command does the steps below and stops at the
first one that needs you (see the
[one-command first run](skill/references/PROJECTS.md#one-command-first-run)); the steps
below do the same one at a time. `quickstart` takes the newest reviewed Pi release, 1.11.0,
which is not qualified yet (`--pi-version 1.5.2` takes the qualified one); the steps below
build the qualified 1.5.2:

```bash
python3 skill/scripts/pi_lab.py quickstart --base-url http://host.docker.internal:8000/v1
```

### 1. Get the code and inspect the plan

```bash
git clone https://github.com/Denissvgn/pi-agent-test-env.git
cd pi-agent-test-env
SKILL_DIR="$(pwd)/skill"
python3 "$SKILL_DIR/scripts/pi_lab.py" --help
python3 "$SKILL_DIR/scripts/pi_lab.py" validate-plan \
  --plan "$SKILL_DIR/assets/python-feature.plan.json"
```

These Python commands work offline with Python 3.12+; they do not start Docker or
contact a model. Read [SPEC.md](skill/examples/python-project/SPEC.md) and the
[plan](skill/assets/python-feature.plan.json). The task is to implement `slugify`
without changing the specification or tests.

For the live steps, you need shell access on macOS, Linux or WSL, a local Docker
daemon running Linux containers (Docker Engine 25.0 or later, not Podman), and a
reachable model endpoint that supports the required agent/tool calls. Builds also need Buildx and network access to
package registries. Native Windows Python is unsupported. No host Pi installation
or host Python packages are required.

### 2. Choose and confirm your model endpoint

What the server needs, recipes for common servers and what a first run costs: [MODEL-SERVERS.md](skill/references/MODEL-SERVERS.md).

Keep this shell and session ID for the walkthrough:

```bash
SESSION=$(python3 "$SKILL_DIR/scripts/pi_lab.py" env new-session)
python3 "$SKILL_DIR/scripts/pi_lab.py" env status --session "$SESSION"
```

On a fresh install, `no-environment` with exit 10 is expected. If saved settings
are shown as `needs-confirmation` (11), review them and, if you choose to reuse them,
run the following command and continue to step 3:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" env confirm --session "$SESSION"
```

For new or replacement settings, choose both routes to the same server. This
example uses Docker Desktop with a model server listening on port 8000; adjust
the URLs to your actual deployment:

```bash
HOST_BASE_URL='http://127.0.0.1:8000/v1'
CONTAINER_BASE_URL='http://host.docker.internal:8000/v1'
python3 "$SKILL_DIR/scripts/pi_lab.py" env discover --base-url "$HOST_BASE_URL"
```

`localhost` inside Docker is the child container. The host route is used for
discovery/health checks; the container route is used by Pi. `env save` refuses a
loopback address as the container route. On Linux, Docker knows
`host.docker.internal` only with `--host-gateway`: add it to `env save` below, and
every command that uses the saved settings applies it. A sibling
model container needs a shared network and a reachable host route. See
[endpoint routing](skill/references/PROJECTS.md).

If the server requires a key and none is already exported as `PI_API_KEY` or stored,
enter it in your own terminal, then repeat discovery:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" secrets set PI_API_KEY
```

Select an exact model ID from discovery. Replace the placeholder and use the
context actually loaded by your server; 32768 and 4096 below are example limits,
not detected capacity. The reply cap must be below the context window.

```bash
PI_MODEL='replace-with-an-exact-model-id-from-discovery'
python3 "$SKILL_DIR/scripts/pi_lab.py" env save --session "$SESSION" \
  --base-url "$CONTAINER_BASE_URL" --host-base-url "$HOST_BASE_URL" \
  --model "$PI_MODEL" --context-window 32768 --max-tokens 4096
```

You can leave out `--host-base-url` for `host.docker.internal`, and both limits when
the server reports the context of the model; the command prints what it chose and why.
For a keyless server, add `--no-auth` to `env save`. Saving verifies the model
listing and a small chat request, then confirms the settings for this session.
`ready` (0) means the environment can be reused; `broken` (12) needs repair before
continuing. Keys stay out of plans and chat. See the
[complete environment workflow](skill/SKILL.md#setup-once-environment-gate).

### 3. Prepare a native core image

The reviewed Pi releases are **0.87.1, 1.2.0, 1.5.2 and 1.11.0**. This walkthrough selects
[Pi 1.5.2](skill/references/PI-1.5.2.md), the release qualified for 4.11.0;
[Pi 1.11.0](skill/references/PI-1.11.0.md) is reviewed, not yet qualified, and
[Pi 1.2.0](skill/references/PI-1.2.0.md) and
[Pi 0.87.1](skill/references/PI-COMPATIBILITY.md) keep their reviewed contracts
but were deferred from this release's qualification. Select the exact release
explicitly and qualify it before execution.
The commands below select Apple Silicon's native `linux/arm64`. On an AMD64
host/daemon, replace it with native `linux/amd64` in the command below; native AMD64
remains unqualified; its core image is verified in CI with a scripted model. Live
qualification scope is recorded separately in [QUALIFICATION.md](skill/QUALIFICATION.md).

```bash
IMAGE='pi-agent-tests:core-1.5.2'
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image \
  --image "$IMAGE" --profile core --policy auto \
  --pi-version 1.5.2 --platform linux/arm64 \
  --resources "$SKILL_DIR/assets/resources/low-impact.json" \
  --receipt /tmp/pi-core-image.json
```

`auto` probes the selected image for compatibility and builds if needed. Use
`--policy reuse` for an existing trusted image when you want no build. Review its
provenance first: probing executes image programs. `--pi-version` pins a build;
it does not change a reused image. Confirm the receipt reports Pi 1.5.2 before
continuing this walkthrough. Architecture is checked before execution;
cross-architecture emulation requires explicit authorization.

The low-impact policy requests 1 CPU equivalent, 2 GiB RAM, 256 PIDs and one
advisory job, with no extra swap allowance. Requests are capped against Docker's
allocation. It also bounds the separate BuildKit container used for a build.
See [resource policy](skill/references/RESOURCES.md).

State the image, the resource policy and the session once, so that the commands below
need none of those options. The built-in image name is `pi-agent-tests:core-<newest reviewed Pi release>`; this
walkthrough builds 1.5.2, so it has to name `$IMAGE`, or the commands below would look for the image of the newest
release. The platform is the one of your Docker daemon. The image and the resource policy go into a defaults file
and the session into the environment:

```bash
printf '{"schema": 1, "image": "%s", "resources": "%s"}\n' "$IMAGE" "$SKILL_DIR/assets/resources/low-impact.json" > "$HOME/pi-lab-defaults.json"
export PI_LAB_CONFIG="$HOME/pi-lab-defaults.json"
export PI_LAB_SESSION="$SESSION"
python3 "$SKILL_DIR/scripts/pi_lab.py" defaults show
```

To keep these defaults for every session, save the file as `defaults.json` in the directory
of the saved environment (the directory of the path that `env path` prints) instead of naming
it with `PI_LAB_CONFIG`.

`defaults show` prints every default with the layer it comes from. The layers, from the
lowest: the built-in value, `defaults.json`, a `pi-lab.json` in the current directory (it
may set only `profile`, `resources` and `exclude`, because a project can be somebody else's),
the file named by `--config` or `PI_LAB_CONFIG`, the variables `PI_LAB_IMAGE`,
`PI_LAB_PLATFORM`, `PI_LAB_PROFILE`, `PI_LAB_RESOURCES`, `PI_LAB_HOST_GATEWAY`,
`PI_LAB_RESULTS_DIR`, `PI_LAB_NETWORK` and `PI_LAB_SESSION`, and last what you type,
which always wins. See
[Defaults from files and the environment](skill/references/SECURITY.md#defaults-from-files-and-the-environment).

### 4. Qualify tool use, then run the task

Run each command individually and continue only after it succeeds. Start with
the prerequisite diagnostic:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" doctor
```

Check container-to-model reachability:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" preflight
```

Make real model calls and verify paired read/write/bash tool use:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" smoke
```

Then run the implementer, read-only reviewer and independent unittest checks:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" run \
  --project "$SKILL_DIR/examples/python-project" \
  --plan "$SKILL_DIR/assets/python-feature.plan.json"
```

The original starter project stays unchanged.
The plan allows up to 20 minutes for implementation, 10 for review and 5 for checks;
actual duration depends on your model and environment.

### 5. Inspect the result

The command prints the run directory, normally under
`~/.local/state/pi-agent-test-env/runs/` (a state directory that still has the earlier name
`pi-agentic-development` keeps its runs in its own `runs/`; `doctor` shows which one is in use). Open `result.json`, the reviewer output,
`check-*/` logs, `changes.json` and the resulting `workspace/` copy. Inspect a
specific run from the terminal with:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" status --run /absolute/path/to/run
```

Show the change of the latest run as a diff, check what applying it would do, and
apply it to your project (here to a project of your own):

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" diff --project /absolute/path/project
python3 "$SKILL_DIR/scripts/pi_lab.py" apply --project /absolute/path/project --check
python3 "$SKILL_DIR/scripts/pi_lab.py" apply --project /absolute/path/project
```

`apply` writes into your project, which a run does not do unless you ask for
`--in-place`. It checks everything before it writes, never overwrites a file that the
run did not copy, and never runs Git. See
[Showing and applying a change](skill/references/EVALUATION-CONTRACT.md#showing-and-applying-a-change).

Each run keeps its `workspace/` and its logs, and removes its scoring copies once the checks
are done (`--keep-score-copies` keeps them). `runs list` shows the runs and their size;
`runs prune --keep N --older-than DAYS` lists the old ones and, with `--yes`, deletes them for
good. See [Listing, showing and pruning runs](skill/references/EVALUATION-CONTRACT.md#listing-showing-and-pruning-runs).

| Run outcome | Meaning |
|---|---|
| `PASS`, exit 0 | Clean autonomous invocation and mechanical plan acceptance |
| `FAIL`, `ASSISTED` or `RECOVERED`, exit 1 | Failed acceptance or execution with recorded intervention/recovery; inspect the evidence |
| `BLOCKED` or `INTERRUPTED`, exit 2 | An admission/environment failure or interrupted execution |

A passing check does not clear reviewer findings automatically. Fix findings and
review the isolated-copy diff before promoting changes. Offline validation and
maintainer tests do not measure live model quality; recorded qualification applies
only to its exact image, model and configuration.

For compiled application runs, inspect `application_completion` and
`native_tool_budgets` too. Missing report requirements, unavailable accounting or
uncertain helper/credential cleanup prevent a passing run. Reporting reserves
stop business actions before the call/deadline ceiling and do not reopen after an
assisted increase; publication must finish beforehand. Public summaries keep safe
statuses/counts while private evidence remains in the owned run.

## Next experiments

The fixed application and fixture walkthroughs run on native ARM64 and reuse your
trusted `"$IMAGE"`. Their configure scripts take the Pi release from the image
receipt; with the 1.5.2 core image above, the fixture walkthrough selects the
reviewed 1.5.2 lookup profile.

- **Node feature:** reuse the qualified core environment and substitute
  `examples/node-project` and `assets/node-cli.plan.json` in the run command.
- **Prompt comparison:** follow the [application baseline](skill/examples/application-baseline/README.md).
  Freeze source, oracle and budgets before collection; its main matrix includes
  eight primary cells and deliberate cutoff failures to show failure accounting.
  Experiment collection exit 0 means terminal collection, including failed trials;
  inspect the report for task success.
- **Two independent trials:** review the explicit [parallel-agent contract](skill/references/PARALLEL-AGENTS.md).
  It keeps workspaces separate and admits one cooperating model request; server
  capacity and native overlap need their own qualification. Serial remains default.
- **Your repository:** start with [project adaptation](skill/references/PROJECTS.md)
  and the [task brief](skill/assets/task-brief.example.md). Replace paths, setup,
  prompts and checks in a copied plan, validate it, then run on a snapshot.
- **Browser acceptance:** qualify a browser image with the
  [browser admission procedure](skill/references/BROWSER.md) before adapting the UI
  plan. Browser sandbox policy is an explicit choice; failed admission stops the run.
- **Unattended callers:** a program that calls the runner reads [driving the runner from a program](skill/references/AUTOMATION.md): the JSON documents, the exit codes, the verdict and what to do for each.

For repeated trials, recovery and comparison semantics, use
[EXPERIMENTS.md](skill/references/EXPERIMENTS.md). The
[full runner guide](skill/README.md) covers image recipes, resources and controls.

## Use it through your development agent

Direct CLI use needs no skill installation. To make the workflow discoverable to
a parent agent, install the complete `skill/` directory, including scripts,
runtime, assets, examples and references. Copying `SKILL.md` alone is insufficient.

From this checkout, the preserving installer links it into an existing project:

```bash
python3 skill/scripts/export_skill.py --output-dir /tmp/pi-agent-packages \
  --install codex --target-dir /path/to/project
```

Replace `codex` with `claude` or `antigravity` as appropriate. Existing installations
are preserved; the link follows this checkout, so keep it available. Add `--install-only`
and `--target-dir` to link without writing a manifest or archives; the checkout stays byte-identical, and
the `claude` harness also writes its command file into the target project. The target must be outside the checkout. For portable
archives, use the [release downloads](https://github.com/Denissvgn/pi-agent-test-env/releases)
and [installation guide](skill/references/HARNESSES.md) for staging, checksums and
discovery scope.

Example request to your parent agent after selecting the skill:

> Use pi-agent-test-env to try the bundled Python slug task. Confirm my model
> endpoint, qualify a native core image, run the protected plan on a snapshot,
> and show me the reviewer findings, independent checks and resulting diff.

For a project-specific task, describe the observable behavior, protected tests,
endpoint and finite budgets. The parent reviews the plan and evidence; Pi children
execute the declared stages. See [SKILL.md](skill/SKILL.md) for the full workflow.

## Develop this project

| Path | Purpose |
|---|---|
| `skill/` | Self-contained installable skill and executable resources |
| `tests/` | Maintainer regression suite; excluded from skill archives |
| `tools/` | Packaging checks and pinned offline standards validation |

[CONTRIBUTING.md](CONTRIBUTING.md) covers local tests, complete PR review and
reproducible release verification. The maintainer suite uses synthetic protocol
fixtures and local services; it does not require a model server or establish live
Pi performance.

The source distribution also includes an experimental, standard-library-only
[isolated owner-proof consumer](tools/qualification/application_owner_consumer.py)
and its [closed policy compiler](tools/qualification/application_owner_consumer_policy.py).
Distribute its three source files as a separately pinned consumer artifact;
they are not part of the installed skill. The caller must already trust its
consumer bootstrap and independently approve the exact policy digest, complete
provider inventory, interpreter identity and bounded typed read closure.
The fixed worker requires a genuinely read-only provider filesystem. Its
`origins` mode observes loaded provider modules/resources without historical
reads; `replay` validates only the approved exact subject under the original
existing lease. Neither mode authorizes CLI validation, credential helpers,
application dispatch or admission. Preserve one consumer's selected-state memory;
new handles in the same process cannot erase it. The Python audit guard constrains
reviewed code and is not a sandbox for a malicious provider. Synthetic Linux
qualification does not qualify an operational macOS deployment or real cleanup.

The installed skill includes an experimental [operation SDK](skill/references/OPERATION-SDK.md)
that runs fixed validation, redaction, credential and resource operations in a
fresh verified worker under an independently approved policy. Its only execution
profile is Linux ARM64 CPython 3.12.13; the CLI does not use it.

The SDK's pure [registration trace validator](skill/scripts/operation_sdk/secret_registration_contract.py)
checks bounded create-only observation models against independent expectations,
including partial writes, persistence, ambiguous descriptor closure and separate
receiver acceptance. It performs no filesystem operation. Passing a model does
not establish native observations, credential delivery or operational authority.

The SDK's experimental [create-only primitive](skill/scripts/operation_sdk/secret_registration_primitive.py)
provides explicit borrowed-FD mechanics behind its policy-gated
`secret_register_create_only_v1` operation. It requires an existing private
store, independent caller authority and coordination, and complete
call/FD/control budgets before lookup. Its fixed POSIX adapter retains
individual C-library returns, including interrupted close, without retries.
Fresh synthetic macOS and Linux checks do not qualify real credentials, crash
durability, IPC or a deployment, and the CLI has no registration command.

MIT licensed. This is an independent project, not an official Pi or Docker release.

## Indexed inference environments

Root can explicitly bind different credential sources, base URLs, models and
settings to uniform runs or individual implementation/review stages. The opt-in
catalog supports the reviewed Chat Completions API on Pi 0.87.1, 1.2.0, 1.5.2 and 1.11.0;
additional API protocols need their own adapter qualification. Original inference
keys stay in a bounded broker, with one global request slot, isolated worker
snapshots and scoped stage/recovery tokens.

Start with the [root workflow](skill/references/INFERENCE-ENVIRONMENTS.md) and
[executable examples](skill/examples/indexed-inference/README.md). For 4.11.0,
native indexed qualification passed on ARM64 for Pi 1.5.2 on 15 November 2026:
110 cell oracles, including 78 real-model positive cells and 32 scripted fault
oracles. The 11 November 2026 campaign for 4.10.0 covered the same matrix for
Pi 1.5.2 on earlier code, the 9 and 8 November 2026 campaigns for 4.9.1 and 4.9.0 covered the
same matrix for Pi 1.2.0 on earlier code, and the 15 October 2026 campaign for
4.5.0 covered Pi 0.87.1 and 1.2.0. The live profiles used two credential
references on the same backend and model; distinct-backend/model/API-protocol
acceptance remains unqualified. See
[the recorded scope and limits](skill/QUALIFICATION.md). Legacy saved
environments and experiment schemas 1/2 keep their existing behavior.
