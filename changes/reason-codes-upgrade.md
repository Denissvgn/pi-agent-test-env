kind: upgrade-note
Programs that read `infrastructure.reason`, `verdict.reason` or the attribution of a blocked run,
a `doctor` or `browser-check` reason, or the failure lines on stderr may have to change. Every row
and sentence below comes from running the same failure with v4.11.0 and with this release.

- A reason is always a code from `references/REASON-CODES.md`, never a class name. v4.11.0 recorded
  the class of an error that had no code: `LabError`, `ControlError`, `ValueError`,
  `FileNotFoundError`, `PermissionError`, `IsADirectoryError`, `UnicodeDecodeError`,
  `JSONDecodeError`, `KeyError`, `ScorerError`, `ProfileError`, `PreparationError`, `BudgetError` or
  `ApplicationExecutionError`. Replace each of these names in your scripts with the codes below. This
  release adds new codes; every code of v4.11.0 keeps its spelling and its attribution, and records
  of earlier releases are read as before.
- These blocked runs were `infrastructure` and are now `configuration`: the caller has to change
  something.

  | What is wrong | Reason in v4.11.0 | Reason now |
  |---|---|---|
  | Endpoint file missing, a directory, unreadable, or not UTF-8 | `FileNotFoundError`, `IsADirectoryError`, `PermissionError`, `UnicodeDecodeError` | `invalid-endpoint` |
  | Prompt file missing, a directory, unreadable, not UTF-8, or a path with a NUL | `FileNotFoundError`, `IsADirectoryError`, `PermissionError`, `UnicodeDecodeError`, `ValueError` | `invalid-plan` |
  | Scorer asset missing | `FileNotFoundError` | `invalid-plan` |
  | Plan file missing or not UTF-8, only for a program that calls `run_suite` itself | `FileNotFoundError`, `UnicodeDecodeError` | `invalid-plan` |
  | Compiled plan missing or changed, or an output it declares exists in the project | `PreparationError`, `ValueError` | `invalid-plan` |
  | `--compiled-plan` without `--project`, or with `--plan`, `--endpoint`, `--in-place` or `--memory` | `ValueError` | `invalid-arguments` |
  | Image that is not the one of the compiled plan | `ValueError` | `image-missing` |
  | Compiled plan with a project directory that is missing | `ValueError` | `invalid-project` |
  | Compiled plan with a project that holds a symbolic link | `ValueError` | `application-credentials` |
  | `--agent-profile` file missing | `FileNotFoundError` | `invalid-agent-profile` |
  | `--environment` file missing | `FileNotFoundError` | `invalid-environment-file` |
  | `chromium-userns` with the core profile | `ValueError` | `browser-policy-invalid` |
  | File or directory of the project that cannot be read | `PermissionError`, `ValueError` with a compiled plan | `project-unreadable` |

- These blocked runs were `configuration` and are now `infrastructure`: the host has to be repaired.
  All of them were `LabError`.

  | What is wrong | Reason now |
  |---|---|
  | Docker runs Windows containers | `docker-unavailable` |
  | Docker stops, refuses access or fails in another way while the image is inspected | `docker-daemon-unavailable`, `docker-permission-denied`, `docker-error` |
  | A host command fails, such as `docker context show` | `command-failed` |
  | A runtime helper of the run changed | `runtime-modified` |

- These blocked runs keep their attribution and get a code for a name. `configuration`: `LabError`
  became the code of its cause: `invalid-plan`, `invalid-endpoint`, `invalid-environment-file`,
  `invalid-arguments`, `path-inside-project`, `path-unsupported`, `root-user-refused`, `image-missing`,
  `image-platform-mismatch`, `image-unsafe`, `image-probe-failed`, `project-missing`,
  `project-too-large`, `network-not-allowed`, `isolation-probe-failed` or `browser-probe-failed`; a file
  that is not valid JSON (`JSONDecodeError`) is `invalid-endpoint`, `invalid-agent-profile` or
  `invalid-environment-file`; `ScorerError` is `invalid-plan` and `ProfileError` is
  `invalid-agent-profile`. `infrastructure`: Docker with too little memory, without a CPU count or
  without support for memory or swap limits, and a host too small for a compiled plan (`ValueError`)
  are `docker-resources-unusable`; a damaged browser policy file (`ValueError`) is `runtime-modified`.
- Budget accounting that is unavailable was and is `infrastructure`: `ControlError`, `BudgetError` and
  `ApplicationExecutionError` became `accounting-unavailable`. `extend-budget` prints that code too.
- A stored endpoint key that is rejected, because it is empty or holds white space, is `invalid-secret`
  instead of `secret-store-insecure`; both are `configuration`. A store with unsafe permissions is still
  `secret-store-insecure`.
- `setup_failed` and a failed endpoint preflight keep their outcome, attribution and `verdict.reason`.
  Only `infrastructure.reason` changed, from `LabError` to `setup-failed` and `preflight-failed`.
- An image whose TypeBox or pi-schema package is not the reviewed version, or whose probe does not
  report them, was accepted and now blocks the run with `image-incompatible` (`configuration`). The
  `image-probe` row of `doctor`, which was `ok`, fails with the same code.
- `run` printed no `BLOCKED` line on stderr for a blocked run that has a `result.json`. It now prints
  `BLOCKED [code] phase=image: message` and a `Remedy:` line, and every such record carries
  `infrastructure.remedy` (before, only some did).
- A plan file that `run` cannot read stops it before a run directory exists, as before. There, and in
  the other commands (`validate-plan`, `preflight`, `ensure-image`, `status`, and the stage and
  experiment commands), the line `BLOCKED: message` (for text that is not UTF-8,
  `BLOCKED [invalid start byte]: message`) became `BLOCKED [code]: message` with a `Remedy:` line. These
  commands record no attribution. The stage commands use `steering-refused`, `budget-update-refused`,
  `invalid-arguments` and `run-not-found` where they named no code; `invalid-stage-control` and `unsafe-workspace-patch` are as before. The experiment commands use
  `invalid-experiment`, `experiment-busy`, `experiment-state-unsafe` and the codes above, and
  `ensure-image` uses `invalid-build-input` for a build request that is not valid.
- What the runner does not map is `internal-error` (`infrastructure`), with the class name alone in
  `infrastructure.error_class`. An unmapped `ValueError` or `OSError` keeps exit code 2 and prints
  `BLOCKED [internal-error] (ValueError): message`, in a run with `phase=` before the class. Any other
  class prints `INTERNAL [KeyError]: message` and exits with 70; v4.11.0 recorded the class and exited
  with 2 in a run, and ended other commands with a traceback and exit code 1.
- The `image-probe` row of `doctor --probe-image` names the cause where v4.11.0 said `image-missing` for
  every failure without a code: `image-platform-mismatch`, `image-unsafe`, `image-probe-failed`,
  `docker-unavailable`, `docker-daemon-unavailable` or `command-failed`. A missing image is still
  `image-missing`, and failures that had a code, such as `unsupported-pi-release` and `docker-remote`,
  keep it. Docker with too little memory is a row too (`docker-resources-unusable`); v4.11.0 printed no
  report then.
- `browser-check` names the cause where v4.11.0 said `browser-admission-failed`: `image-missing`,
  `image-platform-mismatch`, `image-unsafe`, `image-probe-failed`,
  `docker-daemon-unavailable`, `invalid-environment-file`, and `runtime-modified` for a damaged browser
  policy file. `browser-admission-failed` stays for a browser stage that fails.
