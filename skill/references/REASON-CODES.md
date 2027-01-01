# Reason codes

A blocked or failed run records one reason code, a short stable word that a parent
agent or a script can match without reading the message. It is
`infrastructure.reason` in `result.json` and, for a run that stopped before an agent
stage launched or for a runner fault, `verdict.reason` (see
[EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md#verdict-for-callers)). A `doctor` row
carries the same codes as its `reason`. Messages are for people and are not stable;
the codes are.

The table below is generated from `scripts/reasons.py`, the single list of codes, and
a test fails when the two differ. Regenerate it with `python3 scripts/reasons.py`
and paste the output between the markers.

- A code is lower case with hyphens and at most four words. Six published codes keep
  their underscores (`check_not_started`, `control_lock_busy`, `controller_lost`,
  `evidence_destination_unavailable`, `evidence_finalization_failed`,
  `verdict_unavailable`). A code never changes its spelling once published.
- Attribution says who has to act. `configuration` is the caller's input: plan,
  project, endpoint, key, image choice and options. `infrastructure` is the host:
  Docker, the admission lock, the launch registry, the inference queue and the
  runner itself. `endpoint` names the model server; a run stopped by one is
  reported as an endpoint outcome in the verdict. A run blocked by a code that is
  not in this table is `infrastructure`.
- In the remedies, `pi_lab.py` stands for `python3 "$SKILL_DIR/scripts/pi_lab.py"`.
- The remedy is the default. A failure that knows more (the name of the missing key,
  the image) says so in its own `remedy`, which then replaces the default. In the
  remedies, `<name>` marks a value the message supplies.
- The reason of a run is always a code from this table, whatever was raised. A
  failure that names no code of its own is mapped by its cause, where it is raised
  (an unreadable or undecodable plan, prompt file or scorer asset is `invalid-plan`,
  an unreadable endpoint file is `invalid-endpoint`, a missing image is
  `image-missing`, a failed build is `image-build-failed`, an experiment error is
  `invalid-experiment`, `experiment-busy` or `experiment-state-unsafe`), and what the runner did
  not expect is `internal-error`. A class name is never a reason. For an
  `internal-error` that is not a `LabError` or `ControlError`,
  `infrastructure.error_class` holds the class name, and nothing else, in
  `result.json`. On the terminal an unmapped `ValueError` or `OSError` keeps the
  class after `[internal-error]`. Another unexpected class prints
  `INTERNAL [ClassName]: message` with exit code 70. Other errors show their code,
  as in `BLOCKED [code]: message` or `FAIL [code]: message` for a failed run after
  launch. `runs prune` prints `INCOMPLETE [prune-incomplete]: message` when it had begun.

With `--format json` (every command that has the option: `run`, `smoke`, `preflight`,
`doctor`, `ensure-image`, `env`, `status`, `delegate`, `quickstart`, `diff`, `apply`,
`runs`, `defaults show`, `steer`, `extend-budget` and `validate-experiment`), a failure is exactly one JSON object on stderr, except
where the list below says otherwise, with the fields
`status`, `reason`, `phase`, `message`, `remedy` and `exit_code`, carrying the code
and remedy of this table. The stdout of `run`, `smoke`, `preflight`, `doctor` and
`ensure-image` is always one JSON document, also when the command is blocked, and
its `document_type` names it (`run_result`, `preflight_report`, `doctor_report`,
`image_receipt`); `run --dry-run` prints a `run_dry_run` document in both formats.
`run` checks its command line before it takes the host lease and refuses a mistake with
exit code 2 and the code of its cause, without a run directory; the stdout document is
then the failure document of a `run_result`. `status --watch` ends with the exit code of the sealed run.
For a new `run` or `smoke` failure, the stderr failure object's `exit_code` agrees with the command exit and
the corresponding `run_result`. The [durable outcome table](TEST-CONTRACT.md#durable-outcomes) covers the
case of a command interrupted after its result was sealed.
`diff` and `apply` take `--format json` too: stdout is then one document (`run_diff`,
`run_apply`), also when the command fails after its options were accepted. In text
format they print text only. `runs list`, `runs show` and `runs prune` do the same
(`run_list`, `run_show`, `run_prune`). `steer` and `extend-budget` print their queue result as JSON on stdout in both formats.
A command line that argparse rejects under `--format json` is the same failure
object, with reason `invalid-arguments`, exit code 2, a remedy that names the `--help`
of the command, and no usage text; `--format` may be abbreviated (`--form json`) as argparse
allows. In both formats a rejected command line never prints a value that was typed after an
unknown option: the message names an unknown option, and counts the arguments it does not show.
A refusal is documented on stdout and on stderr (`run`, `smoke`, `preflight`, `ensure-image`,
`delegate`, `quickstart`, `diff`, `apply`, `runs`, `defaults show`), on stdout only (`doctor`,
whose report is its one document with its `status` and every failed check with its reason and
remedy, and every `env` command, whose document carries `state` and `reason` and whose exit
codes are 2, 10, 11 and 12; `env new-session` and `env path` print one bare value) or on stderr
only (`status`, `steer`, `extend-budget` and `validate-experiment`). A usage error adds a document on stdout only for `doctor`, `ensure-image`,
`preflight`, `smoke`, `run` and `delegate`.
A signal (SIGINT, SIGTERM, SIGHUP, SIGQUIT) that stops a command under `--format json` ends it with exit
code 130, the failure object with status `INTERRUPTED`, reason `interrupted` and exit code 130 on stderr, and,
for the commands that have a document on a usage error, `diff`, `apply` and `runs`, that document (unless it
printed it already) with the same status and reason; `env`, `status`, `quickstart`, `defaults show` and
`steer`, `extend-budget` and `validate-experiment` leave the object only. This holds for every command except a run that has started: `run`, `smoke` and `delegate`
seal it as `INTERRUPTED`, exit with code 2 and print one document and no failure object, as the run
documents say. The `run_result` of an interrupted run has therefore two shapes: sealed, `INTERRUPTED` with
exit code 2, for a run that had started; unsealed, `INTERRUPTED` with exit code 130, `infrastructure.reason` `interrupted` and
`persistence` `unavailable`, for a signal that came before the run had made its evidence directory.
`status` of a run directory that does not exist is blocked with reason `run-not-found` and
exit code 2, with or without `--watch`. `steer` and `extend-budget` use the same reason and
exit code when `--run` or `--results-dir` is passed an empty path, the selected
path is missing, or no run is selected from the results directory. A missing
component in a configured results path still counts as missing before resolving
relative components.
Only omitting `--run` selects the latest run.
An inaccessible run target, a damaged control destination, or an unreadable or
malformed record required by the command is blocked with `invalid-stage-control`
and exit code 2, without writing an intervention. This includes malformed
intervention history.
A command module that cannot be loaded, or whose
`register` is not callable or fails, is blocked with exit code 2 and names the module and the
class of the error.
On native Windows, where the runner cannot load, every command prints only its failure
on stderr (one line, or that object), with reason `platform-unsupported` and exit code
2, and nothing on stdout.

<!-- BEGIN GENERATED: reason-codes -->
| Code | Attribution | Meaning | Remedy |
|---|---|---|---|
| `accounting-unavailable` | infrastructure | Ownership or budget accounting of a stage is unavailable or unconfirmed, so the runner cannot say what the stage used or may use. | Do not extend the budget or retry the stage. Keep the evidence directory, read the stage records in it, and start a new authorized attempt. |
| `admission-error` | infrastructure | A host admission failure carried no catalogued code. | Keep dependent execution stopped and inspect the admission lock and the launch registry; do not bypass the host lease. |
| `admission-lock-insecure` | infrastructure | Refusing a symlinked admission-lock file | Use the reviewed same-user admission lock outside the project. Resolve the unsafe lock path with its owner before retrying; do not delete an active lock or substitute a bypass lock. |
| `admission-lock-unavailable` | infrastructure | The admission lock could not be accessed | Check access to the reviewed admission-lock directory and file on the parent host. Preserve existing lock ownership and do not bypass the lease. |
| `application-credentials` | configuration | An application credential could not be resolved or would be visible to a stage that must not hold it. | Map each PI_APP_* variable to a name in the host secret store, assign it to an agent stage, and keep credential values out of the project and the plan. |
| `apply-failed` | infrastructure | The change could not be written completely. | Read apply.json in the run directory: it lists what was applied and what was not. Fix the cause in the message and restore the project with your version control before you try again. |
| `base-url-loopback` | configuration | The base URL of the saved model environment is a loopback address, which inside Docker is the container. | Pass host.docker.internal with the same port as the host of --base-url, on Linux together with --host-gateway, and keep the loopback address as --host-base-url. |
| `browser-admission-failed` | infrastructure | The browser admission stage ended without a verified browser and sandbox. | Read browser/stderr.log in the evidence directory and repeat `browser-check` on the selected native image; do not disable the Chromium sandbox. |
| `browser-policy-invalid` | configuration | The browser profile or sandbox policy is not valid for this command or platform. | Use the browser profile with verified sandboxing on the native platform of the Docker daemon; see BROWSER.md. |
| `browser-probe-failed` | configuration | The real Chromium smoke stage failed. | Read browser/stderr.log in the evidence directory; do not disable the Chromium sandbox, see BROWSER.md. |
| `browser-sandbox-blocked` | configuration | Chromium could not start with its sandbox in the selected image and policy. | Review BROWSER.md and the explicit chromium-userns policy. Qualify it with browser-check on the selected native image, then freeze a new admitted run. Do not disable Chromium sandboxing, add capabilities or silently change a frozen campaign. |
| `budget-override-invalid` | configuration | A budget override is out of range or conflicts with the plan. | Use integers from 1 to the documented maximum for --max-turns, --max-total-tokens and --agent-timeout-seconds; do not combine them with a compiled plan or a conflicting native tool budget. |
| `budget-update-refused` | configuration | The budget update was refused as invalid, late or stale. | Run `status` for the current budget revision and limits, then send a larger finite value while the stage is still running. |
| `catalog-insecure` | configuration | The inference catalog is not an owner-only set of regular, singly linked files. | Use an owner-only catalog of regular, singly linked files. |
| `catalog-invalid` | configuration | The inference catalog does not follow its documented schema or bounds. | Repair the bounded catalog using the documented schema. |
| `change-record-invalid` | configuration | A record of the run that describes its change is missing, damaged or contradicts itself. | Do not use this run directory; run the plan again. |
| `chat-failed` | endpoint | The chat completion check against the model server failed. | Check that the server answers a /chat/completions request for the exact model, then run `env check` again. |
| `check-invalid` | configuration | A --check value is empty or is not a valid command. | Pass one program and its arguments, for example --check "python3 -m unittest discover -s tests". |
| `check-required` | configuration | No check was given and the project kind has no default check. | Pass --check COMMAND, for example --check "python3 -m unittest discover -s tests". |
| `check-shell-syntax` | configuration | A --check value needs a shell, which checks never use. | Pass one program and its arguments, or repeat --check for several commands; put pipes and redirects in a script, and variables and wildcards in single quotes to pass them on literally. |
| `check_not_started` | infrastructure | A check stage never started, so its result is unknown. | Read the log directory of the check in the evidence, fix the launch problem (Docker, the image or its limits) and run again; the agent's work is not the cause. |
| `cleanup-lease-mismatch` | configuration | The run was admitted under another host lease than the one cleanup was given, so cleanup cannot tell whether the supervisor of the run is still active. | Repeat cleanup with --lock-file set to the lease that the message names. |
| `command-failed` | infrastructure | A host command that the runner needs could not be started or exited with an error. | Run the command named in the message in a terminal to see why it fails, fix the cause, then re-run; run `doctor` to check the prerequisites together. |
| `confirmation-conflict` | configuration | A confirmation for this environment already exists. | Run `env status --session ID` to see the confirmation; save the environment again if its configuration changed. |
| `confirmation-invalid` | configuration | The confirmation record is invalid or its directory is not safe. | Run `env confirm --session ID` again; if it persists, remove the confirmation directory that the message names. |
| `confirmation-required` | configuration | The change was not confirmed. | Read the list that `apply --check` prints, then pass --yes or answer y on a terminal. |
| `context-too-small` | configuration | The context window of the model is smaller than the endpoint requires. | Load the model with a larger context window or lower context_window and max_tokens in the endpoint file. |
| `context-unknown` | configuration | The context window of the model is not given and the server does not report it. | Pass the loaded context window to `env save` with --context-window. Use --max-tokens to set the reply cap explicitly. |
| `control_lock_busy` | infrastructure | A control-plane lock stayed held for longer than the bounded wait. | Find the process that holds the lock (a stopped steer, extend-budget or patch command), end it and try again. |
| `controller_lost` | infrastructure | The supervising controller of the run was lost. | Check whether the parent process was stopped or its terminal closed, then start a new run; the recorded evidence of stages that finished stays valid. |
| `credential-unavailable` | configuration | The credential source named for an inference environment cannot be read. | Configure the explicitly selected credential source securely. |
| `docker-cli-missing` | infrastructure | The docker command is not installed on this host. | Install Docker Desktop (macOS/Windows) or Docker Engine (Linux) on the host, then re-run `doctor`. |
| `docker-context-invalid` | infrastructure | The selected Docker context does not exist or cannot be used. | Select a valid local context: `docker context ls`, then `docker context use desktop-linux` (Docker Desktop) or `default`. |
| `docker-daemon-unavailable` | infrastructure | The Docker daemon is not running or cannot be reached. | Start Docker Desktop (macOS: `open -a Docker`) or the engine (Linux: `sudo systemctl start docker`), wait until `docker info` succeeds, then re-run. Check `docker context ls` points to the local engine. If this command runs inside an AI agent's command sandbox, the sandbox (not Docker) may be denying access: re-run the SAME command with elevated/unsandboxed execution after the user approves it. Never mount the Docker socket into a Pi child to work around this. |
| `docker-error` | infrastructure | Docker failed for a reason the runner could not classify. | Run `docker info` in a terminal to see the full error. If this command runs inside an AI agent's command sandbox, the sandbox (not Docker) may be denying access: re-run the SAME command with elevated/unsandboxed execution after the user approves it. Never mount the Docker socket into a Pi child to work around this. |
| `docker-permission-denied` | infrastructure | Docker refused access to this user or sandbox. | If this command runs inside an AI agent's command sandbox, the sandbox (not Docker) may be denying access: re-run the SAME command with elevated/unsandboxed execution after the user approves it. Never mount the Docker socket into a Pi child to work around this. Outside a sandbox: make sure Docker Desktop is running as this user; on Linux add the user to the `docker` group and log in again, or use rootless Docker with DOCKER_HOST set. |
| `docker-remote` | infrastructure | The Docker daemon is remote, but bind sources must exist on the daemon host. | This runner needs a local daemon because bind sources must exist on the daemon host. Run the orchestrator on that host. |
| `docker-resources-unusable` | infrastructure | Docker cannot hold the resource limits of the run: it has too little CPU or memory, does not report them, or cannot enforce a limit. | Run `docker info` and compare its CPUs, Total Memory and WARNING lines with the message. Give Docker more CPU and memory (Docker Desktop: Settings, Resources) or raise the host_budget fractions of a --resources file; on Linux, enable the cgroup limit that is missing. Then re-run `doctor --probe-image`. See RESOURCES.md. |
| `docker-too-old` | infrastructure | The Docker engine is older than 25.0, the minimum of this runner, or older than 25.0.3, which `ensure-image --from-image` needs. | Upgrade Docker Engine or Docker Desktop to 25.0 or later, and the `docker` command itself when it is older, then re-run `doctor`. (`docker version` shows the version of the engine under Server and that of the command under Client; Docker Desktop has its own version number.) `ensure-image --from-image` needs Engine 25.0.3 or later. |
| `docker-unavailable` | infrastructure | Docker has no usable Linux container engine for this runner. | Switch Docker to Linux containers (Docker Desktop: use the Linux engine), then re-run `doctor`. |
| `dry-run-unsupported` | configuration | A dry run cannot show this run without contacting the host, so it shows nothing. | Run without --dry-run, or check the plan with `validate-plan`. A dry run cannot show a compiled plan, indexed inference (--inference-env or a schema-2 plan), an endpoint-only network, native tool budgets or the chromium-userns browser policy: each depends on resources that exist only when the run starts. |
| `egress-cleanup-unconfirmed` | infrastructure | A network or relay container of endpoint-only mode was not confirmed removed. | Run `docker ps -a` and `docker network ls` with the filter label=org.pi-agent-test-env.egress and remove what is listed, or start any run under the same host lock: the ownership registry reconciles its own leftovers. |
| `egress-not-contained` | infrastructure | The containment proof of endpoint-only mode failed, so no key entered a container. | No key entered a container. Read network.proof in the run record, or run `doctor --egress-proof`, to see which probe reached what. If the network could not be created (network_create), check that Docker has its macvlan network driver; on Linux it needs the kernel modules macvlan and dummy. When the message says that Docker reports no seccomp support, the mode was refused before the proof: use an engine whose kernel supports seccomp. Do not use endpoint-only on this Docker engine until the proof passes; update Docker, or choose another network mode knowing that it does not restrict destinations. |
| `egress-proof-unavailable` | infrastructure | The containment proof of endpoint-only mode could not run. | Run `doctor` without --egress-proof to check Docker and the image, then repeat the proof with an admitted local image. |
| `egress-relay-exited` | infrastructure | The relay container of endpoint-only mode stopped while stages were running. | The relay between the stage containers and the model endpoint is not running. Read egress/relay.log in the run directory and start a new run; no stage is started without the relay. |
| `egress-route-unsupported` | configuration | The endpoint address cannot be relayed in endpoint-only mode. | Give the endpoint a host name in base_url (for a server on this host: host.docker.internal, with --host-gateway on Linux). An https URL with an IP literal cannot be relayed without failing the certificate check, and a loopback address means the container itself. |
| `endpoint-auth-failed` | endpoint | The model server rejected the key. | The server rejected the key. Store the correct one: `pi_lab.py secrets set <name>`. |
| `endpoint-error` | endpoint | The model server returned errors that the retry policy did not absorb. | Read the server log, fix the cause or try again later; do not fall back to another model. |
| `endpoint-redirected` | endpoint | The model server answered with a redirect, which is never followed because the key would go with it. | Put the final address of the server into base_url, and into host_base_url when it is set. A redirect to another host or to a login page often means that the address belongs to a web interface or a gateway and not to the API. |
| `endpoint-unreachable` | endpoint | The model server could not be reached. | Check the model server is running and listens on the LAN interface, the firewall allows the port, and the base_url host/port are right. Inside Docker, localhost and 127.0.0.1 are the container itself: reach a server on this host as host.docker.internal, on Linux with --host-gateway. If this command runs inside an AI agent's command sandbox, the sandbox (not the network) may be denying access: re-run the SAME command with elevated/unsandboxed execution after the user approves it. Never grant a Pi child extra network access to work around this. |
| `environment-broken` | configuration | The saved model environment fails its live check. | The saved environment fails its live check. Tell the user the reason and ask whether to fix the variable or set up a new environment. |
| `environment-configuration-changed` | configuration | The selected inference environment changed after it was confirmed. | Confirm the new configuration and prepare a fresh execution. |
| `environment-corrupt` | configuration | The saved model environment file is unreadable or malformed. | Remove the saved environment with `env clear` and set it up again with `env discover` and `env save`. When the message says that a folder or file cannot be reached, `env clear` cannot remove it: run the chmod that the failure names first. |
| `environment-index-stale` | configuration | The inference catalog changed since it was listed. | List the catalog again and select the intended named environment. |
| `environment-invalid-input` | configuration | An input for the saved model environment is not valid. | Correct the value named in the message and run the environment command again. |
| `environment-missing` | configuration | No saved model environment exists. | No saved model environment. Ask the user for the server base URL, run `env discover`, let the user choose a model, and `env save`. |
| `environment-needs-confirmation` | configuration | The saved model environment is not confirmed in this session. | Show the saved environment to the user; on approval run `env confirm --session ID`, otherwise run discover/save for a new one. |
| `environment-needs-session` | configuration | A saved environment command needs a session id. | Run `env new-session`, keep the id for this conversation and pass --session ID. |
| `environment-no-environment` | configuration | No saved model environment exists. | No saved model environment. Ask the user for the server base URL, run `env discover`, let the user choose a model, and `env save`. |
| `environment-not-found` | configuration | No inference environment with the selected name exists. | Select an existing named inference environment. |
| `environment-revoked` | configuration | The selected inference environment was revoked. | Select and confirm an active environment; retain existing sealed results. |
| `environment-unconfirmed` | configuration | The selected inference environment is not confirmed in this session. | Confirm the selected environment in this session before execution. |
| `evidence_destination_unavailable` | infrastructure | The evidence directory could not be created or written. | Pass --results-dir with a writable directory outside the project, with free space, then re-run. |
| `evidence_finalization_failed` | infrastructure | The result file could not be sealed. | Check free space and permissions of the evidence directory; the run record that was saved remains, and a new run is needed. |
| `experiment-busy` | infrastructure | Another controller holds the lease of this experiment. | Wait until the other controller ends, or stop it. A lease of a process that no longer exists is released by the kernel; never delete the lease file. |
| `experiment-state-unsafe` | infrastructure | A record, sealed result or cleanup state of an experiment is missing, changed or unconfirmed, so it cannot be trusted. | Keep dependent execution stopped and never replace or edit a sealed result. Restore the experiment directory from its source, confirm that no writer container is left, then use `experiment-resume`, or prepare a new experiment. |
| `feature-conflict` | configuration | Endpoint-only mode was combined with a feature that manages its own networks. | Use --network endpoint-only only with a plain run, smoke, preflight or a serial schema-1 experiment and an explicit or saved endpoint. --inference-env and indexed or parallel execution, compiled application plans and native tool budgets manage their own networks: keep --network bridge for them. |
| `feature-requires-arm64` | configuration | The plan or the options use a feature that only a native ARM64 Docker daemon offers. | Run on a host whose Docker daemon is native linux/arm64 (emulation with --platform does not qualify), or leave the feature named in the message out: the native tool budget fields of the plan, the compiled plan, or --browser-sandbox-policy chromium-userns. |
| `gateway-python-unsupported` | infrastructure | The Python of the image lacks private http.client members that the inference gateway uses. | Rebuild the image from the bundled Dockerfile so that it ships a supported Python, then run `ensure-image` again. The message names the missing members and the Python version. |
| `gateway-state-unusable` | configuration | The private directory of the inference gateway cannot be made owner-only in gateway/ of the state directory. | Make gateway/ in the state directory yours with mode 0700 (`chmod 700 <directory>`) or set PI_LAB_STATE_DIR to a shorter directory of your own; the run wrote no key. |
| `host-admission-busy` | infrastructure | Another pi-agent-test-env operation holds the host lock; wait or use --lock-wait-seconds | Wait for the owning operation to finish, or use --lock-wait-seconds with a bounded value up to 3600. A holder record whose pid no longer exists is not a stuck lock: the kernel releases the lease when its process dies. Do not delete the lock or use another lock file to bypass admission. |
| `host-registry-capacity` | infrastructure | The bounded host launch registry has insufficient capacity | Keep dependent execution stopped. Run `registry-compact` with the same lease to archive released records that no retained ownership needs; if pending, quarantined or owner-proof records still fill the registry, resolve them with registry-recover or the owner cleanup procedure. Do not delete records by hand or bypass the host lease. |
| `host-registry-unsafe` | infrastructure | Prior owned execution cannot be safely reconciled | Keep dependent execution stopped. Inspect the owner-only launch registry and confirm owned writer absence and sensitive cleanup before requesting recovery; do not delete records or bypass the host lease. When `registry-recover` is refused as well because of a run with an application helper, such as a native tool budget (after every such run up to version 4.11.0), REGISTRY-RECOVERY.md, "When an application helper keeps the lease blocked", has the checks and the way out. |
| `image-build-failed` | infrastructure | The bounded image build was refused, failed or ran past its wall-time budget. | Read the build output printed above the message; under `quickstart --format json` its last lines are in `build_output` of the image step. Check that Docker can download the packages, that the disk has free space and that Docker has the CPU and memory of the build policy, then re-run `ensure-image`; raise --build-timeout if the build ran out of time. |
| `image-contract-violated` | configuration | The image does not meet a clause of the image contract that the probe checks. | Read the clause, the path and the mode in the message and change the image as the clause says; references/IMAGE-CONTRACT.md lists every clause. The probe helper comes from the skill, so a rebuild is only needed when the image itself is at fault. |
| `image-incompatible` | configuration | The image reports validator packages that the selected Pi release does not review, or a layered image does not keep what its base has. | The image installs a validator package (TypeBox or pi-schema) at a version the selected Pi release does not review, or its probe did not report them. Rebuild with `ensure-image --policy build` from the bundled Dockerfile, or select an image built for this exact Pi release; do not bypass admission. |
| `image-missing` | configuration | The selected image is not present locally or could not be reused. | Reuse or build the image: `pi_lab.py ensure-image --image <image> --policy auto --pi-version RELEASE`, with the Pi release that the image is for; references/SUPPORT.md lists the releases. |
| `image-platform-mismatch` | configuration | The image was built for another platform than the one selected. | Select an image built for the platform of --platform, or pass the platform the image was built for. |
| `image-probe-failed` | configuration | The capability probe of the image failed or did not report valid JSON. | Read the probe error in the message, rebuild the image with `ensure-image --policy build` or select another image, then re-run. |
| `image-unsafe` | configuration | The image declares volumes, the reserved application-credential namespace or a baked credential. | Build a clean image from the bundled Dockerfile: no VOLUME entries, no PI_APP_* variables and no key in its environment. |
| `in-place-inspection-error` | configuration | The runner could not inspect an entry of the project for --in-place. | Restore inspection access or use an isolated snapshot; no writable project stage started. |
| `in-place-linked-entry` | configuration | The project holds a symbolic link or hard link and --in-place was requested. | Remove the link or use an isolated snapshot instead of --in-place. |
| `inference-authority-changed` | configuration | The authority for the selected credential source changed after preparation. | Reauthorize the selected credential source and prepare a fresh execution. |
| `inference-configuration-secret` | configuration | An inference configuration holds a secret value instead of a credential reference. | Use nonsecret configuration values and named credential references only. |
| `inference-input-unsafe` | configuration | A project, plan or configuration input holds a credential or cannot be inspected. | Use inspectable, credential-free projects, plans and configuration inputs. |
| `inference-quarantined` | infrastructure | An upstream inference request ended in an uncertain state, so the gateway stopped admitting. | Reconcile upstream uncertainty before new inference admission. |
| `inference-queue-expired` | infrastructure | The frozen inference queue budget ran out before the stage was admitted. | Inspect the frozen queue budget; prepare an explicitly approved adjustment. |
| `internal-error` | infrastructure | The runner hit an unexpected error: an exception it does not map to a cause, or a state its own checks rule out. | Re-run once with `PI_LAB_DEBUG=1` to include a traceback, keep the evidence directory and report the failure; do not retry in a loop. |
| `interrupted` | configuration | The command was stopped by an interrupt (Ctrl-C) or by SIGTERM, SIGHUP or SIGQUIT before it finished. | Run the command again. For an interrupted run, `leftovers` lists what it left behind. |
| `invalid-agent-profile` | configuration | The --agent-profile file is missing, unreadable or not a valid profile. | Check the file with `pi_lab.py validate-agent-profile --agent-profile FILE`, fix what it reports, or omit --agent-profile. |
| `invalid-arguments` | configuration | The command line asks for something the command does not support. | Read the message, correct the command line and run it again. `pi_lab.py <command> --help` lists the options of a command. |
| `invalid-base-url` | configuration | The base URL is not an http(s) URL that ends in /v1 without credentials, query or fragment. | Pass a base URL of the form scheme, host, optional port and /v1, without credentials, query or fragment. |
| `invalid-build-input` | configuration | An image build request has no verified Pi version, an invalid package spec or an unsafe Dockerfile or context. | Pass --pi-version with an exact version, valid --apt-package specs, and a reviewed Dockerfile with a dedicated build context that is not / or your home directory. |
| `invalid-defaults` | configuration | A defaults file, a PI_LAB_ variable or a --config option is not valid, or names something it may not set. | Fix the file or the variable that the message names, or pass the option on the command line, which wins over both. `doctor` reports the refusal and goes on with the built-in and typed values, and PI_LAB_NO_DEFAULTS=1 makes one command read no file and no variable; `defaults show` stops at the same refusal until the file is valid, then prints what is in effect and where each value comes from. A project file (pi-lab.json) may set only profile, resources and exclude; the image, the platform, the network, the results directory, host_gateway and the session come from you. |
| `invalid-endpoint` | configuration | The endpoint definition is not valid. | Fix the field named in the message in the endpoint file; see PROJECTS.md for the accepted fields. The variable of the key (api_key_env, or the credential name of a catalog entry) is PI_API_KEY or a name that ends with _API_KEY or _TOKEN. |
| `invalid-environment-file` | configuration | The --environment file for the image probe is not valid. | Fix the file to match schema 1 (required_commands and at most 12 probes with the documented fields); see references/PROJECTS.md. |
| `invalid-experiment` | configuration | An experiment definition is not valid, or the command does not fit the prepared experiment. | Read the message. Correct the definition (see EXPERIMENTS.md) and check it with `validate-experiment`, or take the step the message names: a new --experiment-dir, `experiment-resume`, or a new `experiment-prepare`. |
| `invalid-layer-dockerfile` | configuration | A layered build cannot start: the Dockerfile does not begin with `FROM pi-base`, or an option chooses what the base image already decides. | Make `FROM pi-base` the first FROM of the file and leave out --base-image, --pi-version and --apt-package: the image named by --from-image brings Pi and the baseline tools, and a RUN line installs the rest. |
| `invalid-plan` | configuration | The plan file or one of its fields is not valid. | Fix the field named in the message so the plan matches the plan schema in TEST-CONTRACT.md, then run `validate-plan` before `run`. |
| `invalid-project` | configuration | The project path is not a usable project directory. | Pass a project directory that is neither / nor your complete home directory. |
| `invalid-secret` | configuration | A secret name or value, or the way it is supplied, is not acceptable. | Use a name like UNSLOTH_API_KEY, a single-line key without whitespace, and either a terminal for hidden input or --stdin with piped input. |
| `invalid-session` | configuration | The session id is not valid. | Use a session id of 1 to 64 letters, digits, dots, underscores or hyphens, as `env new-session` prints. |
| `invalid-stage-control` | configuration | A stage control command names an unknown, ambiguous or finished stage. | Run `status` for the run, pick a running stage and pass its label with --stage. |
| `isolation-probe-failed` | configuration | The filesystem isolation probe failed in the selected image. | Read boundary/stderr.log in the evidence directory; select an image and Docker engine that pass the isolation probe. |
| `missing-secret` | configuration | The endpoint key is set neither in the environment nor in the secret store. | Store the key once with hidden terminal input: `pi_lab.py secrets set <name>` (the user types it; it is never shown or written to the project). Or export <name> in the parent shell, or pipe it: `<password-manager command> \| pi_lab.py secrets set <name> --stdin`. Never ask the user to paste a key into chat. |
| `missing-session` | configuration | The command needs a session id and none was given. | Run `env new-session`, keep the id for this conversation and pass --session ID. |
| `model-not-found` | configuration | The exact model ID is not listed by the server. | The exact model ID is not in /v1/models. Load it on the server, or correct `model` in the endpoint file. No fallback model is allowed. |
| `network-mode-refused` | configuration | The selected Docker network mode is not allowed. | Use --network none, bridge, endpoint-only or the name of an existing user-defined Docker network. host and container:<id> remove the network boundary of the child; they are accepted only with --allow-host-network after reading SECURITY.md. |
| `network-not-allowed` | configuration | A setup or check stage asks for network access that was not allowed. | Review the stage and pass --allow-setup-network or --allow-check-network only if it must reach the network. |
| `output-exists` | configuration | The output file already exists and is not overwritten. | Choose another --output or remove the existing file. |
| `output-invalid` | configuration | The output file cannot be created. | Choose an --output in an existing, writable directory. |
| `owner-proof-workspace-unsupported` | configuration | The initial workspace cannot be recorded by the application helper owner proof. | Fix the reported path or its read access, or reduce the copied tree with --exclude or a smaller checkout, then rerun using the same lease. |
| `package-integrity` | configuration | The installed skill files differ from MANIFEST.sha256, or the manifest is missing or damaged. | Reinstall the skill from a release archive, then re-run `doctor`. A source tree that is not a release may differ from its manifest; files you changed on purpose are reported here and do not stop a run. |
| `path-inside-project` | configuration | A path the runner owns (lock file, control or runtime directory) lies inside the project, where agents could change it. | Keep the lock file, the secret store and the evidence directory outside the project; pass a path outside it with --lock-file, --secrets-dir or --results-dir. |
| `path-unsupported` | configuration | A path contains a comma or a newline, which Docker bind specifications cannot carry. | Move the project or evidence directory to a path without commas or newlines. |
| `platform-unsupported` | configuration | The selected platform is neither linux/arm64 nor linux/amd64, or the host is native Windows. | Pass --platform linux/arm64 or linux/amd64, matching the Docker daemon and the image. On Windows, run the command inside WSL 2. |
| `preflight-failed` | endpoint | The model endpoint preflight failed, and no other code names the cause. | Read preflight/stderr.log in the evidence directory, check the endpoint with `env check`, then re-run; no fallback model is used. |
| `project-busy` | infrastructure | Another apply is writing to this project. | Wait until the other apply has ended, then try again. |
| `project-changed` | configuration | The project is not in the state that the run copied. | Restore the state that the run started from, for example with your version control, or run the plan again on the project as it is now. A change that was already applied reports this too. |
| `project-invalid` | configuration | The --project path is not a directory. | Pass the project directory with --project. |
| `project-missing` | configuration | A file or directory the plan requires is missing from the project. | Create the path in the project, or adapt required_paths, protected_paths and the stage cwd values of the plan. |
| `project-too-large` | configuration | The project copy exceeds the size limit. | Add --exclude patterns for generated or vendored files, stage a smaller checkout, or raise --max-project-mb if the host can afford it. |
| `project-unreadable` | configuration | A file or directory of the project cannot be read, so the project cannot be copied or hashed. | Fix the permissions of the path named in the message, then re-run. An --exclude pattern helps only for a directory: the hashes of the project cover excluded files too. |
| `protect-invalid` | configuration | A --protect path does not exist in the project or leaves it. | Pass paths relative to the project that exist and stay inside it. |
| `protected-path` | configuration | The change touches a path that the plan protects. | Review the change and make it in the project yourself if you want it. No option applies a change to a protected path. |
| `protected-record-invalid` | infrastructure | A protected input record cannot be read or uses an invalid format. | Inspect the named record and report the runner error. |
| `protected-record-too-large` | configuration | The protected input record exceeds its size limit. | Protect fewer paths or use a smaller workspace, then re-run. |
| `prune-incomplete` | infrastructure | A run that `runs prune` selected could not be removed completely, or a removal that was cut short could not be finished. | Repeat `runs prune --yes`: a run that is only partly removed is hidden and has lost its seal, and the next prune finishes it. If the same row fails again, fix the cause that it names, or remove the directory that `left` names yourself. A run that changed meanwhile is not an error: it is listed under skipped. |
| `python-version` | configuration | The Python interpreter is older than the supported floor. | Install Python 3.12 or later, then re-run `doctor`. |
| `resource-policy-invalid` | configuration | The resource policy or admission wait is invalid | Review the resource policy and CLI overrides against RESOURCES.md. Use finite supported limits and a lock wait in 0..3600 seconds; correct the input before dispatch. |
| `root-user-refused` | configuration | The runner was started as root without an explicit non-zero --uid. | Run as a non-root host user, or pass a non-zero --uid and prepare the ownership of the evidence and project directories. |
| `run-busy` | infrastructure | Another `runs prune` works in this results directory, or `runs prune` is removing the run that apply was given. | Wait until the other command has ended, then repeat this one. If `runs prune` removed the run, it is gone: run the plan again. |
| `run-not-applicable` | configuration | The run left no separate change to show or apply, for example because it ran in place. | Name a run that worked on a copy of a project and reached its change record. The files of an in-place run are already in the project. |
| `run-not-found` | configuration | No run exists in the results directory, or the results directory cannot be read. | Pass --run with an existing run directory or --results-dir with the directory that holds runs. |
| `run-not-passed` | configuration | The run did not end as PASS, so its change is not applied by default. | Read the result and the diff of the run. Pass --allow-failed only if you want this change although the run did not pass. |
| `run-not-sealed` | configuration | The run has no sealed result, so its change is not final. | Wait for the run to end (`status --watch`), or name a finished run with --run. |
| `run-owner-proof` | configuration | An owner proof in the host registry covers every file of the run directory, or whether one does cannot be told; a record that apply wrote there would stop later runs under that lease from starting. | Leave the run directory as it is. Write the change to a file with `diff --patch FILE` and apply that patch to the project yourself, for example with `git apply FILE`. |
| `runtime-modified` | infrastructure | A file of the installed skill (a runtime helper or the pinned browser policy) is missing, changed, or is not a regular reviewed file. | Do not edit the installed skill during a run. Reinstall the skill from its reviewed source, then start a new run. |
| `secret-store-insecure` | configuration | The secret store is not owner-only, is a symbolic link, lies inside the project or cannot be read or written to by you. | Run the command the message names: `chmod 700 <store>` for the directory, `chmod 600 <file>` for a key, `chmod u+w <store>` for a store that you cannot store a key in. Store and keys must belong to you and not be symbolic links; store a linked key again with `secrets set`. |
| `selection-conflict` | configuration | An agent stage binding has more than one owner. | Choose one explicit owner for each agent stage binding. |
| `session-unusable` | infrastructure | The Pi session of a stage cannot be read or continued safely. | Do not edit or move session files under the run directory; start a new attempt instead of continuing this stage. |
| `setup-failed` | configuration | A setup command of the plan failed. | Read the log of the setup stage named in the message, fix the command or the project and re-run. |
| `state-directory-earlier-name` | configuration | A per-user state or configuration directory has the earlier name, or both names exist. | Follow the remedy of the doctor row for your case. Never rename, move or delete either directory or create the current-name one by hand. Details: references/HARNESSES.md, "Earlier and current names". |
| `steering-refused` | configuration | The steering message is empty or too large. | Send a non-empty message of at most 128 KiB. |
| `symlink-refused` | configuration | A runner directory, record or control channel is a symbolic link or not a regular file of this user. | Replace the link with a real directory or file owned by this user, or pass another path, then re-run. |
| `task-invalid` | configuration | The task text is empty, too large or not UTF-8 text. | Pass a non-empty UTF-8 task of at most 100000 bytes with --task or --task-file. |
| `tmp-not-writable` | infrastructure | The image does not give containers a writable noexec /tmp for every user id. | Use an image without a VOLUME or mount on /tmp, and a Docker Engine that honours --tmpfs; see the /tmp paragraph in references/SECURITY.md. |
| `too-many-links` | configuration | The protected paths hold links to more targets than the runner can guard. | Protect fewer paths, or remove or replace the links below the protected paths, then re-run; a run is never started with only part of the protected set guarded. |
| `transient-retries-unsupported` | configuration | transient_retries was set on an endpoint that is served through the indexed gateway. | Omit transient_retries: the indexed gateway quarantines an uncertain upstream request, so retries apply only to direct endpoints. |
| `unclassified` | infrastructure | A failed record matched no documented outcome, so it is not blamed on the model. | Read result.json and the stage logs, then report the record as a runner defect. |
| `uncopied-path-exists` | configuration | The change would replace something in the project that the run never copied. | Compare the two versions yourself, or move the path that the message names out of the project and run the plan again. |
| `unsafe-change-path` | configuration | The change names a path or a link that could leave the project, a reserved directory, or two spellings of one path. | Nothing of this change is applied. Review the path that the message names and make that part of the change yourself. |
| `unsafe-workspace-patch` | configuration | A workspace patch was refused as unsafe. | Send only reviewed, regular-file changes inside the workspace, then try again. |
| `unsupported-agent-profile` | configuration | The agent profile is not supported by the selected Pi release. | Choose a profile that the selected release admits (see AGENT-PROFILES.md) or omit --agent-profile. |
| `unsupported-api-adapter` | configuration | The inference environment selects an API adapter that is not reviewed for this Pi release. | Select the reviewed Chat Completions adapter for the exact Pi release. |
| `unsupported-engine` | infrastructure | The container engine behind the docker command is Podman, not Docker. | Install Docker Engine or Docker Desktop and make the `docker` command use it: remove the podman-docker shim, or select a Docker context or DOCKER_HOST that does not lead to Podman. Then re-run `doctor`. |
| `unsupported-event-contract` | configuration | The event contract is not the one the reviewed Pi release requires. | Use the agent_settled event contract; process-exit completion is historical inspection only. |
| `unsupported-pi-release` | configuration | The image or request names a Pi release that is not reviewed for this runner. | Select an explicitly reviewed Pi <releases> native image. Verify the observed version and contract; do not bypass admission or fall back to another release. |
| `unsupported-pi-settings` | configuration | The endpoint settings are not supported by the selected Pi release. | Review PI-COMPATIBILITY.md; omit numeric reasoning budgets for this profile or qualify the explicitly selected release. |
| `verdict_unavailable` | infrastructure | The verdict could not be derived from a malformed record. | Read result.json directly; the record is malformed and should be reported as a runner defect. |
| `workspace-changed` | configuration | The copy in the run directory is no longer what the run recorded. | Something changed workspace/ after the run ended. Run the plan again, or compare and copy the files yourself. |
<!-- END GENERATED: reason-codes -->
