kind: upgrade-note
`steer` and `extend-budget` now report `run-not-found` and exit 2 when
`--run` or `--results-dir` is empty, the selected path is missing, or the
results directory contains no run to select. They report
`invalid-stage-control` and exit 2 when the intervention history is malformed,
leaving it and the run queues untouched.
Use `--format json` to read the refusal as one JSON object on stderr.
Budget extensions require intervention history capacity for both the acceptance
and result before changing any limits.

When upgrading an image with `ensure-image --pi-version RELEASE`, pass
`--image pi-agent-tests:core-RELEASE` to request that exact name. With `--image`
omitted, a configured custom image name still applies. The release-specific
built-in name is selected when there is no configured name or that name is a
built-in image name for a different Pi release.
