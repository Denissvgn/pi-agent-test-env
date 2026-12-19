"""Merge ordered configuration layers.

resolve(layers) takes an ordered list of (source_name, mapping) pairs, from the
lowest to the highest precedence, and returns the pair (values, sources), both
plain dicts. values holds the merged configuration; sources maps each set key to
the winning layer name, except for "exclude", where it maps to the list of
contributing layer names in layer order, each name listed once.

The full specification is the header comment of tests/test_defaults_layers.py.
"""

KEYS = (
    "image",
    "platform",
    "profile",
    "resources",
    "host_gateway",
    "results_dir",
    "network",
    "exclude",
    "session",
)

_STRING_KEYS = tuple(key for key in KEYS if key not in ("host_gateway", "exclude"))


def _validate(key, value, layer):
    if key == "host_gateway":
        if not isinstance(value, bool):
            raise ValueError(
                "layer %r: %s must be a bool, got %r" % (layer, key, value)
            )
    elif key == "exclude":
        if not isinstance(value, list) or not all(
            isinstance(entry, str) for entry in value
        ):
            raise ValueError(
                "layer %r: exclude must be a list of strings, got %r" % (layer, value)
            )
    else:
        if not isinstance(value, str) or not value:
            raise ValueError(
                "layer %r: %s must be a non-empty string, got %r" % (layer, key, value)
            )


def resolve(layers):
    values = {}
    sources = {}
    exclude_entries = []
    exclude_seen = set()
    exclude_contributors = []

    for layer, mapping in layers:
        if not isinstance(mapping, dict):
            raise ValueError("layer %r: expected a mapping, got %r" % (layer, mapping))
        for key, value in mapping.items():
            if key not in KEYS:
                raise ValueError(
                    "layer %r: unknown key %r" % (layer, key)
                )
            if value is None:
                continue
            _validate(key, value, layer)
            if key == "exclude":
                added = False
                for entry in value:
                    if entry not in exclude_seen:
                        exclude_seen.add(entry)
                        exclude_entries.append(entry)
                        added = True
                if added:
                    # A layer name appears at most once even when the same
                    # layer is passed twice with non-adjacent entries.
                    if layer not in exclude_contributors:
                        exclude_contributors.append(layer)
            else:
                values[key] = value
                sources[key] = layer

    if exclude_entries:
        values["exclude"] = exclude_entries
        sources["exclude"] = exclude_contributors

    return values, sources
