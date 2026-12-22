kind: fixed
`--endpoint /dev/stdin` with a pipe and `--endpoint <(...)` now work on Linux as on macOS, for `run` and `doctor`. The link of such a descriptor is no longer resolved; on Linux it named a pipe that no path reaches.
