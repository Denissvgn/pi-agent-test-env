# Contributing

Keep the installable skill self-contained under `skill/`. Required runtime files
belong in `scripts/` and `runtime/`; optional procedures belong in `references/`;
copyable plans and profiles belong in `assets/`; runnable examples belong in
`examples/`. Keep maintainer tests, stored test output, publishing tools and
planning history outside the skill.

Add a new command as a module with a `register` function instead of editing
`parser()` and `main()` in `skill/scripts/pi_lab.py`. Create
`skill/scripts/<name>.py` that exposes `register(subparsers)`; it adds its
subparsers and calls `set_defaults(handler=function)`, where `handler(args)`
returns the exit code. Then add the module name as one line, in alphabetical
order, to `COMMAND_MODULES` in `skill/scripts/command_modules.py`. On a merge
conflict in that tuple keep both lines. A listed module that cannot be loaded,
whose `register` is not callable or whose `register` fails stops the program at
start as a blocked run (exit code 2) that names the module and the class of the error. Before the
handler runs, `main()` sets the command name in memory; the name reaches the
holder record of the host lease only when the command takes the lease through
`resources.admission_lock`. A command that takes no lease, or reads one with
`existing_lease`, writes no name. Do not add a command module to
`TRUSTED_CODE` in `skill/runtime/application_client_service.py`: that list names
the files copied into the application helper, and a command module is not one
of them. Commands that existed before this seam stay in `parser()`.

| Path | Purpose |
|---|---|
| `skill/` | The installable skill, complete in itself: program, plans, examples and reference pages |
| `tests/` | The maintainer test suite; it is not in the skill archives |
| `tools/` | Checks of the package and the documentation, the release and Pi adoption tools, the qualification campaigns and the offline standards validation |
| `changes/` | Changelog fragments for the next release |
| `docs/design/` | Design records |

Runtime changes must retain Python 3.12+ and the standard-library-only host
policy. Standards validation is development tooling and requires Python 3.11+;
its pinned source and wheels are bundled in `tools/validation/` for offline use.
No validation dependency is installed globally or into the skill.

## Checks

Run from the repository root:

```bash
python3 tools/run_tests.py
python3 tools/validation/validate_standard.py --self-test
python3 tools/check_package.py --source skill
python3 tools/check_examples.py --source skill
```

`tools/run_tests.py` runs the maintainer suite the same way on every host. Before
it loads a test it removes the `PI_LAB_*`, `PI_SYNTHETIC_*`, `XDG_*`, `PI_BASE_URL`,
`PI_MODEL`, `PI_API_KEY` and `SOURCE_DATE_EPOCH` variables from the environment,
points `HOME` at a new temporary directory and gives SIGINT its default handler, so
the suite also passes when started as a shell background job (which starts with
SIGINT ignored). It exits 2 with one line when `node --version` is not 24 or later.
It prints every skipped test with its reason and fails when more tests were skipped
than `tests/expected-skips.json` allows for the platform (`darwin` or `linux`): a
new skip is a failure until a person decides it is expected and raises the number.
The numbers are the highest of the documented paths: a source archive has no Git
index, so it skips more tests than a checkout (14 on macOS in a checkout, 26 from an
archive), and the CI container for Linux has no Git either, so the tests that run
`git` skip too (36). They hold for a user who is not root; root skips the tests that
need a file or folder nobody may read, so a run as root fails the ceiling.

`--processes N` runs the test files in N processes, with the same tests, skips,
closing lines and exit status as one process (the default). Each process imports
every file before its first test, has its own temporary `HOME` and takes one file
after the other from a queue, so a test must not count on a file that runs before
it, or write into the checkout. A file that cannot be imported, is not run or is
run twice, and a process that ends before it reports, fail the run and are named.
CI, the release workflow and the weekly container checks use one process per
processor; the other weekly checks, coverage among them, use one process.

`python3 tools/run_tests.py --tier fast` runs only the files listed in
`tests/fast-tier.txt`, those that took under one second each on the host that
wrote the list; it is a quick check while editing and never replaces the full run.
CI's static job runs it. `--measure FILE` writes the duration of every file and
`--write-fast-tier` rewrites the list from a full run that passed.
`python3 -m unittest discover -s tests` still works, but without the scrubbed
environment, the Node.js check and the skip ceiling.

To check the first-run reply caps on the wire, use an offline ARM64 environment
that allows loopback and has the newest reviewed Pi and Node.js installed.
Run `python3 tests/scripted_reply_caps.py --pi /path/to/pi` from the exact candidate.
The check prints the saved cap, the limit sent by Pi, and the scripted server's
outcome for short, long and over-window requests. It also checks length stops
at the requested cap and at a lower scripted provider cap against the retained
diagnostic. The loopback service, candidate worker and Pi run in the same
environment with synthetic inputs and a throwaway key.

The strict package check also compares `skill/MANIFEST.sha256` with the package
bytes. CI's Linux jobs run it through the container runner below, so a pull
request that changes files under `skill/` regenerates the manifest (see
[Changelog fragments and version bumps](#changelog-fragments-and-version-bumps)).
`--no-manifest`, which CI's static job runs, checks the package layout,
metadata and links but not the manifest.

`tools/check_examples.py` is the read-only examples check: it checks the
packaged documentation commands, parser, schemas and JavaScript syntax without
running a model. The release verifier and the container runner below run it too.

The tests use synthetic protocol data, mocked Docker boundaries, local
subprocesses and temporary loopback services. They do not invoke a model or
qualify Docker/model execution. Some environments require loopback permission.
Examples retain their own subject tests because those files are acceptance
inputs, separate from the maintainer suite.

The suite also needs `node` (Node.js 24 or later) on `PATH`: several tests run
the bundled JavaScript extensions and fail, rather than skip, without it; the
runner stops with a one-line message before it starts.

**Needs Docker.** To repeat the checks on native Linux with an exact Python,
build the test image and run the bounded container runner. It stages the published source allowlist,
mounts it read-only, disables the network and records a JSON report:

```bash
docker build -f tools/ci/Dockerfile \
  --build-arg PYTHON_IMAGE=python:3.12-slim-bookworm -t pi-agent-ci:py3.12 tools/ci
python3 tools/docker_ci.py --image pi-agent-ci:py3.12 --report /tmp/pi-ci-py3.12.json
```

CI runs only Python 3.14. Python 3.12 and 3.13 stay supported, but their CI
checks are deferred; use the commands above, with the version you need, to check
them locally. The runner does not supply the
synthetic read-only providers that the isolated owner-consumer tests use
(`PI_SYNTHETIC_READER_PROVIDER`), so those tests skip without it.

**Needs Docker.** The workflow `.github/workflows/amd64-smoke.yml` runs the real
Pi in its real image on a native AMD64 runner, against a scripted model: every
week, on request, and on a pull request that changes `skill/docker/`,
`skill/runtime/` or the files of the workflow itself. It builds the core image of
the newest reviewed release, expects `preflight` and `smoke` to pass, and expects
a smoke whose model leaves out a required tool call to end with exit 1 for that
reason. It reads no secret and it is no required check, because most pull
requests do not start it; on a pull request that did start it, the review gate
counts it like any other check. A scripted model shows that the image, the
container boundary, the worker and the evidence work together on that platform.
It shows nothing about a real model and is not a qualification. The workflow runs
these commands, and they have run on native AMD64 Linux only; the directory must
be new and outside the repository:

```bash
python3 tools/ci/scripted_smoke.py image --work /tmp/pi-scripted-smoke --platform linux/amd64
python3 tools/ci/scripted_smoke.py complete --work /tmp/pi-scripted-smoke --platform linux/amd64
python3 tools/ci/scripted_smoke.py wrong-sequence --work /tmp/pi-scripted-smoke --platform linux/amd64
```

The workflow `.github/workflows/scheduled.yml` runs every week and on request the
checks that are too slow or too noisy for a pull request; no pull request waits for
it. It is red when one of these fails:

- the whole CI workflow, and its AMD64 container checks, whose failure CI itself ignores;
- three runs of the container checks in a row, on ARM64 and on AMD64;
- the suite started as a shell background job;
- the suite with `PI_LAB_STATE_DIR` and `PI_LAB_CONFIG_DIR` exported, or a test that
  leaves something in either directory;
- the suite under coverage.py. The report is an artifact; it covers the code that runs
  in the test process, not the commands the tests start, and there is no threshold;
- the look at the upstream head of the vendored validator. A newer head is a notice
  on the run, not a failure.

## Adopting a new Pi release

The workflow `.github/workflows/pi-upstream.yml` looks every day at npm's `latest`
Pi. When it is newer than the newest reviewed release and no issue is titled
`Review Pi <version>`, it runs the intake below without the tarball, attaches the
packet to the run and opens that issue. It opens one issue per release and adopts
nothing. An open issue with the title counts whoever opened it, a closed one only when
the workflow opened it. A run that gets a wrong answer from npm or GitHub fails and
opens nothing. For a test, dispatch it with `assume_reviewed` set to an older reviewed
version.

Start with the read-only intake. It fetches the exact upstream tag, the npm
package and its provenance, hashes every upstream file that the reviewed
contracts pin, and compares the result with the newest reviewed release
(`--base` selects another):

```bash
python3 tools/pi_release_intake.py --release 1.6.0 --output-dir /tmp/pi-intake-1.6.0
```

Choose a fresh output directory outside `skill/`, `tests/` and `tools/`. The tool
writes `review-packet.md`, `intake.json` and `draft-contract.json`, using about
60 requests to public GitHub and npm endpoints; `--skip-tarball` leaves the
tarball undownloaded and unchecked. When `GITHUB_TOKEN` is set, the tool sends it to
the GitHub API, and only there, for the higher rate limit. It first reproduces the
base release's recorded commit and pins, checks the downloaded tarball against the registry
integrity metadata and compares the provenance commit with the tag. A mismatch
is a blocking finding and exits with 3. A contract finding marks something the
base contract cannot carry over unchanged, such as a missing required CLI flag
or a new tool-argument validator, as when Pi moved from TypeBox to pi-schema. The
packet lists each changed pinned file with diff links, CLI flag and built-in
tool file changes, dependency drift, keyword-filtered release notes and the
repository files that name the base release.

The packet narrows the review; it does not replace it. Provenance signatures
are not verified, the release-note filter is a heuristic, and unchanged pins do
not prove unchanged behavior. `draft-contract.json` holds a draft registry
entry: the target's commit, source and package pins and fixture profile, plus
the base entry's behavior fields, marked unreviewed. The packet says whether the
entry loads as written and whether step 3 is needed. Then:

1. Review the packet: read every changed file and resolve every blocking and
   contract finding. A blocking finding needs a new intake.
2. Confirm the entry in `draft-contract.json`: decide each carried-over field in
   `registry_entry`, then take its name out of `unreviewed_fields`, and take each
   resolved finding out of `open_items`. The adoption refuses what is left there. It
   also refuses an entry that lacks a pin of the base, unless `dropped_pins` names it.
3. Only when the sources of the tool declarations changed, dump the live
   `getAllTools()` of an image built for the release (**needs Docker** to build
   and run that image):

   ```bash
   docker build -f skill/docker/Dockerfile -t pi-review:1.6.0 --build-arg PI_VERSION=1.6.0 \
     --build-arg BASE_IMAGE="$(python3 -c 'import json; print(json.load(open("skill/docker/pins.json"))["base_image"])')" \
     skill/docker
   python3 tools/pi_tools_dump.py --image pi-review:1.6.0 > /tmp/pi-tools-1.6.0.json
   ```

   Compare the dump with the upstream sources: the first real one, of Pi 1.11.0, agreed
   with them in every name, description, type and required field.

4. Run the adoption, with `--tools-dump /tmp/pi-tools-1.6.0.json` after step 3:

   ```bash
   python3 tools/pi_release_adopt.py apply --intake /tmp/pi-intake-1.6.0
   ```

5. Update the documentation: record the review in `skill/references/PI-<release>.md`,
   as [PI-1.11.0.md](skill/references/PI-1.11.0.md) does, and name the release where the
   reviewed releases are listed. Add a changelog fragment and regenerate
   `skill/MANIFEST.sha256`, because steps 4 and 5 change files under `skill/`.

One hand edit stays: `test_there_are_five_reviewed_releases` in
`tests/test_contributor_rules.py` fails after an adoption. Change its number together
with every sentence of this document that counts the reviewed releases, and compute the
campaign numbers for all reviewed releases again; the tests beside it check them.

`apply` adds the entry to `skill/runtime/release_contracts.py`, the tool
declarations, the fixture profile, the release list in `tool-budget.mjs` and the
frozen identities. It prints the diff and writes either all of it or nothing;
running it again changes nothing. Without a
dump the new release keeps the declarations of its base, which is allowed only when
the pinned files in `packages/coding-agent/src/core/tools` and the TypeBox pin are
the same. `python3 tools/pi_release_adopt.py check`, which the suite and CI run,
fails when a derived file differs from the registry and names the command that
repairs it.

Never edit or remove a line of `tests/fixtures/reviewed-identities.json`: receipts
bind those identities. CI compares the file with the commit before, and the suite
with `main` where Git has it.

A stable claim still needs a native campaign on exact images (**needs Docker** and
a person; see below). The native campaigns qualify only the newest reviewed release
unless `--release` names others (see the campaign table); qualifying every reviewed
release at once exceeds the indexed campaign's launch ceiling.

## Native qualification campaigns

Completed application campaign tools and their tests remain available in tag `v4.10.0`.

Offline checks never qualify live execution. A release that claims native
qualification needs a fresh campaign on its exact code. **Needs Docker:** every
campaign runs on exact native ARM64 images.

The campaign tools record a hash of `skill/scripts`, `skill/runtime`, the
assets, docker and examples inputs and `tools/qualification`, so
`skill/scripts`, `skill/runtime`, `skill/assets`, `skill/docker`,
`skill/examples` and `tools/qualification` are bound into the campaign's source
identity. The code freeze begins when the commit a campaign will run on is
chosen. After the code freeze, until the campaign is finished, only
documentation outside those paths merges; a change inside them waits for the
campaign to finish, and shipping it then needs a new campaign.

A campaign that has begun or failed is never resumed or repaired; fix the cause
on `main`, freeze a new root and run again. Keys stay in disposable owner-only
stores outside the repository and evidence.

**Needs a person:** a person confirms the model environment before a campaign
(the confirmed environment gate, `env status --session` ready) and approves the
frozen campaign manifest (the approval file described below) before `run`.

| Tool | Gates | Covers |
|---|---|---|
| `tools/qualification/pi_release.py` | `freeze --evidence NEW --session S [--release R]...`, then `images`, `collect`, `status` | Serial matrix for the selected Pi release, by default the newest reviewed one: smoke, coding/review, fixture lookup, scoped credentials, sandboxed browser and fault lanes |
| `tools/qualification/parallel.py` | `freeze --root NEW --images I --endpoint E --session S [--release R]...`, then `infrastructure`, `collect` | Opt-in two-trial parallel execution on the selected Pi release, by default the newest reviewed one |
| `tools/qualification/indexed.py` | `freeze --root NEW --profiles P --images I --session S [--release R]... [--lock-file L]`, `inspect`, `run --approval A`, `finish --inspection J` | Indexed, serial, parallel and legacy-endpoint runs, experiments, fixture lookup, credentials, browser and all fault lanes, the repeated-tool-call guard and direct-endpoint transient retries on each selected Pi release |

The campaigns qualify the newest reviewed Pi release unless `--release` selects
others. `--release` may be repeated, and `--release all` selects every reviewed
release and cannot be combined with a name. With the five reviewed releases,
`--release all` selects 573 cells and exceeds the planning hard launch ceiling
(1,600 container launches or 256 networks), so the indexed `freeze` refuses it;
name one or two releases instead.
One release is 115 cells, 747 planned container launches and up to 845 registry
records; two are 230 cells, 1,480 launches and up to 1,676 records. The frozen manifest records the selection, and
its cell, segment and inspection totals are derived from that matrix. A release
left out is not qualified by the campaign. The images file maps
`core-<release>` and `browser-<release>` for each selected release to
`{"platform": "linux/arm64", "id": "sha256:..."}` from admitted
`ensure-image` receipts. The indexed profiles file holds two inference
configurations `a` and `b`, a `scope` and `deployment_limits`. Its approval file
must contain the SHA-256 of the frozen `manifest.json` as
`approved_manifest_sha256` and `"older_clients_quiesced": true`. The indexed
`freeze` makes no native call, so it also checks that the campaign still fits
changed code before any collection.

For reviewed Pi releases that support transient retries, the indexed campaign
freezes one extra provider request per real direct saved, explicit or serial
cell. This adds at most 12 requests per eligible release. Pi classifies the
provider or transport error and uses the existing backoff within the original
stage and collection deadlines. Endpoint preflight, health checks, gateway
routes and the scripted fault lanes keep their own policies. At finish, the
campaign recounts direct retries from the sealed primaries and their traces.
An unreported token total on a replaced error stays unknown in the retained
measurement. The direct oracle requires usage on all other responses and checks
the sum of reported tokens and the actual turn count against the frozen caps.

Run `python3 tests/scripted_direct_retries.py --pi /path/to/pi` with the newest
reviewed Pi in an offline ARM64 environment that allows loopback. The fixture
compares request counts, retry schedules, started replacements and assistant
stops for clean, dropped-stream, timeout-response, permanent refusal and
interruption cases. It checks the retry ceiling with delayed output and runs
recovered traces through the direct primary and finish accounting checks.
Live direct-route qualification requires a new approved
campaign and its own evidence. Keep the approved manifest, direct endpoint
settings, primary ledger, segment traces and any failed batch evidence together.

Campaigns use the shared host lease and registry by default. When that registry
is blocked by retained ownership or lacks headroom (the indexed campaign reserves
up to 845 records of the 8,192 limit for one release and 1,676 for two), pass
`--lock-file` to the indexed `freeze` with a fresh absolute path outside the
qualification root. The frozen
manifest records it, and every later phase and child command uses it through
`PI_LAB_LOCK_FILE`. A dedicated lease leaves the shared registry untouched and
still blocked for ordinary runs; resolve that separately with the owner tools.
Only on a dedicated lease does the campaign also run `registry-inspect`,
`registry-recover` and `registry-compact`; `freeze` prints them as
`registry_lanes`. On the shared lease that list is empty and the campaign does not
exercise these commands, because a compacted registry is refused by clients
released before compaction.
Keep dedicated leases out of `~/.local/state/pi-agent-test-env/` (for example in
`~/.local/state/pi-agent-qualification/`): on hosts that still use the legacy
`~/.local/state/pi-agentic-development/` directory, creating the new directory
switches the default lease and session store to new, empty locations.
Record the dated outcome, its cell counts, limits and lease choice in
`skill/QUALIFICATION.md`.

### Isolated owner-proof consumer

The source distribution also includes an experimental, standard-library-only
[isolated owner-proof consumer](tools/qualification/application_owner_consumer.py)
and its [closed policy compiler](tools/qualification/application_owner_consumer_policy.py).
Distribute its three source files as a separately pinned consumer artifact;
they are not part of the installed skill. The caller must already trust its
consumer bootstrap and independently approve the exact policy digest, complete
provider inventory, interpreter identity and bounded typed read closure.
The fixed worker requires a genuinely read-only provider filesystem. Its
`origins` mode observes loaded provider modules/resources without historical
reads; `replay` validates only the approved exact subject under the original
existing lease. Neither mode authorizes CLI validation, credential helpers,
application dispatch or admission. Preserve one consumer's selected-state memory;
new handles in the same process cannot erase it. The Python audit guard constrains
reviewed code and is not a sandbox for a malicious provider. Synthetic Linux
qualification does not qualify an operational macOS deployment or real cleanup.

## Review and merge

Several agents change this repository at the same time. Every change takes the
same path: a task, a branch, a pull request, a review of record and a merge.
Each task normally has its own branch and pull request; the batch described
below lets related tasks share them.

### What a pull request may touch

- One task, one branch, one pull request against `main`. A pull request changes
  only what its task names. A defect found outside that scope becomes a task of
  its own, not an addition to the pull request. Related tasks may share one
  branch and one pull request as a batch when each task keeps its own commit
  range and its own review of record and the pull request text lists each range.
- New commands are added as modules, not by editing the parser in
  `skill/scripts/pi_lab.py`.
- A pull request adds one changelog fragment and never edits
  `skill/CHANGELOG.md`; see [Changelog fragments and version bumps](#changelog-fragments-and-version-bumps).
- After a code freeze, until its campaign is finished, only documentation
  outside the campaign identity paths merges; see
  [Native qualification campaigns](#native-qualification-campaigns).
- Public text names no workstation, private project, internal identifier or
  personal path. It explains behavior, configuration, compatibility and observed
  limits, and does not record stale implementation status. Keep private plans,
  downstream handoffs, raw logs and evidence archives in the ignored
  `development/` directory or outside the repository. `.gitattributes` excludes
  retained internal history from `git archive`, but export exclusions do not
  hide files committed to the public repository.

### Review of record

An independent reviewer accepts the change against its acceptance criteria;
that acceptance is the review of record. The reviewer is never the author of the
change. The reviewer checks each criterion against its evidence, reads every
review submission and inline thread, including outdated unresolved threads, and
then accepts the change or requests changes. Valid findings are fixed and
tested; a rejected finding is answered with its evidence, and only threads whose
disposition the code and tests support are resolved. A push after acceptance
needs a new acceptance on the new head.

An automatic Copilot review is read when one arrives, and its findings are
handled like any other reviewer's. Its absence, or a quota or error notice in
its place, does not block a merge; neither is a review of record.

### Merge

A pull request merges only when, on its exact head:

- every required check is green. A pull request opened before a required check
  existed is rebased onto `main` first, so that the check runs on its head;
- the review gate passes with `--require-check ci-ok` and the review of record;
- no review is pending, no review requests changes and no thread is unresolved.

Run the read-only review gate immediately before the merge:

```bash
python3 skill/scripts/pr_review_gate.py --repo Denissvgn/pi-agent-test-env \
  --pr PR_NUMBER --head VERIFIED_HEAD_SHA --require-check ci-ok \
  --independent-review "REVIEWER AND WHERE THEY ACCEPTED THE CHANGE"
```

`--independent-review` names the review of record; the gate refuses to run
without it unless `--expect-reviewer` names a required reviewer. Stale heads, pending reviews, unresolved threads, requests for changes,
incomplete API evidence and failing or in-progress checks block the merge,
including a failed advisory Linux job that `ci-ok` tolerates. No
timeout or admin bypass turns them into a pass. Merge with a merge commit pinned
to the verified head, and keep the branch:

```bash
gh pr merge PR_NUMBER --merge --match-head-commit VERIFIED_HEAD_SHA
```

If the head changes, the checks, the review of record and the gate run again on
the new head. [The promotion procedure](skill/references/PULL-REQUESTS.md)
describes the gate's evidence.

**Needs a person:** changing repository settings, such as required checks or
branch protection, is done by a person.

## Changelog fragments and version bumps

A change that belongs in the changelog adds one fragment, `changes/<short-name>.md`
(see [changes/README.md](changes/README.md)). Its first line is `kind:` followed by
`added`, `changed`, `fixed`, `removed`, `security` or `upgrade-note`; the rest of the
file is the text as it should read. Pull requests do not edit `skill/CHANGELOG.md`,
so concurrent pull requests do not conflict over the changelog.
Check fragments with `python3 tools/assemble_changelog.py --check`; it writes nothing.

Release preparation runs these commands in order from the repository root, after
the release's code is final:

```bash
python3 tools/bump_version.py X.Y.Z
python3 tools/assemble_changelog.py --version X.Y.Z
python3 skill/scripts/export_skill.py --manifest-only
python3 tools/bump_version.py --check
python3 tools/check_package.py --source skill
```

`bump_version.py` takes the version from `skill/skill.json` as the reference. It
refuses when the listed places disagree, and it rewrites only the live places it
lists. Dated campaign results and records of earlier releases keep the version they
were recorded under. `assemble_changelog.py` inserts the new top entry above the
existing entries, groups the fragments by kind, puts `upgrade-note` text under
"Upgrading from <previous version>" and deletes the fragments. `--manifest-only`
writes `skill/MANIFEST.sha256` and nothing else. Run it after the changelog is
assembled, because the manifest covers `skill/CHANGELOG.md`.

A pull request that changes files under `skill/` regenerates
`skill/MANIFEST.sha256`, because CI's Linux jobs check it strictly:

```bash
python3 skill/scripts/export_skill.py --manifest-only
```

Other pull requests leave `skill/MANIFEST.sha256` alone.

On a merge conflict in the manifest, regenerate it from the merged tree instead
of merging its lines.

## Release

The [opt-in parallel-agent design](docs/design/parallel-agents.md) sets the fixed
verification order; serial execution remains the default. Schema-2 selection (parallel
trials, stable in their qualified scope) requires its documented cohort, resource and qualification contract.

Build release artifacts from the final reviewed tree and preserve published
tags and assets when shipping a corrective patch version. A publishable build
refuses a stale `skill/MANIFEST.sha256`; a `--candidate` build computes the
manifest from the tree it packages:

```bash
python3 tools/build_release.py --output-dir /tmp/pi-agent-release
python3 tools/verify_release.py --archives /tmp/pi-agent-release \
  --report /tmp/pi-agent-release-verification.json
```

The extracted-source maintainer suite has a finite 900-second budget by default.
Use `--test-timeout-seconds` to select 60..3600 seconds for the verification host;
the report records that budget. CI and the release workflow use 3000 seconds for the full suite.
`--test-processes N` runs the suite of the extracted source in N processes.
A timeout remains a failed verification and retains captured stdout/stderr. It does not skip
tests or change runner budgets.

Choose a fresh output directory outside the skill, tests and publishing tools. The build emits five skill
layouts, a clean source archive and `SHA256SUMS`. It retains all runtime assets and
excludes plans, backlogs, development reports, stored test output and earlier
distributions. Source archives include the maintainer tests and publishing tools;
skill archives contain only the installable skill.

A release build refuses unless the first `## ` entry in `skill/CHANGELOG.md`
names the `skill.json` version, so archives can never reuse an already published
version name for different bytes. For candidate verification before the version
bump, pass `--candidate`; its output and the verification report record
`"publishable": false`. Before tagging, confirm the version is new on the remote
with `git ls-remote --tags origin "v<version>"`; local clones can lack newer tags.

Archives are byte-reproducible from the same tree: members carry a fixed time
(`SOURCE_DATE_EPOCH` when set, otherwise 1980-01-01) and explicit Unix modes,
so file timestamps and checkout times do not change `SHA256SUMS`.

Verification safely extracts every layout, checks complete manifests, versions,
permissions and resource hashes, runs the pinned official validator on all five
named skill roots, then runs the maintainer suite against extracted package
bytes. It checks the complete extracted inventory before and after execution.
The report is separate from published files and records actual observed results.
Public release text is self-contained and links to no workstation path, private
project or internal evidence.

Changes to package or runner bytes require fresh archives and experiments; dated
model evidence cannot be restated under a new runner identity.

Preparing artifacts does not publish, push, tag or change global installations.
**Needs a person:** a person publishes the release, which creates its tag; see
[Publish](#publish).

## Publish

The workflow `.github/workflows/release.yml` drafts a release; the owner
publishes it. It runs only when dispatched, with `ref` (the full SHA of a commit
of `main`), `dry_run` (default true) and an optional `compare_tag`:

1. `guard` runs `tools/release_guard.py`. It refuses, naming each unmet
   condition, unless `ref` is an ancestor of `main`, `bump_version.py --check`
   passes, the top changelog entry names the version in `skill/skill.json`, no
   changelog fragment remains and the tag `v<version>` does not exist on the
   remote. Try it locally before dispatching:

   ```bash
   git fetch origin
   git ls-remote --tags origin > /tmp/remote-tags.txt
   python3 tools/release_guard.py --ref "$(git rev-parse HEAD)" --tags /tmp/remote-tags.txt
   ```

2. `ci` runs the CI workflow on `ref`.
3. `build` builds the seven assets (five skill archives, the source archive and
   `SHA256SUMS`) on Ubuntu with `tools/build_release.py`, verifies them with
   `tools/verify_release.py` and checks the checksums.
4. `attest` records build provenance for the archives and `SHA256SUMS`.
5. `draft`, which a dry run skips, creates the draft release `v<version>` that
   targets `ref`, with the changelog entry of the version as its notes and the
   seven assets, then downloads them again and checks the checksums. It is the
   only job that may write to the repository. A draft creates no tag.

With `compare_tag`, the job `compare` builds that published tag with the tag's
own build tool and reports, for each asset, whether its checksum equals the
published one. A difference is reported, not a failure.

No job publishes a release or creates a tag. **Needs a person:** the owner reads
the draft and publishes it, which creates the tag `v<version>` at `ref`. A
published release is never replaced: its tag and assets stay as they are, and a
correction ships as a new version. The workflow refuses a version whose tag or
release exists.

Attestations go to a public log that cannot be corrected, so a dry run attests
only a prepared commit, which the guard enforces. A new release's dry runs
happen in its release-candidate step, after its preparation is merged: dispatch
with `dry_run` true and `compare_tag` set to the last published tag, check the
results, then dispatch again with `dry_run` false.
