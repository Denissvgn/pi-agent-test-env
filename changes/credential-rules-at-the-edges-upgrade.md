kind: upgrade-note
With 4.11.0 or earlier, a `${NAME}` in an endpoint file or in a catalog entry could bring an application credential into files that stay on the disk in clear text. Look at `model`, `base_url` and `host_base_url` in these places; they show the values that were put in:

- each experiment directory: `inputs/endpoints/*.json`, and for an experiment with a catalog also `inputs/inference-bindings/*.json`
- each run directory in the results directory (`--results-dir`, or the default one): `summary.json`, `result.json` and `controls/*/endpoint.json`
- each compiled application plan, also below `inputs/application/` of an experiment: `inference.json`
- the catalog of model environments: `catalog.json` in the directory of `--catalog-dir` or `PI_LAB_CATALOG_DIR`, else the default one; `env inspect ID --private` shows an entry
- the saved environment: the file that `env path` names

If one of them is a credential, replace the credential where it was issued, since every trial or run with that endpoint also sent it to the model server, in the address or as the model id. Then register the entry again with `env update`, save the environment again with `env save`, and delete the experiment directory with its `runs/`, the run directories, the compiled plan and every copy of them. The commands that register or save an environment cannot tell an application credential from another value, since no plan is named there: they still write what the variable holds. Files that hold only addresses and model ids need nothing.
