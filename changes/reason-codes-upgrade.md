kind: upgrade-note
Programs that read `infrastructure.reason` or `verdict.reason`, the attribution of a
blocked run, a `doctor` or `browser-check` reason, or the first line of a failure on
stderr must change as follows. The list comes from running the same failures and every
raise site against v4.11.0 and this release.

- Class names are gone from reasons. v4.11.0 recorded `LabError`, `ControlError`,
  `ValueError`, `OSError`, `RuntimeError`, `FileNotFoundError`, `UnicodeDecodeError`,
  `JSONDecodeError`, `SecretError`, `ExperimentError`, `BudgetError` and
  `ApplicationExecutionError` for errors without a code. Match on the codes in
  `references/REASON-CODES.md` instead. This release adds 43 codes; every code of v4.11.0
  keeps its spelling and its attribution. Records of earlier releases keep their class names
  and are read as before.
- Blocked runs that were `configuration` and are now `infrastructure`: a host command that
  fails (`command-failed`), a Docker engine that is not Linux (`docker-unavailable`), a daemon
  that is down or refuses access while the image is inspected (`docker-daemon-unavailable`,
  `docker-permission-denied`), a runtime helper that changed (`runtime-modified`), a budget
  whose accounting is unavailable (`accounting-unavailable`), and a state that the runner's own
  checks rule out (`internal-error`).
- Blocked runs that were `infrastructure` and are now `configuration`: a prompt file, a
  scorer asset or an agent profile that is missing or cannot be read (`invalid-plan`,
  `invalid-agent-profile`), `chromium-userns` with the core profile
  (`browser-policy-invalid`), an experiment definition that is not valid (`invalid-plan`),
  and every stage control command that the user got wrong: `invalid-stage-control`,
  `budget-update-refused`, `unsafe-workspace-patch`, `symlink-refused`, `invalid-project` and
  `path-inside-project` were recorded as `ControlError`. A fault of the stage controller is
  still `infrastructure` (`internal-error`, `accounting-unavailable`, `session-unusable`).
- `doctor --probe-image` reports the cause of a failed probe (`image-platform-mismatch`,
  `image-unsafe`, `image-incompatible`, `image-probe-failed`) where v4.11.0 said `image-missing`
  for every failure; a missing image is still `image-missing`. `browser-check` reports the
  same causes, `browser-policy-invalid` and `runtime-modified` (a damaged pinned browser
  policy) where v4.11.0 said `browser-admission-failed`; that code stays for what is not mapped.
- The first line of a failure on stderr was `BLOCKED: message` for an error without a code. It is now
  `BLOCKED [code]: message` followed by a `Remedy:` line. An exception that the runner does
  not map keeps its class: `BLOCKED [internal-error] (ValueError): message` with exit code 2
  for a `ValueError` or `OSError`, and `INTERNAL [ClassName]: message` with exit code 70 for
  any other class (a `RuntimeError` was exit code 2).
- `result.json` carries `infrastructure.remedy` for every blocked run (v4.11.0 only for some) and
  `infrastructure.error_class`, the class name alone, for an unexpected exception.
