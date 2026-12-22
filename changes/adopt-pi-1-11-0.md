kind: added

Pi 1.11.0 is a reviewed release, next to 0.87.1, 1.2.0 and 1.5.2. It is reviewed, not yet qualified: no campaign has run on it, and Pi 1.5.2 stays the qualified release. `ensure-image --pi-version 1.11.0` is accepted, and there is a fixture profile `profile.pi-1.11.0.json`. The built-in image name and `quickstart` follow the newest reviewed release, so they now select 1.11.0.

To keep the qualified release, run `pi_lab.py ensure-image --image pi-agent-tests:core-1.5.2 --pi-version 1.5.2` and then `export PI_LAB_IMAGE=pi-agent-tests:core-1.5.2`, or pass `--image pi-agent-tests:core-1.5.2` to each command. `quickstart` always takes the newest reviewed release and saves its image as `image` in the user `defaults.json`. To set that default back, edit the file that `pi_lab.py defaults show` names as the user file: set `image` to `pi-agent-tests:core-1.5.2` and keep the other keys.

What differs for a task: a `find` pattern that contains `/` now starts at the search directory, Pi uses a path with a leading `@` as written, and Pi's own system prompt names the model. `PI-1.11.0.md` records the review. Experiments prepared before this release was added can still be reported and exported, application experiments included. They cannot run or resume with this runner, on any image: prepare a new one.
