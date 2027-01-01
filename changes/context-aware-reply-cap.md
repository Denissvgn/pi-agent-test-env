kind: changed
`quickstart` and `env save` give new environments a 10,240-token reply cap when the loaded context window is at least
32,768 tokens. Smaller windows keep the bounded default. `quickstart` displays the saved window and cap, including
when it reuses an existing environment.
