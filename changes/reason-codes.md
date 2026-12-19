kind: changed
Every blocked run now records a stable reason code. `skill/scripts/reasons.py` is the
single list of codes, each with a one-line meaning, a default remedy and an attribution,
and `references/REASON-CODES.md` lists them, generated from it and checked by a test.
Every `LabError` the runner raises names a code from that list, so `infrastructure.reason`
in `result.json` (and `verdict.reason` of a blocked run) is a code such as `invalid-plan`,
`project-too-large`, `setup-failed`, `preflight-failed`, `image-platform-mismatch` or
`internal-error`, and never `LabError`. A failure without a remedy of its own carries the
default remedy of its code, in `infrastructure.remedy` and in the `Remedy:` line on stderr.
Codes that existed before keep their exact spelling. A test fails when a raise site uses a
code that is not listed and when a listed code is used nowhere.
