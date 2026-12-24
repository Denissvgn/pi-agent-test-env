kind: fixed
`ensure-image`, `preflight` and a run no longer end with `internal-error` (`Permission denied` on `control/outbox`) when the
system refuses for a moment to remove the temporary folder of the image check, as seen on macOS with Docker Desktop. The
check is over by then. A `probe-*` folder without files can stay behind in `~/.cache/pi-agent-test-env`, or in the run
directory of a parallel run; you can delete it.
