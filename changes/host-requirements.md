kind: changed
A host or a plan that cannot work is refused right after the host check, before a container, an image request or a build starts:

- `run`, `smoke`, `preflight`, `ensure-image` and `browser-check` refuse a Docker Engine older than 25.0 with `docker-too-old`. An engine that reports no version, or one that names no release, is not refused: the command says so and goes on.
- A Podman engine, behind a `docker` shim or behind a Docker client, is refused with `unsupported-engine` instead of a misleading message about Linux containers.
- A run that uses a feature which only a native ARM64 Docker daemon offers (native tool budgets, a compiled application plan, the `chromium-userns` browser policy) is refused on another daemon with `feature-requires-arm64`. `validate-plan` does not ask Docker and warns about such a plan on stderr; its stdout and exit code are unchanged.
- `ensure-image` ends when Docker itself fails while a candidate is examined (too old, not supported, remote, not running, not accessible). It used to note the candidate as not acceptable and start a build. A candidate that is missing or unsuitable still leads to the next one and then to a build.
- On native Windows every command, also `--help`, prints one line that points to WSL 2 and exits with 2, instead of a traceback.

`doctor` has two new checks, `docker-version` and `platform-capabilities`. The second lists the features that the platform of the daemon offers; a missing one is a warning and does not block.
