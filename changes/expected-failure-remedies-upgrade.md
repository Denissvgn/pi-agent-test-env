kind: upgrade-note
Two commands no longer report success for something they could not do:

- `secrets clear NAME` with a store folder that cannot be read, or cannot be changed (no write bit), exits 2 with `secret-store-insecure` and removes nothing. It printed `"removed": false` and exited 0. A store that is a symbolic link is refused as `secrets set` already refused it: pass the directory it points to with `--secrets-dir`. A store or key that is certainly not there still answers `"removed": false` with exit 0.
- `env clear` with a saved environment whose folder cannot be read or changed prints `state` `broken` and `reason` `environment-corrupt` with the `chmod` to run, and exits 12. It printed `"cleared": false` and exited 0. A script that checks for exit 0 after `env clear` must repair the permission first.

`env status` and `run` for a saved environment in a folder that cannot be read now say `broken` (exit 12) where they said `no-environment` (exit 10) on Python 3.14 or stopped with an unexpected error on Python 3.12 and 3.13.
