kind: fixed
- `experiment-prepare` and `compile-application-plan` now refuse an endpoint that holds a stored application credential which a plan names, whether it comes from a `${NAME}` in the endpoint file, the text of that file, the saved environment or a catalog entry. A run or trial with a catalog entry refuses it too. Before, they compared the endpoint with its own key only, or did not compare it.
- A prompt file that is replaced or removed while the plan is read is reported as replaced, not as unreadable UTF-8 text.
- The record of a run says `"redaction": "skipped_short_key"` only when the key of the endpoint is short, no longer when a short application credential was refused.
