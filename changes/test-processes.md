kind: added
`tools/run_tests.py --processes N` runs the maintainer suite in N processes, with the same tests, skips, closing lines and exit status as one process. CI and the release build use one process per processor. `tools/verify_release.py` has `--test-processes` and `tools/docker_ci.py` has `--processes` for the same; both default to one.
