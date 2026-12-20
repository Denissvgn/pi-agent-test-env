kind: changed

Maintainers adopt a reviewed Pi release with one command: `tools/pi_release_adopt.py apply --intake DIR` takes the confirmed draft of the release intake and adds the registry entry, tool declarations, fixture profile, `tool-budget.mjs` list and frozen identities, or changes nothing. `tools/pi_tools_dump.py` reads the tool declarations from an image when their sources changed, and `pi_release_adopt.py check` finds a derived file that is out of date. The frozen identities are now in `tests/fixtures/reviewed-identities.json`; those of Pi 0.87.1, 1.2.0 and 1.5.2 are unchanged.
