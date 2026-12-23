kind: fixed
The verdict of a run no longer blames the model for a stage that `steer --interrupt` stopped, and
`run`, `smoke` and `preflight` give the same reason for the same failed endpoint preflight.
`preflight --format json` prints the failure object on stderr when its test container fails.
`validate-experiment` and `experiment-prepare` without `--endpoint` and without a saved environment
say `environment-no-environment` instead of `internal-error`, and `validate-experiment` has
`--format json`.
