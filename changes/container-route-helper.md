kind: added

Add a pure container-route helper, `skill/scripts/container_route.py`, that classifies an http or https URL as a loopback address, a Docker host name or other, and rewrites a Docker host name to the loopback IPv4 address while keeping every other part of the URL. Other schemes and URLs without a host are rejected with ValueError.
