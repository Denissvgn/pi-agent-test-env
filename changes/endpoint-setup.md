kind: added
Saving a model endpoint needs fewer values and catches the common mistakes:

- `env save` refuses a container route that is a loopback address, in every spelling, with the new reason `base-url-loopback`, and says which two addresses to use. Before, it verified the address from the host, reported `ready`, and the preflight failed.
- For a `--base-url` on `host.docker.internal` the host route defaults to the same address on 127.0.0.1.
- `env save --host-gateway` saves the host mapping that Docker on Linux needs, so `preflight`, `smoke`, `run` and the trials of an experiment on the saved environment no longer need the flag. `env status` and `run --dry-run` show it. Changing only this flag needs no new confirmation.
- `--context-window` and `--max-tokens` are optional: the context is the one that the server reports for the model, and the reply cap is the smaller of 4096 and one eighth of it. Each chosen value is printed with its source before anything is saved. When the server reports no context, or with `--no-verify`, the command exits with 2 and the new reason `context-unknown`.
- `env save --transient-retries N` writes `transient_retries` (0 to 3), which needed an edited endpoint file.
- The remedy of `endpoint-unreachable` says what localhost is inside Docker.
- The chat request of the stand-alone `preflight` no longer carries an empty `tools` list, which strict servers answer with HTTP 400.
