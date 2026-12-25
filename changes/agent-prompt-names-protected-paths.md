kind: fixed

The built-in prompt names the protected paths of the plan, up to 50 names or 4,000 characters, and says that an agent with write access may update other existing tests when the task changes the behavior they describe. When the list is longer, it tells the agent to assume that an existing test is protected. It used to mention protected tests without naming them, so an agent could leave outdated tests failing even when the plan protects nothing.
