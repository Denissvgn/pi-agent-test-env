kind: added

Add a pure defaults-layer resolver, `skill/scripts/defaults_layers.py`, that merges ordered configuration layers into the effective values and, for each key, the layer that set it. Last-wins applies to every key except the exclude list, whose entries concatenate across layers without duplicates. Unknown keys and invalid values raise an error, and a None value counts as absent.
