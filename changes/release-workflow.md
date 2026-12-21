kind: added
A release workflow, run only when dispatched, builds, verifies and attests the release archives of one commit of `main` and, unless it is a dry run, stages them as a draft release; the owner publishes it. `tools/release_guard.py` refuses a commit that is not prepared for release and names each unmet condition.
