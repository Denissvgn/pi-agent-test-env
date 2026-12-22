kind: added

Pi 1.11.0 is a reviewed release, next to 0.87.1, 1.2.0 and 1.5.2. It is reviewed, not yet qualified: no campaign has run on it, and Pi 1.5.2 stays the qualified release. `ensure-image --pi-version 1.11.0` is accepted, and there is a fixture profile `profile.pi-1.11.0.json`. The built-in image name and `quickstart` follow the newest reviewed release, so they now select 1.11.0; name a 1.5.2 image and `--pi-version 1.5.2` to keep the qualified one.

What differs for a task: a `find` pattern that contains `/` now starts at the search directory, Pi uses a path with a leading `@` as written, and Pi's own system prompt names the model. `PI-1.11.0.md` records the review. Runs and experiments prepared for 1.5.2 cannot continue on 1.11.0.
