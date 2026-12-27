# Reviewed Pi 1.12.0 execution contract

Every reviewed release has a separate exact contract in
`runtime/release_contracts.py`. The host chooses from the observed image version,
checks it before dispatch, and binds the selected contract to the worker and
every continuation. Unknown, ambiguous and prerelease versions are unsupported.
Builds still require an explicit Pi pin; no latest release or fallback is selected.
This page records what changed for this runner since the reviewed 1.11.0 contract
([PI-1.11.0.md](PI-1.11.0.md)); everything not listed here carries over unchanged.
Coming from the qualified Pi 1.5.2, read that page first: almost every difference is there.

**Pi 1.12.0 is reviewed, not yet qualified.** Pi 1.5.2 is the release that the last
native campaign qualified; see [Qualification scope](#qualification-scope).

## Inspected upstream identity

| Item | Identity |
|---|---|
| Release | [v1.12.0](https://github.com/earendil-works/pi/releases/tag/v1.12.0), published 25 December 2026 |
| Source commit | `145f6b3a1f9239e82e587ad60a17290227ae1b55` |
| npm package | `@earendil-works/pi-coding-agent@1.12.0` |
| Tarball SHA-256 | `a5fc1fe385c0860780dac88ae5cd94282b099ec5da7ee397b11582de5713bf12` |
| Tool schema builder | `typebox@1.3.27`, unchanged from 1.11.0 |
| Tool-argument validator | `@earendil-works/pi-schema@1.12.0`; only its version and changelog differ from 1.11.0 |
| Node engine | `>=22.19.0`; the supplied Docker recipe uses Node 24 |

The downloaded artifact matched the registry integrity metadata, and its
provenance statement names the inspected commit, which is the commit of the tag. The
publisher signature was not cryptographically verified. The package has no bundled npm
shrinkwrap; retain the actual installed dependency and image identities.

The review read the difference of every changed pinned file between the 1.11.0 and 1.12.0
commits (3 of 22 changed) and of every other changed source file in the `coding-agent`,
`agent`, `ai` and `schema` packages. It also compared the published packages of both
releases: the bundled program differs only by these changes, the `semver` update and newer
built-in model lists. One ARM64 core image was built from the supplied recipe. In
containers without a network, the review took the live tool declarations from it and ran
Pi with the worker's arguments against a scripted server in the same container, on this
image and on a 1.11.0 image. The runs used every built-in tool, one retried request, a
refused connection and redirects. Requests, tool results and events were the same on both,
apart from Pi's version in the `User-Agent` header, generated IDs, times and the order in
which two parallel calls ended, and the evidence rules accepted the events. No model took part.

## Decision for each changed pinned file

"No change" means that the runner, the worker and the evidence rules stay as they are.

| File | What changed | Decision |
|---|---|---|
| `package-lock.json` | Workspace versions; `semver`; packages of other upstream programs and of development tools. TypeBox and `undici` keep version and integrity | New pin; no change |
| `coding-agent/package.json` | Version, the versions of Pi's own packages, `semver` 7.8.5 to 7.8.6 | New pins for the package and `pi-schema`; no change |
| `src/core/tools/bash.ts` | The time limit and the run time in the timeout message count from the moment the shell has started, no longer from after the setup that follows | Declaration unchanged; no change |

**`pi-schema`.** The version is new, the source is not: the published files of 1.11.0 and
1.12.0 are identical except for the version, and the changelog has no entry. Validation
and coercion of tool arguments are unchanged; new version pin.

**`semver`.** The update fixes a slow regular expression in the parsing of version ranges
([GHSA-rfgr-cjwv-66j6](https://github.com/advisories/GHSA-rfgr-cjwv-66j6)). No tool and no
request that the runner uses depends on it.

The other changed sources concern sign-in to hosted services, the order of provider lists
and a dialog of the interactive mode, none of which the runner uses.

## Decision for each carried-over field

Each value was read in the 1.12.0 source. None differs from 1.11.0, because none of these
files changed.

| Field | Value | Read in |
|---|---|---|
| `session_version` | 3 | `CURRENT_SESSION_VERSION` in `coding-agent/src/core/session-manager.ts` |
| `settlement_aborted` | `required_boolean` | `agent_settled` in `coding-agent/src/core/agent-session.ts` and `docs/json.md` |
| `extra_cli_flags` | `--no-mcp` | `coding-agent/src/cli/args.ts`; every other required flag is there too |
| `reasoning_levels` | `off` to `high` | `coding-agent/src/cli/args.ts`; Pi also takes `xhigh` and `max`, which the runner still does not offer |
| `numeric_reasoning_budgets` | unsupported | `coding-agent/src/core/settings-manager.ts` and `ai/src/api/openai-completions.ts`; still no reviewed route for a number |
| `sampling` | supported | `samplingParams` in `coding-agent/src/core/model-config.ts` and `ai/src/api/openai-completions.ts` |
| `transient_retries` | supported | `ai/src/utils/retry.ts`, and the retry settings and events in `settings-manager.ts` and `agent-session.ts` |
| `early_session_file` | yes | `_persist` in `coding-agent/src/core/session-manager.ts` |

## Runtime behavior

- **`bash` time limit.** The limit that the model sets for a command is the same number of
  seconds; the setup after the start of the shell now counts against it, so that a command can
  end slightly earlier. The runner's own time limits do not depend on it.
- **Tool declarations.** Every name, description and parameter schema matches 1.11.0.
- **Workspace guard.** The path handling of `read`, `write`, `edit`, `find`, `grep` and `ls`
  is unchanged, so what the guard does for 1.11.0 holds here too.
- **Requests.** The system prompt's sections, the role of the system message, the retry rule
  and the handling of [redirects](SECURITY.md) are those of 1.11.0.

## Settings and profiles

The generated provider, the reasoning levels, the sampling allowlist and the settings file
are the same as for 1.11.0. Select
`assets/profiles/fixture-lookup/profile.pi-1.12.0.json` explicitly for the reviewed fixture
integration. It differs from the 1.11.0 declaration only in its `pi_release`.
Do not mix Pi releases in one comparison. An experiment prepared before this release was
added can still be reported and exported. It cannot run or resume with this runner, on any
image, whether it is a core or an application experiment.

## Qualification scope

No native campaign has run on Pi 1.12.0, and no model has worked with it in this
project. The review establishes adapter behavior only. A campaign on exact images has
to pass before 1.12.0 can be called qualified. The built-in image name and
`quickstart` without `--pi-version` follow the newest reviewed release, and `quickstart`
saves its image as the default; [SUPPORT.md](SUPPORT.md#pi-releases) has the commands
for the qualified 1.5.2. Consult [QUALIFICATION.md](../QUALIFICATION.md) for actual
completed evidence and limits.
