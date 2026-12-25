kind: added
Experiments handle outages and public tasks better:

- A serial experiment with direct endpoints (schema 1) accepts `"network": "endpoint-only"`, so its agents reach only the model endpoint. `EXPERIMENTS.md` now warns that agents have internet access under `bridge` and can look up public solutions.
- `experiment-run` and `experiment-resume` accept `--lock-wait-seconds`, for the image check and for every trial.
- Their printed summary counts `passed_this_call`, `blocked_this_call` and `agent_not_started_this_call`.
