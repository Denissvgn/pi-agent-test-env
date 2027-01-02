kind: fixed
`run` and `smoke` now report the same command exit in their result, verdict and
JSON failure diagnostic. Agent-stage refusals keep the run exit, missing endpoint
keys keep exit 3, and unexpected runner exceptions keep exit 70. Stage process
statuses remain available in the evidence.
