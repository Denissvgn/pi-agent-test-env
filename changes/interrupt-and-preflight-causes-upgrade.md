kind: upgrade-note
Programs that decide on the verdict or the reason of a run may have to change for a failed endpoint
preflight and for an interrupted run. Records of earlier releases are not rewritten and show the
verdict they were sealed with.

- A run that `steer --interrupt` stopped, without a continuation, is `cancelled` with attribution
  `operator` and `verdict.reason` `interrupted`, unless an earlier row of the verdict precedence
  applies, such as changed protected inputs. v4.11.0 said `agent_incomplete` with attribution `model`,
  or `infrastructure_fault` with `recovery_error` when there was no session to continue from.
  `status` stays `FAIL` and the exit code 1, so do not take `cancelled` for `INTERRUPTED`.
- A run whose agent had ended with a failure before the interrupt reached it, and that no continuation
  followed, keeps its outcome. Where that is `agent_incomplete`, `verdict.reason` is now
  `process_error`; v4.11.0 said `interrupted`. `termination.reason` still says `interrupted`.
- A failed preflight of `run` and `smoke` names its cause. For each row below, v4.11.0 said
  `endpoint_error` with `infrastructure.reason` `LabError` and `verdict.reason` `process_error`. Now
  both reason fields hold the code.

  | What is wrong | Outcome now | Reason now |
  |---|---|---|
  | The server rejects the key (401, 403) | `endpoint_auth_failed` | `endpoint-auth-failed` |
  | The server cannot be reached | `endpoint_unreachable` | `endpoint-unreachable` |
  | The server does not list the model | `blocked`, attribution `configuration` | `model-not-found` |
  | The context of the endpoint file is larger than the server's | `blocked`, attribution `configuration` | `context-too-small` |
  | Another HTTP error, such as 500 | `endpoint_error` | `endpoint-error` |
  | Anything else whose process ended with an error exit | `endpoint_error` | `preflight-failed` |

- A model server that answers with a redirect is refused: `endpoint_error` with `endpoint-redirected`
  in both reason fields, and the same reason from `preflight`. v4.11.0 followed the redirect, so `run`,
  `smoke` and `preflight` could pass when the target answered; when the target of a `run` or `smoke`
  failed, it said `endpoint_error` with `LabError`.
- `preflight` gives a `reason` and a `remedy` for every failure. v4.11.0 gave neither for an HTTP 500,
  among others.
