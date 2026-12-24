kind: fixed
The proof of `--network endpoint-only` now fails when Docker does not report the driver options of the internal
network or reports others than were asked for, and when the list of IPv6 interfaces inside a container cannot be read.
`network.proof.network` has the reported `driver_options`. When only a TCP attempt was silent while both UDP
attempts showed that nobody owns the address, which a busy host can cause, the inside probe is repeated once; the
first answers are kept as `network.proof.inside_with_silent_stream`, and silence again blocks the run.
