# Trust boundaries and operating rules

## Parent versus child

The parent host process controls Docker, reviewed plans, model credentials, image
selection, and evidence paths. The child Pi process is untrusted with respect to
project changes. It receives no Docker socket, no host home mount, no GPU access,
no privileged mode, no extra capabilities, and no writable root filesystem.

Every runtime container is started as [IMAGE-CONTRACT.md](IMAGE-CONTRACT.md#what-the-runner-does)
lists it, and an image must meet the clauses on that page. A capability probe is not an image
malware audit: use only images whose source/provenance you trust.

BuildKit is separate trusted parent infrastructure. Docker's docker-container
builder may require elevated host-managed privileges to build images; children
cannot address or invoke it. Review the Dockerfile/base image, keep the build
context minimal, and never supply project secrets as build arguments. The builder
has independent CPU/RAM/parallelism limits and is removed after use.

## Files and program execution

The mounts, the writable places and the `/tmp` tmpfs are listed in
[IMAGE-CONTRACT.md](IMAGE-CONTRACT.md#mounts). The boundary probe samples write denial at selected
root/system paths; it does not prove every possible operation is confined. The boundary stage
requires `/tmp` to take a file and to be mounted `noexec`, and `doctor --probe-image` reports the
check `tmp-writable` for the caller's uid and for uid 65534. Native bind behavior depends on the selected image/daemon; see [QUALIFICATION.md](../QUALIFICATION.md).

workspace-boundary.mjs adds write/edit lexical/realpath checks (workspace or
TMPDIR only) and a lexical Bash check that refuses commands writing under `/opt`.
Write and edit take plain paths: one that starts with `~` or `file://` is refused, and so is a name
when another spelling that Pi may open leads outside. Both checks judge a symbolic link by the place it
leads to, also when nothing exists there yet; the Bash check also looks at every step on the way. A path is
refused when nobody can tell where it leads: through a loop of links, through a link whose target is not
UTF-8 text, or beyond the 4,095 bytes that the system opens. A link in the workspace to a file under TMPDIR
is refused as well; name that file directly. The Bash check reads a command without running it, so
it does not see what the command itself changes, and some commands that write under `/opt` pass it.
`/opt/pi-control/outbox` is mounted writable, so for the outbox that check is
the only in-container guard. It is not general confinement: a script file or any
program the agent runs can write any writable mount. Path checks alone are not race-proof host patching.
Prompts are policy guidance, not isolation. Read-only stage workspace facts and
network mode come from effective Docker arguments; PI_OFFLINE disables startup
network activity, not inference or all external routing. No automatic destination
allowlist exists outside the `endpoint-only` network mode described below. Child
outbox telemetry/acks remain untrusted observations.

The Bash guard recognizes direct `python3 -c` and Python with a quoted here-document
for simple reads of literal paths. Use `open(...).read()` or import `Path` from
`pathlib` and use `read_text()` or `read_bytes()`. A snippet can print the data or
copy it with `open(..., "w").write(...)`, `write_text()` or `write_bytes()`. File
outputs and redirects must resolve into `/workspace` or the configured `TMPDIR`,
and the stage's mount permissions still apply. The guard checks both the
normalized path and the original spelling, following directory links before
interpreting any parent components (`..`) that come after them. It checks a relative
destination from the current directory, including after a literal `cd /path &&`.
Use an absolute writable destination when the working directory is under `/opt`.
Use `python3 -I` for `pathlib` imports so the working directory stays out of Python's
import search path. Computed paths, unquoted here-documents, script files
and more complex shell or Python expressions fall outside this check. They remain
subject to the ordinary guard, which refuses opaque Python from a protected
working directory.

A default run mounts a copied project, not the original. Review snapshot omissions:
the run prints one stderr line with the number of skipped paths by class, or none when
there is nothing to count, and records them under `copy` in `summary.json`. The snapshot
copies a relative link only when it resolves, in the copy, to a regular file of the
copy; it never copies a link that leaves the project, passes through another link or a
directory link, or points at a skipped file. `--include` can restore a path that a secret pattern skipped, such as
`.env.example`, but never `*.pem`, `*.key` or `id_*`, a version-control directory
or a path outside the project, and the record lists every include; the three name patterns
stay out below a restored directory too. A project path that cannot be read stops the run with
`project-unreadable`; only an entry that vanished while it was copied is skipped.

A protected path that is a link, or a directory that holds one, also protects what the link
leads to. Before the first agent starts the runner resolves each such link name by name, as the
container's kernel does (a link on the way is followed where it stands, and `..` leaves the folder
that the walk really is in), adds what the link names to the protected set
(`protected_inputs.link_targets`) and records what the way passes through
(`protected_inputs.link_passages`): every folder it enters, also one that it leaves again with
`..`, and every link in the middle of it. No link is followed after an agent has run. A passage
is not a protected path: an agent is not told about it and may change the other files in such a
folder. After the agents, and before and after each check, the runner compares only whether each
passage is still what it was (a folder that can be listed and entered, a link with the same text).
If one is not, the protected inputs count as changed. `apply` refuses any change that would alter
the way in the project, also with `--allow-failed`. This finds a change after the fact; it does not
stop an agent from making one.
A link that leads out of the project adds nothing: the default project copy does not keep it.

The protected-input comparison records directories at and below protected paths, even when they are
empty. It detects their addition and removal. It also detects additions, removals and replacements
of special entries such as FIFOs and sockets using filesystem metadata. In historical records from
4.12.0, the protected path inventories cover files and links, with link passages recorded separately.
An `unchanged` result from those records has that scope.

4.11.0 does not protect link targets at all. An earlier, unreleased form of this protection
worked out the target from the text of the link and compared the target only. An agent could
lock, delete or replace a folder on the way of the link: the checks then read nothing, or the
agent's own file, and the run counted the protected inputs as unchanged. Where a link passed
through another link, which the default project copy leaves out, the recorded file could be
another one than the link led to, so that a change of the real one counted as no change either.
Both are fixed. A run record without `link_passages` comes from a run that had none, or from a
runner that did not compare them: there `unchanged` says nothing about the way of a link.

An explicitly selected in-place run checks the complete mounted tree before any
writable project stage. Metadata inspection rejects symlinks (including dangling
links), multiply linked regular files, and inspection/enumeration failures, even
inside excluded or secret-looking directories. It opens directories without
following links and accepts normal directory link counts. Snapshot exclusions,
user `--exclude` patterns and filtered change-inventory exclusions do not narrow
admission. This checks the admitted tree under the cooperating-writer host lease;
it does not protect against arbitrary concurrent hostile host mutation. File
contents are not read by this scan, so it is not a secret scanner.

Do not add `/`, host home, model-server data volumes, Docker sockets, host PID/IPC,
`SYS_ADMIN`, or `--privileged` to repair a failing test. Do not run the parent as
root; the runner rejects UID 0. Numeric UID/GID must have access to the staged files
on the Docker daemon host. Mac Docker Desktop bind permissions still need testing.

Built-in/discovered extensions, skills, themes, prompt templates, and context files
are disabled in children. Project trust is not itself a filesystem boundary.
Arbitrary Bash and application code still run inside the container; an enabled tool
can modify any writable mounted project file. A read-only reviewer has a read-only
project plus its own fresh writable `/pi-state` mount outside the host project. Read-write agents have the
entire snapshot, not only their `cwd`.

### Defaults from files and the environment

Nine options can be stated once: `--image`, `--platform`, `--profile`, `--resources`, `--host-gateway`,
`--results-dir`, `--network`, `--exclude` and `--session`. Their values come from these layers, the highest
first: what was typed on the command line (also when it equals the built-in value); the variables
`PI_LAB_IMAGE`, `PI_LAB_PLATFORM`, `PI_LAB_PROFILE`, `PI_LAB_RESOURCES`, `PI_LAB_HOST_GATEWAY`,
`PI_LAB_RESULTS_DIR`, `PI_LAB_NETWORK` and `PI_LAB_SESSION` (an empty variable counts as unset); the file named
by `--config` or, when that is not typed, by `PI_LAB_CONFIG`; the project file `pi-lab.json` in the current
directory; the user file `defaults.json` in the directory of the saved environment (the one `env path` shows);
and the built-in value. `pi_lab.py defaults show [--format json]` prints each key with its value and where it
comes from, `run --dry-run` prints the same under `run.defaults`, and `summary.json` and `result.json` of a run
(also the report of `preflight` and `browser-check`) record it under `cli_defaults`, with the path and the
SHA-256 of every file that was read and, for a resource policy that a layer named, of the bytes that were used (a typed
`--resources` is read where it is used, as before, and has no digest). A session id is not written
into a record: it says only that a session was set and from which layer (`defaults show` prints it). `exclude` is not last-wins: the patterns of all layers are added, and
the record says which layer each pattern came from. A missing user or project file is not an error; a file
named by `--config` or `PI_LAB_CONFIG` that does not exist is, also when every key is typed and the file is not read.

A defaults file is a JSON object with `"schema": 1` and the keys `image`, `platform`, `profile`, `resources`,
`host_gateway` (true or false), `results_dir`, `network`, `exclude` (a list of patterns) and `session`. A
relative path in a file is taken from the directory of the file. In the user file and in a config file,
`resources` may instead be the name `bundled:low-impact`: the bundled low-impact limits of the copy of the skill
that reads the file (a file of that name is written `./bundled:low-impact`). The file is opened without following a link
(a link is refused, also in the config option; if your dotfile manager links `defaults.json`, name the real file
with `PI_LAB_CONFIG` or `--config`: the link at `defaults.json` is then left alone, and that also works when a
directory above the real file is a link; naming any other file does not excuse the link), must be a regular file of this user that other users cannot
write, and may be 64 KiB at most. An unknown key, a wrong type, a repeated key or a value that cannot be what
the option takes is refused with `invalid-defaults`; the message names the file and the key and never quotes
the value, except that for a resources file that is missing, cannot be read, is not a regular file or holds no valid policy it quotes the path; `doctor` alone goes on with the built-in and typed values and shows the refusal as its failed check `defaults`. A file is read once and what was read is what is used: a resource policy that a layer names is read
when the defaults are applied, checked, and handed on to the command, so a file that is replaced while the command
waits for the host lease changes nothing. A command reads no file at all when everything it could take from a file
is typed: with `--results-dir` typed, `status`, `steer`, `cleanup`, `extend-budget`, `patch-session`, `diff`,
`apply`, `leftovers` and `runs` go on although the user file is broken. Without it they need the file to know the
directory, so a broken user file stops them, as it stops every command with an option that was not typed (a command
that takes `--exclude` always reads the files). A project file is opened only by the commands that take
`--profile`, `--resources` or `--exclude`. What is not checked: a file that its own group can write, access control lists, and the
directories above the file; the user file lies in your own configuration directory, so keep that directory
yours. A file that other users can write is refused with the command that repairs it, written for a shell with
the name quoted; a name that cannot be written on one line gets no command.

**The project file comes with a project and may be somebody else's.** Clone a repository, change into it and
run this tool, and its `pi-lab.json` applies. It may set only `profile`, `resources` and `exclude`: it cannot
choose the image (whose programs the image probe executes), the platform, the network, the results directory,
`host_gateway` or the session, and a project file that names one of those is refused. What it still can do
is bounded and shown:

- `resources` must name a file that lies inside the project once links are resolved. It is opened without
  following a link, like the prompt file of a plan, must be a regular file of at most 64 KiB and a valid
  resource policy, and may ask for no more of the host than the built-in limits (2 CPUs, 4 GiB, 256 PIDs,
  2 jobs, a build of 2 CPUs, 4 GiB and 2 parallel steps, and half of the Docker allocation): a project can
  lower what a run may use, never raise it. The time limit of a build (`build.timeout_seconds`) is not
  compared: it is not an amount of the host, a build with less CPU needs more time, and a policy never
  exceeds 14400 seconds. Of the policies in `assets/resources`, a project may name copies of `balanced.json`
  and `low-impact.json`; it may not name `browser.json` or `indexed-workers.json`, which allow 512 PIDs
  where the built-in limit is 256 (copy such a file into your own place and name it with `--resources`, in
  the environment or in your own defaults file instead). A policy that you name yourself (typed, in the
  environment, in your own files) is not bounded, as before. The project's file is above your user file in the order,
  so it can replace a resource policy that your user file names with another one within those limits; type
  `--resources` to keep yours. The file is checked only when it wins.
- `exclude` hides files from the copy of the project that the agents work on and that the checks run in. Every
  pattern is listed with its layer in the record, one line on the terminal says how many came from which layer
  and names the project file when it contributes, and the copy reports what it skipped as always. Patterns are matched against file names only.
- `pi-lab.json` applies to the project it lies in. It is looked for in the current directory only, never in a
  parent. With `--project` naming another directory it is not used, and a note says so; nobody reads a file in
  that other directory either. In your home directory and in `/` no project file is read.

A command that takes no project key (`status`, `runs`, `diff`, `apply`, ...) does not open it. A compiled
plan fixes its image, platform, profile, resources, network and `host_gateway`: a default from any layer never
changes them (the one exception, the saved host mapping, is under "The host mapping" below), and `args._explicit_options`, which the check of a compiled plan uses, lists what was typed
only. Experiments and every other caller that builds its own arguments read no layer, and neither do the `env`
and `experiment-*` commands, which keep reading `PI_LAB_SESSION` as before; a session id from a file is used
by `doctor`, `preflight`, `smoke` and `run`.

**The host mapping.** `host_gateway` has a source of its own that is not a defaults layer: the mapping that `env save
--host-gateway` stores with the saved environment. It counts only where it counts without defaults (`run`, `smoke` and
`preflight` that take their endpoint from the saved environment, not with `--endpoint`; also a compiled plan that takes
it, and an experiment of the saved environment, which reads no layer: a compiled plan fixes `host_gateway` against every layer, so a
`false` in a file does not switch the mapping off there, and `host_gateway` stays under `fixed_by_compiled_plan` while the record
names `saved-environment`), and it is applied in one place
(`lab_env.use_saved_host_gateway`) that the record, the terminal line, the dry run and every launch follow. The order is:
built-in value, saved environment, user file, config file, `PI_LAB_HOST_GATEWAY`, `--host-gateway` (a project file may not
set it). So `host_gateway: false` in a file, or `PI_LAB_HOST_GATEWAY=0`, switches the saved mapping off for a command, because
the mapping widens what a container reaches and must be possible to withdraw; `true` in a file switches it on without saving
it. A flag cannot be switched off on a command line, so there `PI_LAB_HOST_GATEWAY=0` is the way. When the saved endpoint
names `host.docker.internal` and a default has switched the mapping off, a failed preflight says so. The record names the
effective value and its source: `saved-environment` when the saved mapping is what applied, and `indexed-inference` for a run with
`--inference-env` or a schema-2 plan, which gives itself the mapping because its gateway network needs it, whatever a default says. Under `PI_LAB_NO_DEFAULTS=1` the
saved environment keeps its meaning (it is no defaults file); the campaign tools pass their endpoint as a file, call
`resolve_endpoint_path` only to read it, and the indexed campaign saves its own environment, without a mapping, in a private
configuration directory, so no launch of a campaign takes a maintainer's saved mapping.
The results directory means the same to every command that takes it: `run` writes there, and `status`, `diff`,
`apply`, `report`, `cleanup` and `runs prune` read, apply and delete there. `runs prune --yes` prints the directory and the
layer it came from on the terminal before it removes anything; with `--format json` stderr stays free of notes, as for
every command, and the document that it prints carries both: `results_dir` and `results_dir_source`.

**A campaign reads no defaults.** `PI_LAB_NO_DEFAULTS=1` turns the layers off for a command: no defaults file
(user, project or `--config`) and none of the nine variables is read, so only the command line and the built-in values
are left, and `--config` is refused. `PI_LAB_SESSION` keeps the meaning that it had before: it is read where a session is
used. An empty value counts as unset and any value but `1` is refused by a command that takes a default. The record
(`cli_defaults.no_defaults`) and `defaults show` say it, and a `PI_LAB_SESSION` that is in use is recorded as set. The campaign
tools in `tools/qualification` set it for every process that runs `pi_lab.py` (`pi_release.invoke` and `command`, `parallel.invoke`,
the environments of `checker_env`, which the indexed campaign uses), so that a maintainer's `defaults.json` cannot change what a
campaign launches. The processes that run only `docker`, or call the library in-process, read no defaults: only the command line of
`pi_lab.py` applies them.

| Key | Commands that take it |
|---|---|
| `image` | `doctor`, `ensure-image`, `preflight`, `smoke`, `run`, `browser-check`, `delegate` |
| `platform` | `doctor`, `ensure-image`, `preflight`, `smoke`, `run`, `browser-check`, `delegate` |
| `profile` | `doctor`, `ensure-image`, `preflight`, `smoke`, `run`, `delegate` |
| `resources` | `doctor`, `ensure-image`, `preflight`, `smoke`, `run`, `browser-check`, `delegate` |
| `host_gateway` | `ensure-image`, `preflight`, `smoke`, `run`, `browser-check`, `delegate` |
| `results_dir` | `preflight`, `smoke`, `run`, `status`, `extend-budget`, `steer`, `patch-session`, `browser-check`, `leftovers`, `cleanup`, `delegate`, `diff`, `apply`, `report`, `runs list`, `runs show`, `runs prune` |
| `network` | `preflight`, `smoke`, `run`, `delegate` |
| `exclude` | `smoke`, `run`, `delegate` |
| `session` | `doctor`, `preflight`, `smoke`, `run`, `delegate` |

`browser-check` always uses the browser profile. `ensure-image --pi-version X` without an image names the image
`pi-agent-tests:core-X`, and `ensure-image --reuse OLD` without an image, which gives the reused image the built-in
name, names it after the release that the image carries (`pi-agent-tests:core-0.87.1` for an image of Pi 0.87.1), so
that an image of another release never takes the name of the newest one. The form of a session id is judged where the
session is used, as it always was: a `PI_LAB_SESSION` that a command does not use is not judged, and an empty typed
value (`--session ""`) is kept as it is.
`env check` has its own `--image`, `--platform` and `--resources` and no default.

## Credentials and network

The inference key is taken from the parent environment or the host-side secret store
(`~/.config/pi-agent-test-env/secrets/`, permissions `0600`, directory `0700`, refuses symlinks)
and supplied as `PI_LAB_API_KEY` only to preflight/Pi. An exported variable takes precedence over
a stored key of the same name. Keys are never stored in project checkouts,
plan files, container CLI arguments, or chat transcripts. Status commands display only a truncated
SHA-256 fingerprint (`sha256:xxxxxxxxxx`), and none for a key of fewer than eight characters, which
could be found from it by trying every short key: they print `none: fewer than 8 characters`.
A child with Bash can read its own environment: plain
Docker is not a credential-withholding proxy. A short-lived inference-only key is
preferable. Setup/independent checks receive no forwarded model key, but use a
clean image because the runner cannot prove that no secret exists in image files.

A plan and an endpoint file may come from somebody else, so both reach only what they
need. A `prompt_file` stays in the directory of its plan, and a scorer asset in that directory or in
the project, once symbolic links are resolved (TEST-CONTRACT.md); `run` and the experiment commands refuse
another with `invalid-plan` before anything is copied. In an
endpoint file `${NAME}` in `base_url`, `host_base_url` and `model` is replaced by that
environment variable only when the name starts with `PI_` or ends with `_BASE_URL`,
`_HOST`, `_PORT` or `_MODEL`, never when the name says that it holds a credential, and
never when the value turns out to be the endpoint's key or an application credential of
the run. `api_key_env` names `PI_API_KEY` or a variable that ends with `_API_KEY` or
`_TOKEN`. A refusal has the reason `invalid-endpoint` and names the variable and the rule.
The saved environment and the catalog hold the values that were put in, so `experiment-prepare` and
`compile-application-plan` also refuse an endpoint in which a stored application credential of a plan occurs, for a
catalog entry with the reason `inference-configuration-secret`.

A name says that it holds a credential when it ends with `API_KEY`, `_TOKEN`, `PASSWORD`
or `SECRET`, or when one of its parts between underscores is `KEY`, `KEYS`, `TOKEN`,
`TOKENS`, `SECRET`, `SECRETS`, `PASSWORD`, `PASSWD`, `PASS`, `PAT`, `CREDENTIAL`,
`CREDENTIALS`, `AUTH`, `PWD`, `PASSPHRASE`, `APIKEY`, `SECRETKEY`, `PRIVATEKEY`,
`PRIVATE`, `BEARER`, `JWT`, `COOKIE` or `SESSION`. The parts do not count in a name that
ends with `_BASE_URL`, `_HOST`, `_PORT` or `_MODEL`, so `PI_AUTH_HOST` is expanded. Give a
variable for an address or a model id one of these four endings: a name that only starts
with `PI_` says nothing about its value.

`secrets status` without a name also answers for an environment that an earlier version
saved with another key name. It exits with 3, and its `refused` field says what to change.

One choice stays with the file: an endpoint file from somebody else decides which of your
variables that end with `_API_KEY` or `_TOKEN`, for example `GITHUB_TOKEN`, is sent to
which server. Read its `base_url`, `host_base_url` and `api_key_env` before you use it.

The runner's own requests to the endpoint follow no redirect, not even to the same host:
one that does would carry the key to the address in the answer. The reason is
`endpoint-redirected`, and the message names only the host of the target. Pi has its own
HTTP client, which this rule does not cover; the preflight stops a run whose endpoint
redirects `/models` before Pi starts. An endpoint that redirects only its chat requests is
not stopped: the runner leaves Pi's client as it is. Pi 1.5.2, 1.11.0 and 1.12.0, each tried with
two servers on 127.0.0.1 that differ in port, follow such a redirect to the other server: it
leaves out the `Authorization` header there, so the key is not sent, but on 307 and 308 it
sends the same request with the whole conversation, and on 301, 302 and 303 a GET; it takes
the other server's answer as the model's reply. Use an endpoint that does not redirect, or
`--network endpoint-only`, where another host cannot be reached.

`env save` refuses a loopback base URL. A host counts as loopback only in ASCII: a host with
another character, such as fullwidth digits (`１２７.0.0.1`), or with a space, a tab or a line
break in it, is a wrong host and is never taken for this machine.

Approval of a saved environment covers its endpoint: both routes, the model, the key's
name and the settings. `env save --host-gateway` is stored beside it, so changing only
that flag asks for no new approval; `env status` and the dry run show it. This is safe
within the trust the files already have: they belong to you alone (mode `0600`), and the
flag can only make the name `host.docker.internal` mean this host, which is what the
name says. It changes no address, and a container gets no route that it did not have.

The resolved inference key is redacted from captured stdout/stderr.
A key of fewer than eight characters is not: it occurs inside ordinary words, and
removing it there damages the trace. It stays readable in the local evidence, `run` and
`preflight` print one warning, and the record says `"redaction": "skipped_short_key"`.
The scans for credentials in plans, snapshots and emitted files skip such a key too. All
other secrets of the run are still removed. `secrets set` and `env save` refuse such a
key unless `--allow-short-key` is given.
Encoded/transformed credentials and arbitrary secrets in source files are not
comprehensively scrubbed. Session files inside the workspace may contain
sensitive content. Do not publish logs or
whole workspaces without review. Do not store keys in Git or screenshot them.

Agent containers need the selected model endpoint. With the default
`--network bridge` they retain ordinary network access: the model's shell tool can
reach every address the host can route to, and there is no destination allowlist.
`--network endpoint-only` (next section) removes that access. Setup/check network is off
unless both the plan and parent authorize it. `NO_PROXY=*` avoids routing local
requests through ambient proxies, but is not a firewall. A network-accessible model
server could expose tool execution or filesystem functions outside this container.
Constrain it with server permissions/proxy policy, or use a pure inference endpoint.
Local LLM server CPU/GPU/memory usage is outside the Pi-container quota.

### Network modes and `endpoint-only`

`--network` of `run`, `smoke` and `preflight` accepts `none`, `bridge` (the default),
`endpoint-only`, or the name of an existing user-defined Docker network. `host` and
`container:<id>` share a network namespace with the host or another container; they
are refused with reason `network-mode-refused` unless `--allow-host-network` is given.
`result.json` and `summary.json` record the choice under `network`, and every stage's
process record names its `network_mode`.

With `endpoint-only` the runner creates, for each run, one Docker network with
`--internal`, IPv6 off and the `macvlan` driver without a parent interface, and one relay
container from the run's image. The members of such a network reach each other; the engine
host is not on it, and it leads nowhere else. For this Docker needs its `macvlan` driver,
and on Linux the kernel modules `macvlan` and `dummy`. Where the network cannot be
created, or Docker does not report it as internal, with that driver, without a parent
interface and in `macvlan` mode `bridge`, the run is blocked with
`egress-not-contained`; no other kind of network is used in its place. The relay is
attached to that network and to the default bridge and runs `runtime/egress_relay.py`: it listens on one port of its
address inside the internal network, accepts connections only from that network and
forwards the bytes to the host and port of the endpoint's container route. It cannot
be told another destination. It does not parse, log or store the stream, so TLS stays
end to end and no key, prompt or reply is recorded; it prints only its listening
address, its one destination and connection counts.
It has the hardening options of every child container, 64 MiB of memory, IP
forwarding off, no published port and no key in its environment.

Agent and preflight containers are attached to the internal network only. When the
route's host is a name, they get a host mapping from that name to the relay and the
endpoint URL is unchanged. When it is an IP literal with http, the URL given to the
container has the relay's address in place of the host (so the HTTP `Host` header
changes), and the record says so. An https URL with an IP literal, and a loopback
route, are refused with `egress-route-unsupported`: use a host name. With
`--host-gateway` the relay, not the stage container, gets the host mapping. Setup
and check stages keep their own rule: no network by default, the default bridge with
`--allow-setup-network` or `--allow-check-network`.

Before any key enters a container, a proof runs without the key. A canary listens on
the default bridge. A control probe on the bridge must reach it. An inside probe,
started on the internal network with the network options of a stage container, must
fail to reach the canary, the bridge gateway (an address of the engine host) and, when
the engine assigned one, the internal network's gateway address, which nobody on that
network should own, must have no IPv6 interface, must
fail to resolve a public host name, and must reach the relay. A refused connection
counts as reached, and for the two gateway addresses so does a silent timeout. A missing route alone does not pass: for the same addresses the inside
probe also asks the internal network itself, with TCP and with UDP, and only the answer
that no member of the network owns the address passes. Silence, a refusal, a connection
or an attempt without a result fails. If the kernel does not permit the TCP attempt to an
unprivileged process, a stage cannot make it either; the two UDP attempts must
then still show that nobody owns the address. Any other result, or a proof
that cannot be completed, blocks the run with reason `egress-not-contained`; the
results are recorded under `network.proof`. If the engine's resolver answers for an
outside name on the internal network, or the control probe itself cannot resolve
one, stage containers are started with a resolver setting that sends such queries
to the relay, which has no resolver; the proof is repeated with that setting. If only a
TCP attempt was silent while both UDP attempts show that nobody owns the address, the
inside probe is repeated once; silence again blocks the run.
`doctor --egress-proof` runs the proof alone, with no endpoint and no key, as the
check `egress-containment`.

The relay, the canary, the probes and the network are labelled, registered in the
ownership registry and removed when the run ends, fails or is interrupted; absence
is confirmed by a query for their label. What a killed supervisor leaves behind is
reconciled at the next admission under the same host lock. If the supervising process
of any run is killed outright, a running stage can go on using the model until its own
time limit, and longer if a tool in the container interferes with that limit; run
`cleanup` for that run at once. A relay that exits
during a stage is recorded in that stage's process record, and no further agent or
preflight stage is started.

Limits. The mode restricts where a container can connect; it does not inspect what
is sent to the endpoint. A model with tools can still send the inference key, project
content or anything else it can read to the endpoint, and the endpoint server's own
features remain its own exposure. The relay connects to whatever the route's name
resolves to from the relay, so name resolution on the engine host is trusted. A
redirect to another host cannot be reached. The relay reaches the endpoint from the
default bridge, so a model server that is reachable only on another user-defined
Docker network cannot be used with this mode. The relay leads to one address and port:
other services that the endpoint's server offers there are reachable too. Besides that
port, the relay container's own kernel answers a stage on both of its addresses, the one
on the internal network and the one on the default bridge: it answers pings and refuses
connections, and forwards nothing. The proof
shows the observed behaviour of the running Docker engine at the start of the run, for
the addresses named above and over IPv4; it does not try every address of the engine
host, it does not show where else a network of another driver or with a parent interface
would lead, which is why those are refused by what Docker reports about the network, and
it cannot show what a member of the network receives without answering. It is
not a guarantee against defects of the engine or the kernel, and the engine host and
daemon are trusted.
A serial experiment with direct endpoints (schema 1) can select the mode as `execution.network`; each trial then
starts and proves its own network. The mode is refused with reason `feature-conflict` for
`--inference-env` and indexed or parallel execution, compiled application plans and
native tool budgets, which manage their own networks.

Status. The mode is new in 4.11.0. That version used an internal bridge network, on which
the engine host is a member, and its proof accepted a missing route; its separation from
the engine host was weaker than this page said. Do not rely on the mode in that version. The
network and the checks described here replace it. They are covered by offline tests with
a synthetic Docker engine. With a real engine, the proof passed and removed what it had
created on Docker Desktop for macOS (engine 29) and on GitHub's hosted Ubuntu 24.04
runners, ARM64 and AMD64 (engine 28.0.4). A preflight and runs against a stub HTTP server, the cleanup
after an interrupted run and a failed proof were exercised on Docker Desktop for macOS
only. The mode has not yet been exercised on the minimum supported Docker version or in
a run with a real model, and it is not part of the qualification campaign's cells. On every host the per-run proof
decides; treat a host where `doctor --egress-proof` has not passed as unproven.

### Scoped application credentials

Version 4.1.0 admits named application keys on individual agent stages through
`application_secrets`. Only the assigned worker and its continuation segments
receive those `PI_APP_*` variables. The owner-only host store remains outside
snapshots and evidence; setup, preflight, image probes and independent checks
receive no application values. Missing/insecure entries and inference-key reuse
fail closed before Docker dispatch. Credential-bearing plans require snapshots;
`--in-place` is unsupported.

Capture redacts all admitted application keys and the inference key (unless it has fewer
than eight characters, see above), including JSON-escaped forms. Sensitive emitted prompt/configuration files are not retained.
Raw sessions, resume copies, temporary runtime data and outbox are removed at
stage end after confirmed container cleanup. Shared snapshots are scanned before
later stages/checks; contamination or unknown coverage discards the snapshot and
blocks further dispatch. Uncertain cleanup quarantines the private run. Crash
recovery purges registered sensitive material only after independent owned-writer
cleanup. Operator-owned store entries require explicit clearing and server-side
revocation after the campaign.

A worker with Bash can read and disclose its own key, including to the model or
network. Exact capture redaction does not scrub arbitrary transformations or
provide credential withholding, a firewall or forensic secure erasure. Live
application/Pi qualification remains separate from offline regression coverage.
See [APPLICATION-CREDENTIALS.md](APPLICATION-CREDENTIALS.md) for the exact schema,
terminal commands, ownership, bounded scanning, retention and recovery rules.

## Acceptance evidence and tampering

Plans and evidence are kept outside the workspace mount. Runtime helpers and the
current stage's task/config are mounted read-only. Protected-path hashes detect
final modifications of tests/specs; they are not immutable mounts during agent
execution and do not protect against all adversarial dynamic code loading.

A sophisticated adversarial implementation can make a visible test pass without
satisfying its spirit. For higher assurance keep acceptance oracles, data, harnesses,
and expected results outside the writable project; validate test counts and review
the actual diff. JSONL is execution evidence from the Pi process, not cryptographic
attestation from the LLM server. No generated claim is an independent verifier.

The runner's PASS does not parse the reviewer's prose as approval. A reviewer can
find a defect while mechanical checks pass. The parent must inspect findings and
report unresolved ones instead of automatically merging.

## Seccomp profile of the containers

Every container that the runner starts names Docker's built-in seccomp profile
(`--security-opt=seccomp=builtin`); the browser policy below replaces it. Earlier
versions, including 4.11.0, used the daemon's default, which is no filter on some
installations, among them several versions of Docker Desktop before
[4.42.0](https://docs.docker.com/desktop/release-notes/#4420). There a container had
fewer kernel restrictions than intended, and no network mode controlled AF_VSOCK
sockets. A profile that the daemon has of its own, also a stricter one, is not used by
these containers. `doctor` shows in `docker-seccomp` what the daemon reports, and a run
prints one note when that is not the built-in profile. Without seccomp support in the
kernel the option has no effect: `doctor` warns, and `--network endpoint-only` is refused.
The containers that BuildKit uses to build an image are BuildKit's own.

On AMD64, Docker's built-in profile does not stop a 32-bit program from opening AF_VSOCK
sockets, which no network mode of this tool controls. Use Docker Engine
[29.8.0](https://docs.docker.com/engine/release-notes/29/#2980) or later with AppArmor or
SELinux, or on Windows Docker Desktop
[4.98.0](https://docs.docker.com/desktop/release-notes/#4980) with WSL 3.0.3 or later
([CVE-2026-112917](https://www.cve.org/CVERecord?id=CVE-2026-112917)). `doctor` shows it in
`docker-vsock`, and a run with `endpoint-only` prints a note; nothing is refused. The
check reads the engine version and its security options. It does not see the WSL version,
or an SELinux policy that is too old for the rule, see
[Docker's page about seccomp](https://docs.docker.com/engine/security/seccomp/). The CVE
names the LinuxKit backends of Docker Desktop as unaffected; the warning stays there.

## Explicit sandboxed browser policy

`--browser-sandbox-policy chromium-userns` selects a pinned deny-by-default
seccomp profile for native ARM64 browser containers. It admits exact Chromium
USER/PID/NET clone/unshare operations and chroot inside its user namespace,
without granting outer capabilities, host IPC/network namespaces, a writable
root or an unconfined profile. This expands permitted kernel operations for every
process in that container, including Bash, so it is an explicit security-policy
choice. The default remains Docker's built-in policy; failures never trigger automatic
fallback. Profile hash and source are frozen/rechecked before dispatch.

Chromium admission must observe Namespace, PID/network namespaces and seccomp-BPF
active on its own diagnostic page. Host/kernel/LSM restrictions may still block
startup. The model-free browser-check gate supplies no credentials. Frozen
campaigns require reviewed admission of the new policy and fresh qualification;
blocked results remain blocked. See [BROWSER.md](BROWSER.md) and the
[exact policy delta](../assets/security/README.md).

## Browser exceptions

Default Chromium sandbox remains enabled. Do not automatically add `--no-sandbox`
or unsafe SwiftShader after an error. Explicit opt-ins are only for trusted local
fixtures and weaken the browser's own boundary. Docker isolation remains, but
browser code can access resources available inside that boundary. Never treat
arbitrary websites or unreviewed model-generated HTML as safe merely because it is
served from localhost.

## Recovery and residual limits

Host limits serialize cooperating runs, not other tools/users. Timeouts and log
limits kill/remove child containers; hard-killing the parent can leave an orphan.
Inspect the specific managed container/builder before deleting it. Do not prune
unrelated images, volumes, or model caches. Input snapshot and captured logs are
bounded, but generated disk usage is not quota-controlled. Use a VM/volume quota
for adversarial execution or strict disk isolation. Containers are not a proof
against kernel/runtime vulnerabilities.

Upstream guidance:
- https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/security.md
- https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/containerization.md
- https://docs.docker.com/engine/containers/run/
- https://docs.docker.com/engine/storage/bind-mounts/

## Parent control storage

Every stage uses a fresh UUID control directory under the parent run, outside
the project and every writable runtime source. Task, endpoint, challenge and
inbox are mounted only at `/opt/pi-control` read-only. The outbox leaf is the
only writable submount there; no parent write uses its contents as a destination.
Runtime state is allocated once outside the project and mounted at `/pi-state`.
The parent never reinitializes a previous child's runtime or outbox. Docker argv
construction performs no source creation/chmod. Project `.pi-runtime` and
`.pi-lab` entries cannot redirect these sources; the old workspace aliases are
removed. Parent JSON records use atomic replacement and reject leaf symlinks.
Permission/setup failures stop the flow. Legacy ambiguous control mutation and
unsafe legacy patching fail explicitly rather than using ambiguous old controls.

Offline regressions prove host sentinel preservation and mount construction.
Actual Docker Desktop bind/mount behavior must be checked for the selected runtime.

## Stage routing

Schema-2 descriptors under stages/<UUID> record workspace identity and immutable
control/runtime references. A separate revisioned state file records pending,
running, stopping, stopped and finalized phases. Status and controls accept stage
UUIDs or unique labels; ambiguous legacy mutations fail. Heartbeats and per-command
acks carry stage identity and remain observations. Worker delivery tracking uses
process-local state, never child-writable acknowledgement files as authority.
Steering directives are retained individually, rather than overwritten. Legacy
status records remain inspectable. Process segments retain continuation identity;
run outcomes and parent-applied deadline revisions are recorded separately.

## Workspace patches

Only pending agent stages may be patched. The recorded host admission lease must
be free, launch is serialized by a parent run lock, and all prior managed writers
on that workspace must be finalized with confirmed cleanup. Active patching is
unsupported and rejects; inode checks alone cannot confine concurrent ancestor
renames. Unrelated host processes/users are trusted and must honor the exclusive
lease; it is not an OS lock against arbitrary host actors or alternate lock files.

Under that quiescence precondition, patching pins the workspace root inode, walks
with directory FDs/O_NOFOLLOW, rejects linked/nonregular leaves, creates bounded
temporary regular files and atomically replaces via dir_fd rename. Ancestors are
revalidated before replacement as an additional check. Required POSIX operations
must exist; no unsafe fallback. Protected acceptance inputs require a new trial/
configuration. Rejections produce no success/steering directive. Snapshot and
original-directory pending stages use the same authoritative workspace reference.

## Budget authority

The supervisor owns a fixed host-monotonic start and revisioned deadline. CLI
commands queue requests; only the active supervisor applies them before the
current deadline. Finite integer caps remain 3600 seconds, 100 turns and 10000000
reported tokens. Original/effective budgets are retained; no automatic increase.
Stale, late, reduced, malformed and ineffective requests reject. Status exposes
parent application separately from child observations; --wait-seconds may wait
for a bounded host response. Worker views transmit a remaining duration, never
a host clock timestamp. A revision is applied at most once and rereading it
cannot renew the worker timer. The host independently enforces the actual bound.
Cleanup grace is recorded separately; timeout, log limit, OOM observation and
cleanup failure remain distinct. After the process exits, container inspection
and removal share a separate 60-second window with at most 30 seconds per Docker
call; a removal that cannot be confirmed in it is `cleanup_error`, never a pass.
Actual worker ingestion and resource behavior require observations from the
selected runtime.

The supervisor checks its deadline before any control work and waits at most two
seconds for a control lock. A control command stopped while holding one only
delays requests, and the process record names `control_lock_busy`. If a closing
stage transition or a follow-on segment launch cannot take the lock, the stage
keeps its last committed status, is not finalized and its receipt records
`recovery_error`, unless another fault is already recorded. An unreadable budget
request moves to `budget-requests/rejected/` with its reason.

## Intervention evidence

Parent interventions are append-only schema-2 JSONL in interventions.jsonl, outside
all child mounts, with separate command/intervention UUIDs, sequence, UTC time,
stage/attempt/run identity, revisions and payload hashes. Appends use no-follow
regular-file checks, an exclusive ledger lock and file/directory fsync; readers
use a shared lock. Requested, queued, accepted, rejected, applied and application
error events retain their distinct history. Patches record content hashes and
budget applications retain numeric before/after limits. Raw steering/source
contents, secrets and private endpoint URLs are excluded from the history.

Schema 2 is the supported ledger format. Each event has integer `schema: 2`,
a consecutive integer `sequence` starting at 1, an ISO 8601 UTC `timestamp`,
`authorization_source: "parent_cli"`, and the fields `id`, `intervention_id`,
`run_id`, `attempt_id`, `stage_id`, `segment_id`, `kind`, `status`,
`payload_digest`, `expected_stage_revision` and `expected_budget_revision`.
Command identities use canonical UUID strings. The segment may be null. The
payload digest is lowercase SHA-256 hex and revisions are nonnegative integers.
Budget revision is null for steer and patch. CLI requests and CLI failures can
have null revisions. Historical CLI requests and rejections, as well as patch
requests and rejections, can precede stage resolution. These events have null
stage, segment and revisions. They carry the run and attempt UUIDs when the
run identity was available, or null for both when it was absent.

| Status | Required additional fields |
|---|---|
| `requested` | None for steer, extend-budget or patch. |
| `queued` | None for steer or extend-budget. |
| `accepted` | None for steer. Patch requires `patch_sha256`. Extend-budget requires `before` and `after`. |
| `applied` | A steer interrupt requires `action: "interrupt_signal"` and `host_applied: true`. A steer continuation requires `action: "continuation_launch"`, a UUID `successor_segment_id` and `session_sha256`. Patch requires `patch_sha256` and `host_applied: true`. Extend-budget requires `before`, `after`, `host_applied: true` and integer `budget_revision` one greater than the expected revision. |
| `rejected`, `application_error` | A command kind, command and intervention UUIDs and the payload digest are required. CLI failures use `reason_code: "control_operation_failed"`. A supervisor budget rejection uses `reason_code: "budget_rejected"`. Application errors and supervisor budget rejections require resolved run, attempt and stage UUIDs. |
| `observed` | An acknowledgement requires `trusted: false`, `observation_digest` and `child_status` (active, observed, applied, rejected or unknown). It may carry integer `child_budget_revision` from 0 to 10,000. A stage observation count instead requires `trusted: false` and positive integer `observations_left_out`. It keeps the run, attempt and stage UUIDs and has null command IDs, segment, kind, payload digest and revisions. |

The `kind` values are `steer`, `extend_budget` and `patch`, or null for a stage
observation count. Every hash field uses lowercase SHA-256 hex. The budget
objects have the same limit keys, include `timeout_seconds`, and contain
positive integer values within the supported per-limit bounds. Each JSON record
must end with a newline. Unsupported fields, duplicate object keys and incomplete
records refuse further appends. Both live controls check the ledger and room for
their audit events under the exclusive ledger lock before writing the request
event or creating a queue entry.

Acceptance is durably recorded before an effect is attempted. An accepted command
marks assistance even if delivery/application is unverified. A queued budget
request is not accepted until the supervisor processes it. Rejected requests
remain visible without making the run assisted. Child acks can only append
observed/trusted=false events linked to existing parent acceptance; stale/wrong/
unknown targets cannot authorize anything. Observation statuses are sanitized;
symlinked ack directories reject and repeated observations are deduplicated. One
observation is kept for each command and status. Others are left out, and when the
stage closes one more `observed` event holds the number of different ones in
`observations_left_out`.
An ack that cannot be read adds nothing; `status` shows a heartbeat that cannot be
read as `unreadable`.

Run summaries now explicitly use document_type=run_summary, schema=2 and retain
legacy mechanical fields plus assistance. Mechanical success with accepted
assistance is ASSISTED/exit 1, never clean PASS/0. Schema-1 plans and endpoints
remain readable; legacy summaries stay inspectable. Separated run results preserve
actual process segment identities without synthesizing evidence for old records.
These records are parent provenance, not cryptographic server/model attestation.

Runtime helpers are frozen under the parent run before the
first child starts. In-place evaluation of the skill repository therefore cannot
modify the helper source used by later stages through a writable project alias.
The runtime-snapshot receipt retains hashes; helper sources are never mounted
writable. Low-level argv construction rejects an unisolated helper source.

## Indexed inference opt-in

Indexed catalogs and credential stores must remain owner-private outside the package, original projects and evidence/snapshot destinations. Every selected upstream key stays in the root/broker boundary; inactive stage/recovery tokens are rejected. Unknown upstream termination quarantines the global inference slot. Public indexed exports use an allowlist and collection-local opaque labels; see [INFERENCE-ENVIRONMENTS.md](INFERENCE-ENVIRONMENTS.md).
