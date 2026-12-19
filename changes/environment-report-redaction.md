kind: security

`env check`, `env status`, `env discover` and the other `env` commands, and the
failing and warning details of `doctor`, now hide the resolved inference key,
application keys and endpoint URLs when they print an error message. These
commands print their failure as a JSON report instead of through the BLOCKED and
INTERNAL lines, so a message that echoed a key or an endpoint URL reached the
terminal unchanged. Exit codes and the report fields are unchanged; an endpoint
URL in an error detail now reads `<REDACTED>`.
