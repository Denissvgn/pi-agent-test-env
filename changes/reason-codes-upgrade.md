kind: upgrade-note
Programs that read `infrastructure.reason` or `verdict.reason` no longer see the class name
`LabError`: match on the codes in `references/REASON-CODES.md` instead. A `LabError` that
carries no code is recorded as `internal-error`; other unexpected exceptions still record
their class name and exit with 70. A blocked run with `docker-unavailable`, `command-failed`,
`runtime-modified` or `internal-error` is now attributed to `infrastructure` rather than
`configuration`; every other code that replaces `LabError` stays `configuration`, as before.
