kind: security

The error `detail` of the `env` commands and every failing or warning row of
`doctor` now hide the resolved inference key, application keys and endpoint URLs.
These commands print a failure as a JSON report instead of through the BLOCKED
and INTERNAL lines, so a message that echoed a key or an endpoint URL reached the
terminal unchanged. `doctor` redacts all its failing and warning rows once, after
it has collected them, including the Docker and egress rows and text nested in a
row such as `observed`; the Docker, image-probe and egress details are redacted
before they are cut to 1000 characters, so a key across the cut leaves no
fragment. Exit codes and report fields are unchanged, and an endpoint URL in
such a detail reads `<REDACTED>`.

Limits: only keys the command has resolved are known to the redactor, passing
rows of `doctor` (which list the endpoint's host on purpose) are not redacted,
and a key that holds control or non-ASCII characters is not matched in the
escaped form Python prints in some HTTP header errors.
