kind: changed
The reviewer of the bundled Python demo plan (`assets/python-feature.plan.json`), and so of plans that `init-plan` writes, may take 40 turns instead of 16: with 16 it could run out of turns and end a run as FAIL although the change passed every check. `quickstart` says which stage ended a run and whether the checks passed.
