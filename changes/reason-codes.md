kind: changed
Every blocked run now records a stable reason code. `skill/scripts/reasons.py` is the
single list of codes, each with a one-line meaning, a default remedy and an attribution,
and `references/REASON-CODES.md` lists them, generated from it and checked by a test.
`infrastructure.reason` in `result.json` (and `verdict.reason` of a blocked run) is
always a code from that list, whatever was raised: every `LabError` and `ControlError`
the runner raises names a code, and any other exception is mapped by its cause where it
is raised. A plan, prompt file, scorer asset or endpoint file that cannot be read or
decoded is `invalid-plan` or `invalid-endpoint`, a missing or malformed `--agent-profile`
is `invalid-agent-profile`, a missing image is `image-missing` and a Docker fault is
classified (`docker-daemon-unavailable`, `docker-permission-denied`, `docker-error`), a
browser policy that the profile cannot use is `browser-policy-invalid`, a failed or
timed-out image build is `image-build-failed`, a malformed `/models` answer is
`endpoint-error`, and ownership or budget accounting that is unavailable is
`accounting-unavailable`. Docker that has too little CPU or memory for the limits of a run, does not
report them or cannot enforce them is `docker-resources-unusable`, also when it cannot hold the limits
of a compiled plan. A path of the project that cannot be read is `project-unreadable` wherever the
runner meets it, and an option that a compiled plan forbids is `invalid-arguments`. An experiment
definition that is not valid, or a command that does not fit the prepared experiment, is
`invalid-experiment`, whose remedy names the experiment commands. A busy experiment and an experiment record that cannot be
trusted are `experiment-busy` and `experiment-state-unsafe`. Faults of the stage
controller are `internal-error` or `accounting-unavailable`, and only a command the user
got wrong keeps a user-command code such as `invalid-stage-control` or
`budget-update-refused`. What the runner did not expect is `internal-error`. A class name
is never recorded as a reason. For an unexpected exception the record also carries
`infrastructure.error_class`, the class name alone, and the terminal keeps the class:
`BLOCKED [internal-error] (ValueError): message` with exit code 2 for a `ValueError` or
`OSError`, `INTERNAL [ClassName]: message` with exit code 70 for any other class. A failure
without a remedy of its own carries the default remedy of its code, in
`infrastructure.remedy` and in the `Remedy:` line on stderr. Codes that existed before
keep their exact spelling, and the application client's bundle now holds `scripts/reasons.py`.
Tests fail when a raise site uses a code that is not listed, when a listed code is used
nowhere, when the code or attribution of a raise site of `pi_lab.py`, `egress.py`,
`stage_control.py`, `segments.py`, `application_dispatch.py`, `builder.py` or `experiments.py` changes without the table
of its causes being read again, when a module that the application client's bundle imports is
missing from it, and when any exception class the runner defines can put its name into a
reason. The remedy of `endpoint-unreachable` no longer says "Never mount the the network
socket"; its wording is now a sentence of its own.
