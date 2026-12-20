# Parent harness installation and discovery

The package name and entry file are `pi-agent-test-env/SKILL.md`. Install the entire
`skill/` directory from this repository, including scripts, runtime, assets,
examples, docker and references. Repository root is not the skill root.

## Documented discovery locations

Primary documentation reviewed 2026-10-07. These are documented recipes, not
claims that the installed harness discovered this revision. Actual version-scoped
qualification is described separately below.

| Parent | Workspace skill root | Personal skill root | Explicit selection |
|---|---|---|---|
| Codex CLI / IDE | `.agents/skills/pi-agent-test-env` | `~/.agents/skills/pi-agent-test-env` | `/skills` or `$pi-agent-test-env` |
| Claude Code | `.claude/skills/pi-agent-test-env` | `~/.claude/skills/pi-agent-test-env` | `/pi-agent-test-env` |
| Antigravity 2.0 / IDE | `.agents/skills/pi-agent-test-env` | `~/.gemini/config/skills/pi-agent-test-env` | `/pi-agent-test-env`; IDE Customizations |
| Antigravity CLI | `.agents/skills/pi-agent-test-env` | `~/.gemini/antigravity-cli/skills/pi-agent-test-env` | `/skills` or `/pi-agent-test-env` |

Sources: [OpenAI local skills](https://learn.chatgpt.com/docs/build-skills),
[Claude Code skills](https://code.claude.com/docs/en/skills),
[Google Antigravity skills](https://antigravity.google/docs/skills).
Codex follows skill symlinks. Claude also documents symlink support. Antigravity
link discovery remains subject to actual version qualification; a complete copy
is an alternative. Restart a harness if its skill list has not refreshed.

## Safe project installation from source

Use the exporter from the repository, selecting a disposable or intended project:

```bash
python3 skill/scripts/export_skill.py --output-dir /tmp/pi-agent-packages \
  --install codex --target-dir /path/to/project
```

Choose an output directory outside the canonical skill package. The package root
and its descendants, including relative, symlink and filesystem case aliases,
reject with exit 2 before manifest writes, directory/ZIP creation or installation.
The default package-parent directory and explicit parent/sibling outputs remain
supported. Existing generated files are preserved when a destination rejects.

Replace `codex` with `claude` or `antigravity`. `all` reports each target; Codex and
Antigravity share the same workspace skill root. The project must already exist.
The installer links the repository's **skill/** directory, so keep that checkout
available. It reports `created`, `already-correct`, `conflict` or `failed`, and
exits nonzero for any conflict/failure. Existing real directories, files, unrelated
links, broken links and commands survive. Linked parent directories are refused.
Claude's optional legacy command is created only after its skill succeeds.

`--install-only` (with `--install`) links the skill and writes no `MANIFEST.sha256` and
no archive, so the checkout and the output directory stay byte-identical. It needs
`--target-dir` naming the project explicitly; a target that is the checkout root, the
skill source, or a folder inside either (also through a link, `..` or another letter
case: the folders are compared, not their spelling) is refused with exit 2 before anything
is written. An empty `--target-dir` is refused too. Besides the link, `claude` also writes its command file
(`.claude/commands/pi-agent-test-env.md`) into the target project, as `--install` does.
A missing target project is reported in one line and nothing is created.

`doctor` checks the installed package against its `MANIFEST.sha256` (`package-integrity`):
a release archive or an unchanged copy passes, a changed, missing or extra file is
named (a directory that cannot be read is named once, not once for each file in it),
and this project's own Git checkout is reported as a development checkout and not
compared: every pull request that changes `skill/` regenerates the manifest, but files
being edited differ from it until then. Files a run creates, such as `__pycache__`, are
not package files and are ignored. `doctor` also names the state, configuration and
results directories in effect (`state-directory`) and warns when the earlier name is in
use or both names exist; the next section says what each case means. Neither check
changes doctor's exit code, and doctor never writes into the package or creates the
directories it names.

There is no automatic replacement/update option. Review the old destination,
move it to a backup yourself only with authorization, then repeat installation.
A correct link points to live checkout content; it does not freeze a version.
No command here changes global configuration automatically.

### Earlier and current names

The per-user directories were renamed from `pi-agentic-development` to
`pi-agent-test-env`. Never rename, move or delete either directory, and never create the
current-name directory by hand: the host registry and the run records hold absolute paths,
so a renamed directory blocks every run with `host-registry-unsafe`, and an empty
current-name directory takes over. The state directory is `~/.local/state/<name>`, the
configuration directory `~/.config/<name>/environment`.

- **Only the earlier state directory, with a `runs` directory in it:** nothing needs doing.
  The lease, the host registry, the sessions and the runs stay there through any number of
  runs.
- **Only the earlier state directory, without a `runs` directory:** the next command that
  creates a run directory (`run`, `smoke`, `preflight` and `browser-check` do) creates
  `~/.local/state/pi-agent-test-env/runs`. From then on the lease, the host registry and the
  sessions are those of the current name, and the confirmed session and the earlier
  registry are out of sight. Once, before that command, run
  `mkdir -m 700 ~/.local/state/pi-agentic-development/runs` (mode 0700, as the tool makes
  its own directories). Afterwards no command moves anything.
- **Both state directories:** the current name is in use. The sessions, the lease and the
  host registry of the earlier directory are not consulted, so a container or an unreleased
  record that an earlier run left behind is not seen by the next run. Older sessions are
  reached with `PI_LAB_STATE_DIR` naming the earlier directory (it moves neither runs nor
  the lease). What an earlier run left behind is reached with the earlier lease, as
  `--lock-file`, and the runs directory that holds the run's evidence, as `--results-dir`.
  A run made while the earlier directory had a `runs` directory has both in the earlier
  directory. The run that created the current-name `runs` directory has its evidence there
  and its lease in the earlier directory. If you do not know which, use each directory in
  turn: a run that is not in the directory is not found.

  ```bash
  E=~/.local/state/pi-agentic-development   # the earlier directory, and its lease below
  R="$E/runs"                               # or ~/.local/state/pi-agent-test-env/runs, see above
  python3 "$SKILL_DIR/scripts/pi_lab.py" registry-inspect --lock-file "$E/operation.lock"
  python3 "$SKILL_DIR/scripts/pi_lab.py" leftovers --results-dir "$R" --lock-file "$E/operation.lock"
  python3 "$SKILL_DIR/scripts/pi_lab.py" cleanup --run ID --results-dir "$R" --lock-file "$E/operation.lock"
  python3 "$SKILL_DIR/scripts/pi_lab.py" cleanup --run ID --results-dir "$R" --lock-file "$E/operation.lock" --yes
  ```

  `registry-inspect` only reads. `leftovers` lists the containers of runs that no supervisor
  holds. The first `cleanup` is a preview that changes nothing; the second removes the
  containers by label and reconciles the earlier registry. `cleanup` refuses a run admitted
  under another lease, so it needs `--lock-file` every time. `status --run ID --results-dir "$R"`
  reads an older run.
- **Configuration directory:** it does not switch by itself. With only
  `~/.config/pi-agentic-development/environment` it stays in use, and saving and confirming
  the environment write there. With both, the current one is used and the environment saved
  in the earlier one is out of sight; `PI_LAB_CONFIG_DIR` naming the earlier `environment`
  directory reaches it.

## Archive installation

```bash
python3 skill/scripts/export_skill.py --output-dir /tmp/pi-agent-packages
```

Version comes from `skill.json`. The package version is 4.11.0. Emitted artifacts:

| Archive | Extraction layout | Extract into |
|---|---|---|
| `pi-agent-test-env-4.11.0.zip` | `pi-agent-test-env/SKILL.md` | Chosen skills parent |
| `pi-agent-test-env.zip` | Same universal layout | Chosen skills parent |
| `pi-agent-test-env-antigravity.zip` | Same universal layout | Workspace `.agents/skills` or chosen Antigravity personal skills parent |
| `pi-agent-test-env-claude.zip` | `.claude/skills/pi-agent-test-env/SKILL.md` plus optional `.claude/commands/pi-agent-test-env.md` | Project root |
| `pi-agent-test-env-codex.zip` | `.agents/skills/pi-agent-test-env/SKILL.md` | Project root |

Extract into a **new empty disposable directory** first, verify checksums there,
and inspect the destination for conflicts before moving the complete skill.
`unzip -n` into a populated destination can leave mixed versions; it is not an
update protocol. Example Codex staging:

```bash
STAGING=$(mktemp -d)
unzip /tmp/pi-agent-packages/pi-agent-test-env-codex.zip -d "$STAGING"
(cd "$STAGING/.agents/skills/pi-agent-test-env" && shasum -a 256 -c MANIFEST.sha256)
```

For an existing project, use the preserving installer above instead of overwriting
its configuration. All archives retain runtime/resources; copying SKILL.md alone
cannot execute this workflow. `skill.json`, `CODEX.md` and `CLAUDE.md` are package
reference metadata/guides, not independent skill discovery manifests. Do not copy
these files over a user's project instruction files.

## Legacy compatibility and evidence limits

Old `.codex/skills` installs are not the current Codex recipe. Antigravity documents
`.agent/skills` compatibility and IDE `~/.gemini/antigravity/skills` compatibility;
these legacy layouts are not emitted. Claude `.claude/commands` is the older
command format; the actual skill takes precedence if both share the same name.
Gemini CLI is a different parent and is not qualified by Antigravity evidence.
Successful extraction and direct Python execution do not prove harness discovery.
Unavailable versions remain unqualified; do not install software just to fill a
support table.

## Observed compatibility

| Parent | Actual observation | Scope |
|---|---|---|
| Codex CLI 0.144.6 | Enabled repo catalog entry and selected file content observed for the 4.0.1 entry | Workspace symlink; no automatic relevance selection or parent model turn |
| Antigravity CLI 1.2.9 and 1.3.1 | Workspace catalog and selected content observed for earlier 3.0.0/4.0.0 entries | 4.0.1 catalog/content was unqualified: the authorized UI could not access the interactive CLI; the current package has no new discovery qualification |
| Claude Code | Documented installation/archive layout | CLI discovery unqualified; Claude desktop is a separate product |
| Antigravity app / IDE | Documented layout | Native GUI discovery unqualified |

Direct installed-relative Python help, clean/repeated installation and refused
conflicts are separate from catalog/content observation. Version/help output does
not prove discovery. No package installer changes global skills or runs a parent
model turn. The entry retains standard name/description frontmatter; structural
validation of each named extracted root is part of publishing verification.

Historical observations keep their exact entry hashes, versions and dates.
Repackaging or a changed description/body does not qualify new discovery behavior.
See [QUALIFICATION.md](../QUALIFICATION.md) for the supported execution scope.
