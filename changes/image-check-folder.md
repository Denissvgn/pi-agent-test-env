kind: fixed
`ensure-image`, `preflight` and a run no longer end with `internal-error` (`Permission denied` on `control/outbox`) when the
system refuses for a moment to remove the temporary folder of the image check, as seen on macOS with Docker Desktop. The
check is over by then. A `probe-*` folder can stay behind in `~/.cache/pi-agent-test-env`, or in the run directory of a
parallel run, usually with empty folders only. It can also hold files: the probe's `environment.json` (the declared
probes and command names, no key), or, on Linux with a check under another user ID, files that the image made there.
You can delete the folder; for files of another user ID you may need root.
