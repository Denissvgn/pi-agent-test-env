kind: upgrade-note
Programs that read `infrastructure.reason` or `verdict.reason` no longer see class names
such as `LabError`, `UnicodeDecodeError` or `SecretError`: match on the codes in
`references/REASON-CODES.md` instead. A plan file that cannot be read, decoded or parsed
now blocks with `invalid-plan` (it was `UnicodeDecodeError`, `JSONDecodeError` or
`FileNotFoundError`), a `SecretError` is `secret-store-insecure` or `invalid-secret`, and an
unexpected exception is `internal-error` with its class name in `infrastructure.error_class`
(exit code 70 and the `INTERNAL [ClassName]` line are unchanged). Records of earlier
releases keep their class names and are read as before. A blocked run with
`docker-unavailable`, `command-failed`, `runtime-modified` or
`internal-error` is attributed to `infrastructure` rather than `configuration`, and a run
blocked by an undecodable plan, an unreadable endpoint file or a rejected secret, which
recorded a class name that counted as `infrastructure`, is now `configuration`. Every other
code that replaces `LabError` stays `configuration`, as before.
