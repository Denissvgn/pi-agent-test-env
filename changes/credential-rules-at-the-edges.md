kind: fixed
- `experiment-prepare` now also refuses an endpoint file whose `${NAME}` holds an application credential that a plan of the experiment names, as `run` does. Before, it compared the value with the key of the endpoint only.
- A prompt file that is replaced or removed while the plan is read is reported as replaced, not as unreadable UTF-8 text.
- The record of a run says `"redaction": "skipped_short_key"` only when the key of the endpoint is short, no longer when a short application credential was refused.
