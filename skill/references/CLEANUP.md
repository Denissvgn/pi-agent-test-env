# Cleanup

The tool keeps state in four places outside any project: the state directory, the
configuration directory, the Docker images it built, and the links that install the
skill. This page says what each holds and the command that empties it. Nothing here
runs unless you run it; the commands that remove data say so.

`pi_lab.py` stands for `python3 "$SKILL_DIR/scripts/pi_lab.py"`. The directories are
the defaults of a user with `XDG_STATE_HOME` and `XDG_CONFIG_HOME` unset; `PI_LAB_STATE_DIR`,
`PI_LAB_CONFIG_DIR`, `PI_LAB_CATALOG_DIR` and `PI_LAB_SECRETS_DIR` replace them.

## Locations

| Location | What it holds | How to empty it |
|---|---|---|
| `~/.local/state/pi-agent-test-env/runs/` | One directory per run: results, logs, the report and the change. | `runs prune` lists what it would remove; `runs prune --yes` removes it, for good. Options: `--keep N` spares the N newest, `--older-than DAYS` removes only older runs. Runs in progress are never removed. |
| `~/.local/state/pi-agent-test-env/sessions/` | One record per agent session: the environment that session confirmed. | `env clear --session ID` forgets one session. No command removes all of them; delete the directory by hand only when no run is active, because every confirmation is then forgotten. |
| `~/.local/state/pi-agent-test-env/operation.lock` and `operation.lock.registry` | The host lease, and the registry of containers and their owners. | Do not delete the lease: it stays so that two processes cannot unlink it at once. `registry-compact` archives released registry records and changes nothing else; `registry-compact --dry-run` only reports. Delete the `.registry` directory only when `leftovers` lists nothing and no run exists, because it is the only record of who owned earlier containers. |
| `~/.local/state/pi-agent-test-env/gateway/` | The private directory of the inference gateway. | Delete by hand only when no run is active. It is created again by the next run that needs it. |
| `~/.config/pi-agent-test-env/environment/` | The saved model environment: the endpoint file and its metadata. No key is stored here. | `env clear` deletes the saved environment; `env clear --session ID` also forgets that session's approval. |
| `~/.config/pi-agent-test-env/secrets/` | Keys stored with `secrets set`. | `secrets status` lists the names and fingerprints; `secrets clear NAME` removes one key. |
| `~/.config/pi-agent-test-env/inference-catalog/` | Indexed environments, for the offline `env` subcommands. | `env list` shows the IDs; `env inspect --id ID` shows the revision; `env delete --id ID --expected-revision REV` removes one. |
| Docker images | The built images, such as `pi-agent-tests:core-1.5.2`. | `docker image ls pi-agent-tests` lists them; `docker image rm NAME` removes one by its exact name. A removed image is built again by the next `ensure-image`. |
| Skill link | `~/.claude/skills/pi-agent-test-env` (or the link your harness uses, see [HARNESSES.md](HARNESSES.md)). | `rm` the link itself. Never use `rm -r` on it, and never remove the checkout it points to. |
| Command file | `.claude/commands/pi-agent-test-env.md` in each project where the installer wrote it. | Delete that file in the project. |

The state directory and the configuration directory are used under their earlier name
too (`pi-agentic-development`). Do not rename or move them; see
[HARNESSES.md](HARNESSES.md), "Earlier and current names".

## Order for a full removal

Run the steps in this order. Each step is safe to repeat. Steps 3 to 6 delete data
that cannot be recovered.

1. **Check that nothing is running.** `runs list` shows whether a run is unsealed, and `status` shows the latest run. Do not continue while a run is active.
2. **Remove the Docker leftovers of runs.** `leftovers` lists the containers and networks that remain; `cleanup --run RUN` reports them for one run, and `cleanup --run RUN --yes` removes the managed resources of that run. Only managed resources of that run are removed.
3. **Remove the runs.** `runs prune` lists them; then `runs prune --yes` removes them. Ask the user before removing runs that have results they may still need.
4. **Forget the model environments.** `env clear --session ID` for each session, then `env clear`. For each indexed environment that `env list` shows, run `env delete --id ID --expected-revision REV`.
5. **Remove the keys.** `secrets status` lists the names; `secrets clear NAME` removes each one. Keys stored outside this tool, such as in a password manager, are not touched.
6. **Remove the images.** `docker image rm NAME` for each image the tool built, by exact name.
7. **Remove the directories.** Delete `sessions/` and `gateway/` in the state directory, and `operation.lock.registry` only under the rule in the table. Keep `operation.lock` if another checkout of the tool may still run. Delete the configuration directory when no key or environment is needed.
8. **Remove the links and the command file.** The skill link in each harness directory and the command file in each project.

The checkout itself is not state of the tool; remove it with your version control, not with
these steps.
