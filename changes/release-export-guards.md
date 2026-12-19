kind: changed

`tools/build_release.py` now refuses, before packaging, an export that leaves out a validator input listed in `tools/validation/toolchain.lock.json` and names the missing input. In a Git checkout it also refuses a build in which a tracked file under a local-only root (`plans`, `reports`, `development`, `dist`, `tools/release-hardening`, `.agents`, `.codex`) is not excluded by the export policy.
