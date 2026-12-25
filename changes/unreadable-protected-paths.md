kind: fixed

An agent that makes a file or directory under a protected path unreadable no longer ends the run with `internal-error` before the checks start. `protected-after.json` records the path as `unreadable:PermissionError`, the protected inputs count as changed, and the checks run. A closed directory below a protected path, whose contents were left out silently, is recorded the same way. If a protected path cannot be read before the first agent starts, which can happen with `--in-place`, the run stops with `project-unreadable`.
