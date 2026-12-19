kind: added
`status --format json` prints the run's status as one JSON object (`schema` 1) with every value the text view shows, and `status --watch [--interval SECONDS]` prints the view on each poll until the run is sealed, then exits with the run's exit code. Ctrl-C during a watch exits 130.
