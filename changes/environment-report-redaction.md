kind: security

The error `detail` of the `env` commands and every failing or warning row of
`doctor` now hide the resolved inference key, application keys and endpoint URLs.
These commands print a failure as a JSON report instead of through the BLOCKED
and INTERNAL lines, so a message that echoed a key or an endpoint URL reached the
terminal unchanged. `doctor` redacts all its failing and warning rows once, after
it has collected them, including the Docker and egress rows and text nested in a
row, in lists as well as in fields, such as `observed`.

Docker's message is cut to 300 characters, and the image-probe and egress details
to 1000, only after the keys are hidden, so a key across a cut leaves no
fragment. `docker_info` also hides the keys the command already knows before it
cuts, for every command that calls it, and keeps the length of its message.
Exit codes and report fields are unchanged, and an endpoint URL in such a detail
reads `<REDACTED>`.

Limits: only keys the command has resolved are known to the redactor, passing
rows of `doctor` (which list the endpoint's host on purpose) are not redacted,
the 300 character excerpts of the egress proof's own Docker output are cut before
they are redacted, because no key is passed to those containers, and a key that holds
control or non-ASCII characters is not matched in the escaped form Python prints
in some HTTP header errors.
