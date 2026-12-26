kind: security
- A scorer asset is copied into the evidence only from the directory of the plan or from the project. Before, any file that the user could read, such as `/etc/hosts`, was copied.
- `secrets status`, `secrets set` and `doctor` print no fingerprint for a key of fewer than eight characters, the keys that are not removed from output; they print `none: fewer than 8 characters` instead. The ten hex digits of the fingerprint gave such a key away.
- A compiled plan refuses the options it fixes also when they are abbreviated, as argparse allows (`--ui 0` for `--uid 0`, `--host-gat` for `--host-gateway`).
- A host with a space, a tab, a line break or a character outside ASCII, such as fullwidth digits, no longer counts as loopback for `env save`.
- SECURITY.md now says what Pi's own client does with a redirect of the chat request: Pi 1.5.2, 1.11.0 and 1.12.0 follow it to the other server without the key but with the conversation.
