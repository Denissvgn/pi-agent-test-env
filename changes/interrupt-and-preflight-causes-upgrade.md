kind: upgrade-note
Programs that decide on the verdict or the reason of a run may have to change for a failed endpoint
preflight and for an interrupted run. Records of earlier releases are not rewritten and show the
verdict they were sealed with.

- A run that `steer --interrupt` stopped, without a continuation, is `cancelled` with attribution
  `operator` and `verdict.reason` `interrupted`. v4.11.0 said `agent_incomplete` with attribution
  `model`, or `infrastructure_fault` with `recovery_error` when there was no session to continue from.
  `status` stays `FAIL` and the exit code 1, so do not take `cancelled` for `INTERRUPTED`.
- A failed preflight of `run` and `smoke` names its cause. v4.11.0 said `endpoint_error` with
  `infrastructure.reason` `LabError` and `verdict.reason` `process_error` for every row below. Now
  both reason fields hold the code.

  | What is wrong | Outcome now | Reason now |
  |---|---|---|
  | The server rejects the key (401, 403) | `endpoint_auth_failed` | `endpoint-auth-failed` |
  | The server cannot be reached | `endpoint_unreachable` | `endpoint-unreachable` |
  | The server does not list the model | `blocked`, attribution `configuration` | `model-not-found` |
  | The context of the endpoint file is larger than the server's | `blocked`, attribution `configuration` | `context-too-small` |
  | The server redirects | `endpoint_error` | `endpoint-redirected` |
  | Another HTTP error, such as 500 | `endpoint_error` | `endpoint-error` |
  | Anything else | `endpoint_error` | `preflight-failed` |

- `preflight` gives a `reason` and a `remedy` for every failure. v4.11.0 gave neither for an HTTP 500,
  among others.
