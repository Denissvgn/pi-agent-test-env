kind: upgrade-note
`--network endpoint-only` needs Docker's `macvlan` network driver; on Linux Docker needs the kernel modules
`macvlan` and `dummy` for it. Where Docker cannot create such a network, or a default of the Docker daemon gives
it a parent interface, the run is blocked with `egress-not-contained` and does not fall back to another network;
run `doctor --egress-proof` once on each host after the upgrade. If a run of this version is killed and leaves its
network behind, a 4.11.0 installation that shares the host's ownership registry cannot remove that network and
refuses to start: start a run of this version, which removes it. `--network` with the identifier of Docker's
`host` network is now refused with `network-mode-refused` before anything starts; Docker itself refused it only
when a container started.
