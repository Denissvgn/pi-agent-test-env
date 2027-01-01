kind: fixed

On macOS, `doctor` probes a Docker host address at `127.0.0.1` when the endpoint
file omits `host_base_url`. It keeps the scheme, port, path and child address.
