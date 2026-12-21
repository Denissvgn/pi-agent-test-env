kind: upgrade-note
Some secret stores that worked before are refused now. Stores that `secrets set` created are not affected. Each message names the command to run:

- A store directory open to group or others, for example one made with `mkdir` (mode 0755) and filled by hand, or one given to `secrets set --secrets-dir`: run `chmod 700 <store>` as the message says. `secrets set` used to change such a directory to 0700 itself.
- A store directory that is a symbolic link: pass the directory it points to with `--secrets-dir` or `PI_LAB_SECRETS_DIR`.
- A key file that is a symbolic link or has a second name (hard link): store the key again with `secrets set NAME`.
- `secrets status --endpoint FILE` refuses an endpoint file whose `api_key_env` is a name that is not admitted as a key, with `invalid-endpoint` and exit code 2. `secrets status` without `--endpoint` still answers for the saved environment: it exits with 3 and its `refused` field names the variable to rename. Rename the key to one that ends with `_API_KEY` or `_TOKEN` (or `PI_API_KEY`), then save the environment again with `env save --api-key-env NAME`, or check one key with `secrets status NAME`.
- What a crashed parallel run of an earlier version left in its temporary directory is recovered, as before, only from a shell with the `TMPDIR` of that run.
