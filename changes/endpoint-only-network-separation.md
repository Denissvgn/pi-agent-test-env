kind: security
`--network endpoint-only` now separates a stage from the engine host itself. In 4.11.0 the engine host was a
member of the internal network, and the containment proof accepted a missing route as enough; do not rely on
the mode there. The network is now an internal `macvlan` network without a parent interface, which the engine
host is not on, and before a key enters a container the proof also requires that no member of that network
owns the address of the canary or of a gateway. A network that Docker made with another driver or with a parent
interface is refused. The new checks are listed under `network.proof.checks` as
`inside_no_neighbour_*`, and `network.proof.network` names the driver. The proof takes about three seconds longer.
