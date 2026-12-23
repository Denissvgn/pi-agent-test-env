kind: fixed
`quickstart --format json` no longer ends with `internal-error` at the image step when it has to build the image, and when that build fails, the failed step has the last lines of the build output (`build_output`).
