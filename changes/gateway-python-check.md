kind: changed
The inference gateway checks at start that the Python of the image provides the `http.client` members it depends on. An image without them stops with `gateway-python-unsupported`, which names the missing members and the Python version. The release used for evidence analysis and for the example configuration scripts is no longer defaulted: it must be passed explicitly.
