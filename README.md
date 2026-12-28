# pi-agent-test-env

[![Version](https://img.shields.io/badge/version-4.12.0-blue)](skill/CHANGELOG.md)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](#requirements)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-compatible-7B61FF)](skill/SKILL.md)

Hand a small coding task to a model on your own server and get a checked change back.
The coding agent [Pi](https://github.com/earendil-works/pi) works on a copy of your project in a Docker
container, a test command of yours checks the result, and you decide whether to apply it.

## What it does

```mermaid
flowchart TB
  you["You, or your coding agent<br/>on your machine"]
  pi["Pi containers<br/>an agent changes the copy,<br/>another reviews it"]
  model["Model endpoint<br/>your model server"]
  check["Check container<br/>runs your test command, has no key"]
  runs["Run directory<br/>report, change, logs"]
  you -->|"copy and task"| pi
  pi <-->|"chat, tool calls"| model
  pi -->|"changed copy"| check
  check -->|"result"| runs
  runs -->|"diff, then apply"| you
```

The reviewer can only read. Your project stays as it is until you apply the change. The copy leaves out `.git`, dependency folders
and typical key files such as `.env` and `*.pem`, but this is [no secret scan](skill/references/PROJECTS.md#snapshots-git-and-secrets). Every container has CPU, memory and time limits; your model server is not limited by them.

Read the [security rules](skill/references/SECURITY.md) before the first run, above all [what the agent's container can reach](skill/references/SECURITY.md#credentials-and-network): by default it has normal network access and can read the model key.

## Requirements

- macOS, Linux or WSL 2 with Python 3.12 or later. You install neither Pi nor Python packages.
- Docker Engine 25.0 or later on the same machine. Docker Desktop contains an engine and has a version number of its own:
  `docker version` shows the engine under `Server`. If it is older, update Docker Desktop. [`doctor`](#troubleshooting) checks
  this and [Docker's filter for system calls](skill/references/SECURITY.md#seccomp-profile-of-the-containers) (seccomp).
- For the first image build: Docker Buildx and access to the package registries. The image takes about 1.2 GB.
- A model server with an OpenAI-compatible Chat Completions API and a model that can call tools. There are
  [recipes](skill/references/MODEL-SERVERS.md) for llama.cpp, vLLM, Ollama and LM Studio.

| Docker runs on | Support |
|---|---|
| ARM64, such as Apple Silicon | Tested with a real model on Pi 1.12.0 |
| AMD64 (Intel, AMD) | Tested in CI with a scripted model only |
| Windows without WSL 2, Podman, a remote Docker host | Refused |

## Quickstart

**1. Start your model server** with the model loaded, and note its port. On Linux it must listen on
[an address that containers reach](skill/references/MODEL-SERVERS.md#from-a-container-to-the-server).

**2. Run the demo.** Put the port of your server in place of `8000`:

```bash
git clone https://github.com/Denissvgn/pi-agent-test-env.git
cd pi-agent-test-env
python3 skill/scripts/pi_lab.py quickstart --base-url http://host.docker.internal:8000/v1
```

**Does your model think before it answers?** Run these two commands in place of the last line above. If you don't know, start
with the one command. `quickstart` alone saves a limit of 4,096 tokens per reply (less for a context window under 32,768),
and a reply that reaches it makes the run `FAIL`. First load the model with a context window of at least 32,768 tokens:

```bash
python3 skill/scripts/pi_lab.py env save --base-url http://host.docker.internal:8000/v1 --model MODEL_ID --max-tokens 10240 &&
python3 skill/scripts/pi_lab.py quickstart
```

`MODEL_ID` is a name that your server lists; `env discover --base-url http://127.0.0.1:8000/v1`, run with `pi_lab.py` like the
commands above, shows them. If your server needs a key, store it first with `secrets set PI_API_KEY`. To `env save`, add
`--host-gateway` on Linux, `--no-auth` without a key, and `--context-window` with the loaded size if it stops with
`context-unknown`. A reply over 10,240 tokens is still cut; the longest one that we measured had 9,740.

`host.docker.internal` is your machine, seen from a container. `quickstart` asks you to confirm the server and the model.
Then it gets the image, tests whether the model can use tools, and lets it write a small Python function. The steps with the
model can be silent for minutes: the tool test may take up to 10 minutes, the demo up to 35, and the first image build comes on top. A pass
ends like this (`...` marks what is left out):

```text
6/7 smoke: PASS, the checks passed
7/7 run: PASS, the checks passed
...
export PI_LAB_SESSION=pl-...
Run directory: /home/you/.local/state/pi-agent-test-env/runs/...
...
```

`quickstart` uses Pi 1.12.0, the qualified release: [what that means](#stability-and-support). If a step stops, for
example because the server needs a key, it prints a `Remedy:`. Do that and run the command again: it goes on with what is
already set up. If `smoke` or the demo ends with `FAIL`, go to [Troubleshooting](#troubleshooting) instead; it also has the other usual cases.

**3. Hand over a task of your own.** First run the `export` line that you just got. It tells the next commands that you
confirmed the server. Then name your project, the task and the command that tests the result:

```bash
python3 skill/scripts/pi_lab.py delegate --project /path/to/your/project \
  --task "Describe one small change" --check "python3 -m unittest discover -s tests"
```

The test command runs in the image, without network. The image has Python 3, Node.js 24, npm and Git, but not `pytest` or the
packages of your project. If you need more, [build a project image](skill/references/PROJECTS.md#a-project-image-on-an-admitted-image).
The run fails if the agent changes something in `tests/`, `test/` or `spec/`.

## Read the result

Each run has a run directory under `~/.local/state/pi-agent-test-env/runs/`, or under `PI_LAB_RESULTS_DIR` if you set it. These
commands take the latest run. `apply --check` writes nothing, and the last command asks before it changes your project:

```bash
python3 skill/scripts/pi_lab.py report
python3 skill/scripts/pi_lab.py diff --project /path/to/your/project
python3 skill/scripts/pi_lab.py apply --project /path/to/your/project --check
python3 skill/scripts/pi_lab.py apply --project /path/to/your/project
```

| Outcome | Exit code | Meaning |
|---|---|---|
| `PASS` | 0 | The agents finished on their own and your test command passed |
| `FAIL`, `ASSISTED`, `RECOVERED` | 1 | The test or an agent failed; or someone stepped into the run (`ASSISTED`), or an agent went on after an interruption or a failed attempt (`RECOVERED`) |
| `BLOCKED`, `INTERRUPTED` | 2 | The run could not start, or it was stopped |

`PASS` is not an approval. Read the diff, and the reviewer's findings in `agent-2-reviewer/final.txt` of the run directory. `apply` refuses, among [other cases](skill/references/EVALUATION-CONTRACT.md#showing-and-applying-a-change), when the run did not pass or the project changed since the run.
The exit codes 3, 10, 11 and 12 say that the key or the server is not set up or not confirmed.

## Troubleshooting

`doctor` checks Python, Docker, the image, the saved server and the key. For each problem it names a remedy:

```bash
python3 skill/scripts/pi_lab.py doctor
```

| What you see | What to do |
|---|---|
| `docker-cli-missing`, `docker-daemon-unavailable`, `docker-too-old` | Install, start or update Docker; Docker Desktop brings its engine with it. `docker-unavailable` means that Docker is not set to Linux containers. |
| `missing-secret`, exit code 3 | Store the key with the command in the `Remedy:` line (it ends with `secrets set PI_API_KEY`); the input is hidden. For a server without a key, add `--no-auth` to `quickstart`. |
| `endpoint-unreachable`, `base-url-loopback` | Use `host.docker.internal`, not `localhost`. On Linux the server must also listen on [an address that containers reach](skill/references/MODEL-SERVERS.md#from-a-container-to-the-server). `doctor` asks from your machine only; `preflight` asks from a container. |
| `model-not-found`, `context-unknown`, or several models are listed | Name one of the listed models with `--model`. If the server does not tell its context size, [save it yourself](skill/references/TROUBLESHOOTING.md#context-window-too-small), then run `quickstart` without options. |
| `missing-session`, `environment-needs-session` (exit code 2), `environment-needs-confirmation` (11 from `delegate` and `quickstart`, else 2) | This terminal does not know that you confirmed the server. Run the `export` line again. If you have none, because the quickstart did not pass, run `quickstart` without options: it asks you again, and prints the line when it passes. |
| `stage ... ended the run (completed)`, even with `the checks passed` | Probably a cut reply. `grep '"length"' RUN/result.json` shows it (`RUN` is the folder in the `Remedy:` line). Then [save a larger reply cap](skill/references/TROUBLESHOOTING.md#a-reply-is-cut-at-the-reply-cap). If it finds nothing, see the next row. |
| `FAIL` in `smoke`, the demo or your task | If the model made no proper tool calls in `smoke`, turn them on in the server or take [another model](skill/references/TROUBLESHOOTING.md#the-model-makes-no-tool-calls). If the check of the demo or your task failed, read the logs in `check-1-acceptance/` of the run directory. |

All codes: [Troubleshooting guide](skill/references/TROUBLESHOOTING.md).

## What next

| Goal | Start here |
|---|---|
| Do the quickstart one step at a time, with your own limits | [First run, step by step](skill/references/PROJECTS.md#the-first-run-one-step-at-a-time) |
| Try a JavaScript task | [Specification](skill/examples/node-project/SPEC.md) and [plan](skill/assets/node-cli.plan.json): `quickstart` with `--project skill/examples/node-project --plan skill/assets/node-cli.plan.json` |
| Write your own plan: stages, prompts, checks, budgets | [Projects](skill/references/PROJECTS.md#generating-a-plan) and a [task brief](skill/assets/task-brief.example.md) |
| Compare two prompts on fixed tasks (ARM64) | [Application baseline](skill/examples/application-baseline/README.md) and [experiments](skill/references/EXPERIMENTS.md) |
| Measure whether an extra tool helps (ARM64) | [Fixture lookup](skill/examples/integration-baseline/README.md) |
| Test a web page in a real browser | [Browser guide](skill/references/BROWSER.md) and [plan template](skill/assets/browser-ui.plan.json) |
| Test an application that needs a login | [Application credentials](skill/references/APPLICATION-CREDENTIALS.md) |
| Use another server or model for each stage | [Named environments](skill/references/INFERENCE-ENVIRONMENTS.md) and a [profile example](skill/assets/inference-profile.example.json) |
| Describe a server in a file instead of saving it | [Endpoint example](skill/assets/endpoint.example.json) for `--endpoint` |
| Run two trials at the same time | [Parallel trials](skill/references/PARALLEL-AGENTS.md) |
| Call the tool from a program or in CI | [Automation](skill/references/AUTOMATION.md) and [CI example](skill/references/MODEL-SERVERS.md#in-ci) |
| Change CPU, memory and time limits | [Resources](skill/references/RESOURCES.md) and the [full guide](skill/README.md) |

## Use it as an agent skill

Your development agent, for example Claude Code or Codex, can do all this for you. Install the skill into the project where you
work with that agent:

```bash
python3 skill/scripts/export_skill.py --install claude --install-only --target-dir /path/to/your/project
```

For another agent, write `codex` or `antigravity` in place of `claude`. The command makes a link to this clone, so keep the
clone; for Claude it also adds a command file. It replaces nothing that is already there. For an installation without the clone, take an archive from the
[releases](https://github.com/Denissvgn/pi-agent-test-env/releases) and follow the [installation guide](skill/references/HARNESSES.md);
always copy the whole folder, because `SKILL.md` does not work alone. Then ask your agent, for example:

> Use pi-agent-test-env to try the bundled Python task. Ask me which model server to use, and show me the test result,
> the reviewer's findings and the diff.

The agent follows [SKILL.md](skill/SKILL.md), which also says what it must ask you first.

## Stability and support

Version 4.12.0 is a stable release.

| What | Status |
|---|---|
| Serial and parallel runs, indexed runs (with named environments), saved and explicit endpoints, frozen experiments (fixed inputs, repeated trials), fixture lookup (the example of an extra tool), application credentials, sandboxed browser tasks | Stable |
| Pi 1.12.0, on ARM64 | Qualified: the release qualified for 4.12.0; it is the default |
| One transient retry, registry inspection, recovery and compaction | Stable as far as the campaign exercised them |
| The other new commands and options, such as `quickstart`, `delegate`, `diff` and `apply` | Not part of the qualified scope: offline tests only |
| Earlier Pi releases (1.11.0, 1.5.2, 1.2.0, 0.87.1), and AMD64 | Not qualified for 4.12.0; you can still use them |
| Some newer and special features | Experimental, not qualified: [the list](skill/references/EXPERIMENTAL.md) |

Qualification holds only for the image, model and configuration in the [record](skill/QUALIFICATION.md). See also the
[support policy](skill/references/SUPPORT.md) and the [upgrade notes](skill/CHANGELOG.md#upgrading-from-4110).

## Glossary

- **Check**: the command that tests the result in a fresh container, after the agents have finished.
- **Endpoint**: the address of the model server with the model, its limits and the name of the key.
- **Image**: the Docker image with Pi and the tools for the agent and the check.
- **Parent agent**: your own development agent, when it uses this tool for you.
- **Plan**: a JSON file with the stages, prompts, checks and limits of a run. `delegate` writes it for you.
- **Qualified**: a recorded test campaign ran this Pi release with a real model and passed.
- **Reviewed**: the interface of this Pi release was compared with what the tool expects.
- **Session**: the ID in `PI_LAB_SESSION` under which you confirmed a model server.
- **Smoke**: a short test of whether the model can read, write and run a command with the tools.
- **Snapshot**: the copy of your project that a run works on.

More terms: [Glossary](skill/references/GLOSSARY.md).

## Cleanup and uninstall

Runs stay on disk until you delete them. The first command lists what can go, the second deletes it for good:

```bash
python3 skill/scripts/pi_lab.py runs prune --keep 5
python3 skill/scripts/pi_lab.py runs prune --keep 5 --yes
```

Runs are in `~/.local/state` (`XDG_STATE_HOME` is not used), settings and keys in `~/.config`, images in Docker. To remove more, follow the [cleanup guide](skill/references/CLEANUP.md); it also names what must stay.

## Contributing, security and licence

[CONTRIBUTING.md](CONTRIBUTING.md) has the tests, the review rules and the layout of the repository. Report a vulnerability as
[SECURITY.md](SECURITY.md) describes, and put no details of it into a public issue. [MIT licence](LICENSE). This is an independent project, not an
official release of Pi or Docker.
