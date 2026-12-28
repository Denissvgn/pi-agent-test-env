# Model servers, what a first run costs, and CI

What the runner needs from a model server, how four common servers are set up for it, which ceilings a first run
has, and what runs in CI. The runner does not install, start or change a model server.

## What the server has to offer

| The runner sends | The server has to answer |
|---|---|
| `GET BASE/models` | A JSON object with a `data` list that contains the exact model ID you selected. No other model is used instead. |
| `POST BASE/chat/completions`, not streamed, with a few tokens as the limit (`env save`, `quickstart`, `preflight`) | A reply with at least one entry in `choices` |
| `POST BASE/chat/completions` from Pi in a run, streamed and with tool definitions | Streamed replies in which a tool call is a structured `tool_calls` entry, not text |
| `GET /props` at the base URL without `/v1`, to read the context window | Nothing; a server without it works |

- `BASE` is the base URL: `http` or `https`, no credentials, query or fragment, and a path that ends in `/v1`.
  `env discover` and `env save` add `/v1` to a URL without a path; an endpoint file has to spell it out.
- The key is sent as `Authorization: Bearer KEY`. For a server without a key, `env save --no-auth` stores a dummy
  value, which is sent in the same header; the server has to ignore it.
- The runner's own requests follow no redirect and use no proxy: give the final address.
- `env save` and `preflight` test neither streaming nor tool calls. `smoke` does: a real agent has to read, write and
  run a command with the tools, and a separate container without a key checks the file it wrote.

## What is qualified

One configuration: the 4.12.0 release campaign ran Pi 1.12.0 on native `linux/arm64` with the model
`unsloth/Qwen4-35B-A3B-GGUF`; [QUALIFICATION.md](../QUALIFICATION.md) has its scope and limits. That does not carry
over to another model, server or configuration, nor to another Pi release. The
record names no server program, so none of the recipes below is qualified.

## From a container to the server

| Where the server runs | `--base-url` | Also |
|---|---|---|
| This machine, Docker Desktop | `http://host.docker.internal:PORT/v1` | The checks from the host go to `127.0.0.1` by themselves. |
| This machine, Docker Engine on Linux | `http://host.docker.internal:PORT/v1` | `--host-gateway`, and a server that listens on more than `127.0.0.1`; see below. |
| Another machine | `http://NAME:PORT/v1`, or `https` | |
| A container on a Docker network | [Separate host and child routes](PROJECTS.md#separate-host-discovery-and-child-serving-routes) | |

`localhost` and `127.0.0.1` inside a container are the container itself; `env save` refuses them as `--base-url`.

On Linux `host.docker.internal` is by default the address of Docker's default bridge
([dockerd](https://docs.docker.com/reference/cli/dockerd/), read 2026-12-22). Let the server listen on that address and
pass `--host-base-url http://BRIDGE_ADDRESS:PORT/v1`. This prints the address:

```bash
docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}'
```

**Listening on `0.0.0.0` offers the model to every network the machine is on, and without a key to everybody there.**
On Linux prefer the bridge address. If you need `0.0.0.0`, set a key where the server has one and close the port in the firewall.

## Recipes

Each option below comes from the server's official documentation, read on the date beside it. Options change between
versions: the documentation of your version wins. The values (`32768`, `my-model`, the ports) are examples. The commands
let the server listen on `127.0.0.1`. On Docker Desktop try that first: `preflight` shows whether a container reaches it.
On Linux use the bridge address in its place, here and in `env discover`.

Once, before the first server: say where the skill is (`SKILL_DIR`, the folder that holds `SKILL.md`), build the image,
make a session ID, and store the server's key at the hidden prompt of your own terminal. A server without a key needs no
`secrets set`:

```bash
export SKILL_DIR=/path/to/the/skill
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image --pi-version 1.12.0
export PI_LAB_SESSION=$(python3 "$SKILL_DIR/scripts/pi_lab.py" env new-session)
python3 "$SKILL_DIR/scripts/pi_lab.py" secrets set PI_API_KEY
```

After starting a server, in the same terminal, save it with the context window that you set there, then test it:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" env discover --base-url http://127.0.0.1:PORT/v1
python3 "$SKILL_DIR/scripts/pi_lab.py" env save --session "$PI_LAB_SESSION" --base-url http://host.docker.internal:PORT/v1 \
  --model MODEL_ID --context-window 32768 --max-tokens 10240 &&
python3 "$SKILL_DIR/scripts/pi_lab.py" preflight &&
python3 "$SKILL_DIR/scripts/pi_lab.py" smoke
```

`MODEL_ID` is one of the IDs that `env discover` prints. For a server without a key add `--no-auth` to `env save`; on Linux
add `--host-gateway` to it. A saved default image or `PI_LAB_IMAGE` wins over the image built here
([first run](PROJECTS.md#one-command-first-run)).

### llama.cpp server

Not qualified; `smoke` is the test.

```bash
llama-server -m model.gguf --alias my-model --jinja -c 32768 --parallel 1 --host 127.0.0.1 --port 9931
```

| For | Option | Source |
|---|---|---|
| Base URL | `--host` and `--port`; the defaults are `127.0.0.1` and `9931`, so `http://host.docker.internal:9931/v1` | [server README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), 2026-12-22 |
| Model ID | `-m` names the file and `--alias` the ID; without an alias the ID is the path of the file | [server README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), 2026-12-22 |
| Tool calls | `--jinja`, on by default; a model may need another template with `--chat-template-file` | [function calling](https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md) and [server README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), 2026-12-22 |
| Context window | `-c`; `--parallel` sets the number of slots, which can split it, so one slot keeps it whole | [server README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), 2026-12-22 |
| Key | None by default. `--api-key-file` or the variable `LLAMA_API_KEY` keeps it off the command line | [server README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), 2026-12-22 |

### vLLM

Not qualified; `smoke` is the test.

```bash
vllm serve MODEL --served-model-name my-model --enable-auto-tool-choice --tool-call-parser PARSER \
  --max-model-len 32768 --host 127.0.0.1 --port 8000
```

| For | Option | Source |
|---|---|---|
| Base URL | `--host` and `--port`; the port is `8000` by default, so `http://host.docker.internal:8000/v1`. The page names no default for `--host`: set it | [vllm serve](https://docs.vllm.ai/en/stable/cli/serve/), 2026-12-22 |
| Model ID | `--served-model-name`; without it the ID is the model argument | [vllm serve](https://docs.vllm.ai/en/stable/cli/serve/), 2026-12-22 |
| Tool calls | `--enable-auto-tool-choice` together with `--tool-call-parser`, off by default. The parser depends on the model, and some models also need `--chat-template`: the page lists them | [tool calling](https://docs.vllm.ai/en/stable/features/tool_calling/) and [vllm serve](https://docs.vllm.ai/en/stable/cli/serve/), 2026-12-22 |
| Context window | `--max-model-len`, prompt and output together; otherwise taken from the model's configuration | [vllm serve](https://docs.vllm.ai/en/stable/cli/serve/), 2026-12-22 |
| Key | `--api-key` or the variable `VLLM_API_KEY`. It protects only some paths, `/v1` among them; other paths, one of which also runs the model, stay open | [security](https://docs.vllm.ai/en/stable/usage/security/), 2026-12-22 |

### Ollama

Not qualified; `smoke` is the test.

```bash
OLLAMA_HOST=127.0.0.1:11434 OLLAMA_CONTEXT_LENGTH=64000 ollama serve
```

In a second terminal, while it runs, download a model and list the names:

```bash
ollama pull NAME
ollama ls
```

| For | Option | Source |
|---|---|---|
| Base URL | `OLLAMA_HOST`; the default is `127.0.0.1` port `11434`, so `http://host.docker.internal:11434/v1`. The same page says how to set a variable for the macOS app and for the Linux service | [FAQ](https://docs.ollama.com/faq), 2026-12-22 |
| Model to use | `ollama pull` downloads one and `ollama ls` lists the names; take `MODEL_ID` as `env discover` prints it | [CLI reference](https://docs.ollama.com/cli), 2026-12-23 |
| Tool calls | No server option is named; the page lists tools and streaming as supported on `/v1/chat/completions` | [OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility), 2026-12-22 |
| Context window | `OLLAMA_CONTEXT_LENGTH`. The default can be as small as 4k; the page advises at least 64000 for agents and coding tools. `ollama ps` shows the context of a loaded model | [context length](https://docs.ollama.com/context-length), 2026-12-22 |
| Context of one model | `PARAMETER num_ctx` in a Modelfile; a `/v1` request cannot set it | [OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility), 2026-12-22 |
| Key | The local server asks for none and ignores one: use `--no-auth`, and do not let it listen on a network you do not trust | [authentication](https://docs.ollama.com/api/authentication) and [OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility), 2026-12-22 |

A model whose name ends in `:cloud` runs in Ollama's cloud, also through the local server
([authentication](https://docs.ollama.com/api/authentication), 2026-12-22): prompts and project text then leave the machine.

### LM Studio

Not qualified; `smoke` is the test.

```bash
lms server start --port 1234 --bind 127.0.0.1
lms ls
lms load MODEL_KEY --context-length 32768 --identifier my-model
```

| For | Option | Source |
|---|---|---|
| Base URL | `--port`, otherwise the last port used, and `--bind`, `127.0.0.1` by default; here `http://host.docker.internal:1234/v1` | [lms server start](https://lmstudio.ai/docs/cli/serve/server-start), 2026-12-22 |
| Model to load | `lms ls` lists the downloaded models; `MODEL_KEY` is the key of the one to load, as listed there | [lms load](https://lmstudio.ai/docs/cli/local-models/load), 2026-12-23 |
| Model ID | `--identifier` | [lms load](https://lmstudio.ai/docs/cli/local-models/load), 2026-12-22 |
| Tool calls | No option is named. Every model gets some support; models with native support generally do better | [tool use](https://lmstudio.ai/docs/developer/openai-compat/tools), 2026-12-22 |
| Context window | `--context-length` | [lms load](https://lmstudio.ai/docs/cli/local-models/load), 2026-12-22 |
| Loaded or only listed | With just-in-time loading the list can name models that are downloaded and not loaded: load yours first, with its context | [list models](https://lmstudio.ai/docs/developer/openai-compat/models), 2026-12-22 |
| Key | None by default. Turn on Require Authentication in the server settings and create an API token | [authentication](https://lmstudio.ai/docs/developer/core/authentication), 2026-12-22 |

## What a first run costs

These are ceilings at which the runner stops, not expected values: how long a run takes and how many tokens it uses
depends on the model and the server, and no typical value has been measured.

| What | Ceiling or size | Source |
|---|---|---|
| Demo run, time of its stages | 35 minutes: implementer 20, reviewer 10, checks 5 | `timeout_seconds` in [python-feature.plan.json](../assets/python-feature.plan.json) |
| Demo run, tokens | 1,200,000: implementer 800,000, reviewer 400,000 | `max_total_tokens` in the same plan |
| `smoke` | 10 minutes and 10 turns for the agent | the built-in smoke plan in `scripts/pi_lab.py` |
| Image build, time | 40 minutes for the build step | `build.timeout_seconds` in [low-impact.json](../assets/resources/low-impact.json); without a policy file it is 30 minutes ([RESOURCES.md](RESOURCES.md)) |
| Image size, core | 1.17 GB (1,166,192,417 bytes) | local measurement, see below |
| Image size, browser | 2.16 GB (2,160,945,460 bytes) | local measurement, see below |
| Run directory, size on disk | 0.7 MiB (a blocked run) to 11.6 MiB (the demo run) | measured locally on one Mac |

- **Tokens** are the totals that the server reports for each reply, so the conversation so far counts again on every
  turn. The stage stops after the reply that passes the ceiling. A server that reports no usage leaves this ceiling
  without effect; the time and turn limits still hold.
- **Image sizes** were read with `docker image inspect` on 2026-12-22 from images built locally from the bundled
  Dockerfile for Pi 1.5.2 on `linux/arm64`. That daemon uses the containerd image store, which keeps the compressed
  layers beside the unpacked ones ([Docker](https://docs.docker.com/engine/storage/containerd/), read 2026-12-22), and
  the number is what `docker image ls` shows there as disk usage. The two images share layers, so together they take
  less than the sum. Nothing was measured for Pi 1.11.0, Pi 1.12.0 or AMD64.
- **Network of a build**: Docker Hub (`docker.io`) for the base image and BuildKit, the Debian package repositories that
  the base image names, `github.com` for `fd` and `release-assets.githubusercontent.com`, where GitHub sends that download
  ([domains](https://docs.github.com/en/actions/reference/runners/self-hosted-runners), read 2026-12-23), and the npm
  registry for Pi. A run needs only the model server, unless you allow the network for a setup or check stage.

### The smallest Docker allocation

2 CPUs and 4 GiB of memory give the low-impact policy all it asks for. Its requests are 1 CPU and 2 GiB, for a stage
and for a build, and its `host_budget` lets the runner use half of what the daemon reports
([low-impact.json](../assets/resources/low-impact.json), applied by `configure` in `scripts/resources.py`). This command
prints the two numbers that count, CPUs and bytes; 4 GiB is 4294967296:

```bash
docker info --format '{{.NCPU}} {{.MemTotal}}'
```

With less, the runner does not refuse: it lowers the limits to half of what is there, and a build or a test may then run
out of memory. It refuses only when half is below 0.1 CPU or 64 MiB. This follows from the policy and the code; no run
was tried on a small allocation. The model server is not part of it and needs its own memory.

## In CI

### Without a model

These four need Python 3.12 or later and contact no model server. `DEFINITION` is an experiment definition of your own
([EXPERIMENTS.md](EXPERIMENTS.md)); the base URL and the model only fill the template of the endpoint file.

```bash
export PI_BASE_URL=http://model.invalid:8000/v1 PI_MODEL=example-model
python3 "$SKILL_DIR/scripts/pi_lab.py" validate-plan --plan "$SKILL_DIR/assets/python-feature.plan.json"
python3 "$SKILL_DIR/scripts/pi_lab.py" run --dry-run --endpoint "$SKILL_DIR/assets/endpoint.example.json" \
  --project "$SKILL_DIR/examples/python-project" --plan "$SKILL_DIR/assets/python-feature.plan.json"
python3 "$SKILL_DIR/scripts/pi_lab.py" validate-experiment --definition "$DEFINITION" \
  --endpoint "$SKILL_DIR/assets/endpoint.example.json"
python3 "$SKILL_DIR/scripts/pi_lab.py" doctor --format json
```

The first three exit 0 when the input is valid and need no Docker. `doctor` prints its report and exits 2 while
something is missing, which on a runner without Docker, an image or a saved environment is the normal answer: read
`checks`, or let the step pass on exit 2. With a saved environment and its key, `doctor` asks the server for its models;
`--skip-network` prevents that.

### With a model server: a self-hosted runner

An example for GitHub Actions, on a runner that reaches the model server and has Docker and Python 3.12 or later. It
expects the skill and `pi-plan.json` in your repository.

```yaml
name: Pi agent
on:
  workflow_dispatch:
permissions:
  contents: read
concurrency:
  group: model-server
  cancel-in-progress: false
jobs:
  agent:
    runs-on: [self-hosted, linux, ARM64, model-server]
    timeout-minutes: 120
    env:
      SKILL_DIR: .agents/skills/pi-agent-test-env
      PI_LAB_IMAGE: pi-agent-tests:core-1.12.0
      PI_LAB_RESOURCES: .agents/skills/pi-agent-test-env/assets/resources/low-impact.json
      PI_BASE_URL: ${{ secrets.PI_BASE_URL }}
      PI_MODEL: ${{ vars.PI_MODEL }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - run: python3 "$SKILL_DIR/scripts/pi_lab.py" validate-plan --plan pi-plan.json
      - run: python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image --image "$PI_LAB_IMAGE" --policy auto --pi-version 1.12.0
      - name: Test the server, then run the plan
        env:
          PI_API_KEY: ${{ secrets.PI_API_KEY }}
        run: |
          set -eu
          endpoint="$SKILL_DIR/assets/endpoint.example.json"
          python3 "$SKILL_DIR/scripts/pi_lab.py" preflight --endpoint "$endpoint"
          python3 "$SKILL_DIR/scripts/pi_lab.py" smoke --endpoint "$endpoint"
          python3 "$SKILL_DIR/scripts/pi_lab.py" run --endpoint "$endpoint" --project . --plan pi-plan.json
```

- **Do not run it for pull requests from forks.** The job executes code of the checked-out branch on your machine, beside
  your model server and with its key. GitHub advises against self-hosted runners for public repositories for this reason
  ([secure use](https://docs.github.com/en/actions/reference/security/secure-use), read 2026-12-22). The example starts
  by hand only; keep `pull_request` and `pull_request_target` out of it.
- `model-server` in `runs-on` is a label that you give the runner. The endpoint file declares a context of 32768 tokens and
  replies of 4096: copy and change it when your server has less, and raise `max_tokens` to 10240 for a model that thinks
  before it answers ([why](TROUBLESHOOTING.md#a-reply-is-cut-at-the-reply-cap)). For a server on the runner's own machine add
  `--host-gateway` to the last three commands. `--endpoint` skips the confirmation of a saved environment, so whoever
  sets `PI_BASE_URL` decides where the project text goes.
- For a server without a key, set the secret to any value of at least eight characters.
- Store `PI_BASE_URL` without a slash at the end. GitHub redacts a secret where the log has exactly its value
  ([secure use](https://docs.github.com/en/actions/reference/security/secure-use), read 2026-12-23), and the runner
  drops that slash from the address, which the job log would then show.
- Each command ends with a non-zero exit code when it does not pass, which fails the job. The run directory stays on the
  runner and holds the endpoint address, prompts and replies: do not upload it as it is.
