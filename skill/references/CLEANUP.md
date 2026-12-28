# Cleanup

The tool keeps state in four places outside any project: the state directory, the
configuration directory, the Docker images it built, and the links that install the
skill. This page says what each holds and the command that empties it. Nothing here
runs unless you run it. Every step that removes data says so.

`pi_lab.py` stands for `python3 "$SKILL_DIR/scripts/pi_lab.py"`. The directories are
the defaults of a user with `XDG_CONFIG_HOME` unset (`XDG_STATE_HOME` is not used).
`PI_LAB_CONFIG_DIR`, `PI_LAB_CATALOG_DIR` and `PI_LAB_SECRETS_DIR` move the configuration folders.
`PI_LAB_STATE_DIR` moves only `sessions/` and `gateway/`. The runs move with `PI_LAB_RESULTS_DIR`,
`results_dir` in a defaults file or `run --results-dir`. The host lease and its registry move with
`PI_LAB_LOCK_FILE` or `run --lock-file`.

## Locations

| Location | What it holds | How to empty it |
|---|---|---|
| `~/.local/state/pi-agent-test-env/runs/` | One directory per run: results, logs, the report and the change. | `runs prune` needs a rule: `--keep N` spares the N newest removable runs, `--older-than DAYS` removes only older runs, and `--keep 0` selects every removable run. Without `--yes` it only lists them; with `--yes` it removes them for good. The run that the `latest` link names stays, and so does every other protected run (unsealed, owned by another user, part of an experiment and so on); the report gives the reason for each. |
| `~/.local/state/pi-agent-test-env/sessions/` | One record per agent session: the environment that session confirmed. | Records older than seven days are removed by themselves when a session is confirmed. No command forgets one session and keeps the saved environment: `env clear --session ID` also deletes the saved environment. To forget every confirmation, delete the directory by hand when no run is active. |
| `~/.local/state/pi-agent-test-env/operation.lock` | The host lease that one operation holds at a time. | Leave it in place: it stays so that two processes cannot unlink it at once. |
| `~/.local/state/pi-agent-test-env/operation.lock.registry/` | The host registry: which containers and runs own what. | Do not delete it, even on uninstall (see [RESOURCES.md](RESOURCES.md)). `registry-compact --dry-run` reports what could be archived, and `registry-compact` archives released records when capacity is needed. |
| `~/.local/state/pi-agent-test-env/gateway/` | The private directory of the inference gateway. | Delete by hand only when no run is active. The next run that needs it creates it again. |
| `~/.config/pi-agent-test-env/environment/` | The saved model environment (`endpoint.json`, `environment.json`) and your `defaults.json`. No key is stored here. | `env clear` deletes `endpoint.json` and `environment.json`, and nothing else, with or without `--session`. `defaults.json` is never removed by a command: it is written by you, and `defaults show` lists the values it sets. Remove it with `rm` on that one file. |
| `~/.config/pi-agent-test-env/secrets/` | Keys stored with `secrets set`. | `secrets status` lists the names and fingerprints; `secrets clear NAME` removes one key. |
| `~/.config/pi-agent-test-env/inference-catalog/` | Indexed environments for the offline `env` subcommands, with `catalog.json`, `approvals.json` and `authority.json`. | `env list` shows the IDs and `env inspect --id ID` the revision. `env delete --id ID --expected-revision REV` revokes one: `catalog.json` keeps a tombstone for it and `authority.json` keeps its record. Delete the directory by hand only when nothing else needs it. |
| Docker images | The built images, such as `pi-agent-tests:core-1.5.2`. | `docker image ls pi-agent-tests` lists them; `docker image rm NAME` removes one by its exact name. The next `ensure-image` builds it again. |
| Skill link | `~/.claude/skills/pi-agent-test-env`, or the link your harness uses (see [HARNESSES.md](HARNESSES.md)). | `rm` the link itself. Never use `rm -r` on it, and never remove the checkout it points to. |
| Command file | `.claude/commands/pi-agent-test-env.md` in each project where the installer wrote it. | Delete that file in the project. |

The state directory and the configuration directory are used under their earlier name
too (`pi-agentic-development`). Do not rename or move them; see
[HARNESSES.md](HARNESSES.md), "Earlier and current names".

## Order for a full removal

Run the steps in this order. Steps 3, 4, 5, 6 and 7 delete data that cannot be
recovered; ask the user before each one that the user has not already approved.

1. **Check that nothing is running.** `runs list` shows whether a run is unsealed, and `status` shows the latest run. Do not continue while a run is active.
2. **Remove the Docker leftovers of runs.** `leftovers` lists the containers and networks that remain; `cleanup --run RUN` reports them for one run, and `cleanup --run RUN --yes` removes the managed Docker resources of that run. The run itself stays. The line `Receipt:` names the record of the removal: `cleanup.json` in the run directory, or `RUN_ID.cleanup.json` beside it when an owner proof covers the run directory or that cannot be told; never move it into that directory. For a listed run with managed leftovers, `leftovers` prints that last command in full when the run has sealed its result, or when its stages recorded a lease whose file is still there and neither that lease nor the run is held, and never for a run that recorded two leases. Where it prints none, look at the run with `status` first.
3. **Remove the runs.** `runs prune --keep 0` lists every removable run; `runs prune --keep 0 --yes` removes them. The `latest` run and protected runs stay; run the list again after fixing the reasons it shows.
4. **Forget the saved model environment.** `env clear` deletes the saved environment, which is what this step intends. Do not use `env clear --session ID` here: it does the same and also forgets that session's approval, and the approval is not needed once the environment is gone.
5. **Remove the keys.** `secrets status` lists the names; `secrets clear NAME` removes each one. Keys kept in a password manager are not touched.
6. **Remove the indexed environments.** For each ID that `env list` shows: `env inspect --id ID` for the revision, then `env delete --id ID --expected-revision REV`. This is a revoke, so the catalog keeps a tombstone.
7. **Remove the images.** `docker image rm NAME` for each image the tool built, by exact name.
8. **Remove the remaining files by hand.** Delete `defaults.json` in the configuration directory, the `sessions/` and `gateway/` directories in the state directory, when no run is active. Keep `operation.lock` and `operation.lock.registry`.
9. **Remove the links and the command file.** The skill link in each harness directory and the command file in each project.

The checkout itself is not state of the tool; remove it with your version control, not with
these steps.
