kind: changed
Every blocked run now records a stable reason code. `skill/scripts/reasons.py` is the
single list of codes, each with a one-line meaning, a default remedy and an attribution,
and `references/REASON-CODES.md` lists them, generated from it and checked by a test.
`infrastructure.reason` in `result.json` (and `verdict.reason` of a blocked run) is
always a code from that list, whatever was raised: every `LabError` the runner raises
names a code, and any other exception is mapped by its cause. An unreadable or undecodable
plan is `invalid-plan`, an unreadable endpoint file is `invalid-endpoint`, a rejected secret
is `invalid-secret` or `secret-store-insecure`, a malformed `/models` answer is
`endpoint-error`, and what the runner did not expect is `internal-error`. A class name is
never recorded as a reason. For an `internal-error` the record also carries
`infrastructure.error_class`, the class name alone, and the terminal line stays
`INTERNAL [ClassName]`. A failure without a remedy of its own carries the default remedy of
its code, in `infrastructure.remedy` and in the `Remedy:` line on stderr. Codes that existed
before keep their exact spelling. A test fails when a raise site uses a code that is not
listed, when a listed code is used nowhere, and when any exception class the runner defines
can put its name into a reason. The remedy of `endpoint-unreachable` no longer says
"Never mount the the network socket"; its wording is now a sentence of its own.
