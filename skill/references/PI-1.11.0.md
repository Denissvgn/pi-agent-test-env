# Reviewed Pi 1.11.0 execution contract

Every reviewed release has a separate exact contract in
`runtime/release_contracts.py`. The host chooses from the observed image version,
checks it before dispatch, and binds the selected contract to the worker and
every continuation. Unknown, ambiguous and prerelease versions are unsupported.
Builds still require an explicit Pi pin; no latest release or fallback is selected.
This page records what changed for this runner since the reviewed 1.5.2 contract
([PI-1.5.2.md](PI-1.5.2.md)); everything not listed here carries over unchanged.
Pi 1.12.0 has its own contract; see [PI-1.12.0.md](PI-1.12.0.md).

**Pi 1.11.0 is reviewed, not qualified.** No native campaign has run on it;
the last one qualified Pi 1.12.0; see [Qualification scope](#qualification-scope).

## Inspected upstream identity

| Item | Identity |
|---|---|
| Release | [v1.11.0](https://github.com/earendil-works/pi/releases/tag/v1.11.0), published 21 December 2026 |
| Source commit | `968e93846beaa5c881d32ed95dd8b7be072e323f` |
| npm package | `@earendil-works/pi-coding-agent@1.11.0` |
| Tarball SHA-256 | `a8d6a684af4c6744dafc12a72a58e85aa188534f54dee4db03a277e3a9e2638e` |
| Tool schema builder | `typebox@1.3.27`, unchanged from 1.5.2 |
| Tool-argument validator | `@earendil-works/pi-schema@1.11.0`; only its version and changelog differ from 1.5.2 |
| Node engine | `>=22.19.0`; the supplied Docker recipe uses Node 24 |

The downloaded artifact matched the registry integrity metadata, and its
provenance statement names the inspected commit. The publisher signature was not
cryptographically verified. The package has no bundled npm shrinkwrap; retain the
actual installed dependency and image identities.

The review read the difference of every changed pinned file between the 1.5.2 and
1.11.0 commits (18 of 22 changed), of the schema package and of the retry,
reasoning, sampling, path and session code behind the contract. One ARM64 core image
was built from the supplied recipe. In containers without a network, the review took
the live tool declarations from it, ran one Pi process with the worker's arguments and
an endpoint that refuses connections, and called `find`, `read` and `write` directly.
The last two checks also ran on a 1.5.2 image for comparison. No model took part.

The upstream [Pi 1.11.0 JSON specification](https://github.com/earendil-works/pi/blob/968e93846beaa5c881d32ed95dd8b7be072e323f/packages/coding-agent/docs/json.md)
is byte-identical to the one of 1.5.2.

## Decision for each changed pinned file

"No change" means that the runner, the worker and the evidence rules stay as they are.

| File | What changed | Decision |
|---|---|---|
| `package-lock.json` | Workspace versions and dependency updates; TypeBox keeps its version and integrity | New pin; no change |
| `coding-agent/package.json` | Version, `pi-schema` as a direct dependency, `cross-spawn`, `minimatch` and `undici` updates | New pins for the package and `pi-schema`; no change |
| `src/cli/args.ts` | `--agent-dir` in the help text, a record of flags for resuming in a terminal, `PI_TELEMETRY` gone | Required flags unchanged; `--agent-dir` is not used |
| `src/main.ts` | Applies `--agent-dir` first; reports warnings in another place | No change |
| `src/core/sdk.ts` | A fallback search when no model is given; attribution no longer depends on a telemetry setting | The runner always names provider and model; no change |
| `src/core/agent-session.ts` | The prompt names the model; `getAllTools()` also returns output schemas; safer simultaneous prompts | No change; see the system prompt below |
| `src/core/extensions/runner.ts` | Reports errors of event-bus handlers; `appendUsage()` | The runner's extensions use neither; no change |
| `src/core/extensions/types.ts` | New optional extension functions; existing ones keep their shape | No change |
| `packages/agent/src/agent-loop.ts` | After an abort, every remaining call of the batch gets an error result | No change; see aborts below |
| `packages/agent/src/agent.ts`, `types.ts` | An optional text for a call of an unknown tool | No change; the default text is the same |
| `src/core/tools/bash.ts` | Reports when the full output cannot be saved; new output schema field | Declaration unchanged; no change |
| `src/core/tools/truncate.ts` | Keeps the end of an over-long last line that blank lines follow | No change |
| `src/core/tools/read.ts` | Path lookup; the text of an image result names the file | Declaration unchanged; no change |
| `src/core/tools/edit.ts` | Path lookup; an edit waits for every file its path may name | Declaration unchanged; no change |
| `src/core/tools/ls.ts` | Path lookup | Declaration unchanged; no change |
| `src/core/tools/grep.ts` | Path lookup; a new description of `glob` | New frozen declaration |
| `src/core/tools/find.ts` | Path lookup; patterns with `/` start at the search directory; a new description of `pattern` | New frozen declaration |

`packages/ai/src/utils/validation.ts` and the `index.ts`, `tool-definition-wrapper.ts`
and `write.ts` files of the tools are unchanged.

## Runtime behavior

- **Command line.** Keep every flag of the 1.5.2 contract, including `--no-mcp`.
  `--agent-dir` does the same as `PI_CODING_AGENT_DIR`, which the host already sets
  for each stage, so the contract neither requires nor passes it.
- **Session.** Keep session schema 3 and exact-session recovery. A new session file
  still exists from the first user message on. Pi now creates its session directory
  just before that write. The host creates the stage's `sessions` directory before the
  container starts, so recovery and the campaign's session checks find it as before.
- **Early events.** What an extension does while the session starts now reaches
  stdout, after the `session` header and before `agent_start`. An entry it adds arrives
  as `entry_appended`, which the evidence rules accept at any point. The runner's own
  extensions only select the active tools there, and that sends no event.
- **Settlement.** Require `agent_settled.aborted` to be a boolean, as on 1.5.2.
- **Aborts.** After an abort, each tool call that has not started now gets start and
  end events and an "Operation aborted" error result; on 1.5.2 such calls stayed
  without a result. The evidence rules pair these events like any others. The runner
  stops Pi with SIGINT or SIGKILL, which does not take this path. Only the native
  tool-budget extension aborts from inside, after its accounting failed, and that
  stage fails in any case.
- **System prompt.** Pi's default prompt has a new section with the model's name, ID
  and provider, so the model now reads the endpoint's model ID. The runner neither
  freezes nor overrides that prompt. Do not mix 1.5.2 and 1.11.0 runs in one comparison.
- **Paths.** Pi no longer strips a leading `@` from a path or turns Unicode spaces into
  plain ones; it uses the path as written. `read`, `edit`, `grep`, `find` and `ls` try
  other spellings only when nothing has the written name; for `edit` this is new. `write`
  uses only the written one. The workspace guard also judges the other spellings; see its
  [rules and limits](SECURITY.md#files-and-program-execution).
- **`find` patterns.** A relative pattern with `/` now starts at the search directory:
  `src/*.ts` no longer finds `pkg/src/c.ts`, and `**/src/*.ts` finds both. A leading `./`
  works. No bundled plan, prompt or check depends on the earlier rule. Check your own
  task prompts that tell the agent which pattern to use.
- **Tool declarations.** For 1.11.0 only the descriptions of `grep`'s `glob` and
  `find`'s `pattern` changed. Every other name, description and parameter schema
  matches 1.5.2.

## Settings and profiles

The generated provider still uses OpenAI-compatible Chat Completions. Reasoning
levels, the sampling allowlist and the settings file are the same as for 1.5.2, and
numeric reasoning budgets remain explicitly unsupported. Two request details changed:

- For a reasoning model, Pi 1.5.2 sent the system prompt with the role `developer` to
  most servers. Pi 1.11.0 uses that role only for OpenAI's own API and `system`
  elsewhere. An explicit `supportsDeveloperRole` in the endpoint's `compat` still decides.
- When an endpoint opts into `transient_retries`, Pi treats more errors as transient,
  such as closed or reset connections, status 525 and "provider temporarily
  unavailable". The retry settings, the number of attempts and their events are unchanged.

Attribution headers still go only to the hosts that Pi lists for them. The inference
gateway sends its own fixed headers upstream.

Select `assets/profiles/fixture-lookup/profile.pi-1.11.0.json` explicitly for the
reviewed fixture integration. It differs from the 1.5.2 declaration only in its
`pi_release`. Prepare new experiments after runner, image or contract changes.
An experiment prepared before this release was added can still be reported and
exported. It cannot run or resume with this runner, on any image, whether it is a core
or an application experiment.

## Qualification scope

No native campaign has run on Pi 1.11.0. The review establishes adapter behavior only. A campaign on exact images has
to pass before 1.11.0 can be called qualified. The built-in image name and
`quickstart` without `--pi-version` follow the newest reviewed release, now 1.12.0, and `quickstart`
saves its image as the default; [SUPPORT.md](SUPPORT.md#pi-releases) has the commands
for the qualified 1.12.0. Consult [QUALIFICATION.md](../QUALIFICATION.md) for actual
completed evidence and limits.
