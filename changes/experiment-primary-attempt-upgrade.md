kind: upgrade-note
Two rules of experiments changed:

- The primary result of a trial is its first attempt that was not blocked before its agent started, no longer always its first attempt. A trial that a server outage blocked can be retried without lowering `primary_success_planned`. An `experiment-report` on an older experiment with such a retry can show other numbers than before; `blocked_attempts_replaced` counts these trials.
- A serial `experiment-run` or `experiment-resume` pauses when a trial is blocked before its agent started with `endpoint-unreachable`, `endpoint-error` or `host-admission-busy`, also with `on_failure: continue`. It returns status `blocked`, `paused_by` and exit code 2, where it used to go through the remaining trials and return 0. Continue with `experiment-resume`; add `--retry-trial` with the blocked trial, which needs `max_attempts` above 1.
