kind: upgrade-note
Check the Docker Engine before you upgrade: `docker version` shows its version under Server. Version 25.0 or later is required, and an older engine is now refused with reason `docker-too-old` (exit code 2), also where runs with it worked before. Upgrade Docker Engine or Docker Desktop. An engine whose version cannot be read is admitted with a message.

Programs that read reasons may have to change:

- `--browser-sandbox-policy chromium-userns` on a daemon that is not native ARM64 is blocked with `feature-requires-arm64`; it was `browser-policy-invalid`. On an ARM64 daemon a combination that the policy excludes (the core profile, `--allow-browser-no-sandbox`) is still `browser-policy-invalid`.
- A plan with a native tool budget on such a daemon is blocked in the phase `host` with `feature-requires-arm64`, before any stage; the refusal came at the agent stage, after the image probe, setup and preflight had run. An indexed run with such a plan gets the same reason; it was `selection-conflict`.
- `ensure-image` reports the failure of Docker itself, such as `docker-daemon-unavailable`, where it reported the build that it started, or `image-missing` with `--policy reuse`.
- The `docker` check of `doctor` fails with `unsupported-engine` for Podman, and its report has two more checks, `docker-version` and `platform-capabilities`.
