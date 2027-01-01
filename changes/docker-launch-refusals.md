kind: fixed
Docker launch refusals identify the failing phase and carry an infrastructure reason in the sealed run and report.
Standalone `preflight` and `ensure-image` retain the phase and process receipt when Docker refuses the image probe.
A started workload that exits 125 keeps its process exit and normal stage outcome.
A refusal after a completed agent preserves that agent's evidence and invalidates the overall invocation.
