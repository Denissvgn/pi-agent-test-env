# Support policy

What the project supports, on which platform, for which Pi release, with which host Python and Docker. [QUALIFICATION.md](../QUALIFICATION.md) holds the evidence; [EXPERIMENTAL.md](EXPERIMENTAL.md) lists the features that are not part of the stable scope.

## Platforms

The platform is the one of the Docker daemon, not the one `--platform` selects: an emulated container does not count.

| Tier | Platform | What it means |
|---|---|---|
| Qualified with a real model | Native ARM64 (`linux/arm64`) | The release campaign ran the stable scope here with Pi 1.12.0. |
| Verified in CI with a scripted model | Native AMD64 (`linux/amd64`), core profile | Pi, its image and the runner are shown to work together, against a scripted model. It says nothing about a real model and is not a qualification. |
| Not supported | Native Windows, remote Docker daemons, a root host user, Podman | Refused at the start; see below. |

The AMD64 check runs weekly, on request, and on a pull request that changes files under `skill/docker` or `skill/runtime`, or in `.github/workflows/amd64-smoke.yml`, `tools/ci/scripted_smoke.py` or `tools/qualification/service.py`. It builds the core image and runs one scripted pass and one wrong tool sequence. The browser profile and the `fd` build are not covered on AMD64. The Linux container checks also run on an AMD64 runner in CI; that job does not block a merge.

### Not supported

| Not supported | What happens | Reason code |
|---|---|---|
| Native Windows | Refused; run the command inside WSL 2 | `platform-unsupported` |
| A remote Docker daemon (`ssh://`, `tcp://`, `http://`, `https://`) | Refused: bind sources must exist on the daemon host | `docker-remote` |
| A root host user | Refused unless a non-zero `--uid` is given | `root-user-refused` |
| Podman, also behind a `docker` shim | Refused | `unsupported-engine` |
| A container platform other than `linux/arm64` and `linux/amd64` | Refused | `platform-unsupported` |

### Features that need native ARM64

A daemon that is not native `linux/arm64` refuses these with `feature-requires-arm64`, before any container starts:

- native tool budgets (max_tool_calls)
- a compiled application plan
- native tool budgets with indexed inference
- the chromium-userns browser sandbox policy

The Operation SDK and the owner-cleanup helpers are experimental and have their own platform limits, which
[EXPERIMENTAL.md](EXPERIMENTAL.md) states. They are not in this list.

## Pi releases

The newest reviewed Pi release is 1.12.0. The one release that is qualified is 1.12.0. The built-in image name and `quickstart` follow the newest reviewed release.

`quickstart` takes the newest reviewed release by itself. To stay on the qualified release after a later review, name it:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" quickstart --base-url http://host.docker.internal:8000/v1 --pi-version 1.12.0
```

It uses and saves the image `pi-agent-tests:core-1.12.0`, so `run` and `delegate` take it, and says so when that replaces another saved default. Without `--pi-version` it takes the newest release, also after a run with it. To get only the image:

```bash
python3 "$SKILL_DIR/scripts/pi_lab.py" ensure-image --pi-version 1.12.0 --image pi-agent-tests:core-1.12.0
export PI_LAB_IMAGE=pi-agent-tests:core-1.12.0
```

The variable makes `doctor`, `preflight`, `smoke`, `run` and `delegate` in that shell use the image, above every saved default. `ensure-image --pi-version RELEASE` uses the image name you pass with `--image`. If you omit `--image`, it uses the configured default, including a custom name such as `localhost:5000/pi-agent-tests:core-1.12.0` saved in `defaults.json` or supplied by `PI_LAB_IMAGE`. With no configured name, or when that name is a built-in `pi-agent-tests:core-*` or `pi-agent-tests:browser-*` name for a different Pi release, it selects `pi-agent-tests:core-RELEASE` and leaves any saved setting in place.

Earlier reviewed releases (0.87.1, 1.2.0, 1.5.2 and 1.11.0) stay selectable with their reviewed contracts. 1.5.2 was qualified with 4.11.0 and is not qualified again for 4.12.0, 0.87.1 and 1.2.0 are not qualified again, no campaign ran on 1.11.0, and no removal is scheduled. A release that has no reviewed contract is refused; nothing is substituted for it. The contracts are in [PI-COMPATIBILITY.md](PI-COMPATIBILITY.md), [PI-1.2.0.md](PI-1.2.0.md), [PI-1.5.2.md](PI-1.5.2.md), [PI-1.11.0.md](PI-1.11.0.md) and [PI-1.12.0.md](PI-1.12.0.md).

## Host requirements

- Python 3.12 or later. `doctor` fails on an older interpreter (`python-version`). CI runs Python 3.14 only. Python 3.12 and 3.13 are supported but not run in CI; versions after 3.14 are accepted but not tested.
- Docker Engine 25.0 or later. An older engine is refused (`docker-too-old`); `doctor` reports the version.
- macOS, Linux, or WSL 2 on Windows. The host lock needs a POSIX system.
