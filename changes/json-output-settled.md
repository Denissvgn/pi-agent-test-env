kind: changed
`--format json` is settled for every command that has it, in all four endings (success, refusal, usage error, interrupt): one JSON document on stdout, or the one failure object on stderr that the command documents (REASON-CODES.md lists which).

- `--format` may be abbreviated as argparse allows (`--form json`, `--fo=json`); a usage error is then the one failure object, not usage text.
- The `remedy` of a usage error names the `--help` of the command that was typed. It no longer speaks of `--project` and `--plan` for every command.
- A usage error, in text and in json, never prints the value of an unknown argument, so a key that was pasted into one is not echoed. The message names an unknown option and counts the other arguments it does not show.
- A command that a signal stops (Ctrl-C, SIGTERM, SIGHUP, SIGQUIT) prints its document under `--format json` as well: `doctor`, `preflight`, `ensure-image`, `run`, `smoke` and `delegate` print theirs on stdout, with status `INTERRUPTED` and exit code 130. The failure object on stderr and the documents of `diff`, `apply` and `runs` carry the new reason `interrupted` where `reason` was null.
- A blocked `doctor` keeps its report as its one document and prints nothing on stderr; this is now documented.
- When `delegate` finds that the project changed during the run and applies nothing, the failure object on stderr (and the line in text) carries the status and the exit code that the process ends with, the run's, instead of `BLOCKED` and 2.
- `run --dry-run` lists under `not_checked` that a `${NAME}` template whose variable holds the key itself is refused only after the lease, when the key is read.
