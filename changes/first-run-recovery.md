kind: fixed

`quickstart` saved the bundled low-impact limits as a path into the clone that ran it, so `doctor` and `run` were refused once the clone was moved or deleted. It now saves the name `bundled:low-impact` as `resources` in the user `defaults.json`, which each copy of the skill reads as its own file; an older copy does not know the name and refuses it. A refusal for a `resources` file that is missing, cannot be read, is not a regular file or holds no valid policy now quotes the path, and `quickstart --help` says what it saves.

`status` of a run whose supervisor is gone says so and prints the `cleanup` command (JSON: `supervisor_gone`, and `cleanup_command` or null). `leftovers` prints that command for a sealed run, and for an unsealed one only when the file of its recorded lease is there and that lease and the run are free; for a run that recorded no lease, or whose lease file is missing, it says that it cannot tell whether the run is still going, and a run that recorded two leases gets none (JSON: `cleanup_commands`, a list of `run_id`, `run_dir` and `command` or null).

With `--network endpoint-only`, a preflight that fails after the relay counted a failed connection to the model server is `endpoint-unreachable` and names the relay instead of `preflight-failed`. Counted are: no connection to the server, a connection that the server closed without a reply, and one that was reset. A reply that an ordinary close cut off is not counted.

`quickstart` refuses a loopback `--base-url` as `env save` does, before it asks for a confirmation. The advice of `base-url-loopback` no longer holds a URL, which `quickstart` printed as `<REDACTED>`.
