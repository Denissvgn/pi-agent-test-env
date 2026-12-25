kind: upgrade-note

List every test that an agent must not change in `protected_paths`. The built-in prompt now tells an agent with write access that it may update existing tests outside these paths when the task changes the behavior they describe, unless the list of paths is too long to name in full.
