# Glossary

Each term is defined once. Where a word has more than one meaning, each meaning is listed
with where it applies.

- **admission**: The check, made under the host lease, that lets an operation begin; it
  confirms the environment, the image and the registry capacity. A refused admission starts no container.
- **cell**: One planned combination of case, configuration and trial position in an experiment's matrix. A matrix holds at most 64 cells ([EXPERIMENTS.md](EXPERIMENTS.md)).
- **cohort**: A group of trial results that an experiment report compares together. Assisted and retry cohorts are reported separately.
- **environment**: Three meanings.
  - *Saved model environment*: the server base URL, model and key name that `env save` stores in the configuration directory. Used by `env`, `run`, `smoke` and `preflight` when no `--endpoint` is given.
  - *Reviewed environment file*: a JSON file given with `--environment` that adds capabilities to the image probe. Used by `ensure-image`, `doctor` and the run commands.
  - *Indexed environment*: an entry in the offline catalog, selected with `--id`. Used by the `env` offline subcommands (`list`, `inspect`, `register`, `update`, `revoke`, `delete`).
- **lease**: The host-wide lock, `operation.lock` in the state directory, that one operation at a time holds for a host user. The kernel releases it when the holding process ends, so the file stays.
- **native**: Three meanings.
  - *Native platform*: the CPU architecture of the Docker daemon (`linux/arm64` or `linux/amd64`, set with `--platform`). Images for it run without emulation.
  - *Native budget*: the frozen call and time limits of a compiled application stage. Experimental; see [APPLICATION-CLIENT.md](APPLICATION-CLIENT.md).
  - *Native tools*: Pi's built-in tools (read, write, bash and the others), whose declarations are reviewed per Pi release. They are not the custom tools an agent profile registers.
- **oracle**: The declared check that judges a case's result in an experiment. Results of different oracles are never averaged together.
- **profile**: Three meanings.
  - *Image profile*: `core` or `browser`, set with `--profile`. It selects the capabilities the image must have.
  - *Agent profile*: a reviewed tool contract, validated with `validate-agent-profile` and selected with `--agent-profile`. See [AGENT-PROFILES.md](AGENT-PROFILES.md).
  - *Application profile*: the reviewed application profile that a compiled application variant fixes ([APPLICATION-CLIENT.md](APPLICATION-CLIENT.md)).
- **qualification**: A recorded campaign that ran a stated scope (a Pi release, a platform, an image and a model) and passed. A reviewed release has only its contract checked; it is qualified only when a campaign ran it ([QUALIFICATION.md](../QUALIFICATION.md)).
- **reason code**: The stable word that a blocked or failed command records, listed in the table of [TROUBLESHOOTING.md](TROUBLESHOOTING.md).
- **receipt**: A JSON record that a command writes as proof of its own result, such as the image receipt of `ensure-image` (`document_type` `image_receipt`). It describes the moment it was written; a later change to the image or the environment needs a new receipt.
- **segment**: One continuous Pi session inside a stage. A recovered stage continues in a new segment that links to the earlier one, and only the parent authorizes that link ([EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md)).
- **snapshot**: The copy of the project that a run mounts by default, so the original project is not mounted. Omissions are listed under `copy` in `summary.json` ([SECURITY.md](SECURITY.md)).
