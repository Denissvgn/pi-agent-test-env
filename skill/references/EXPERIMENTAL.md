# Experimental features

Experimental features are frozen in this release. They receive fixes for defects that affect the stable path, and no new capability.

A feature is experimental when [QUALIFICATION.md](../QUALIFICATION.md) marks it so: the release campaign does not exercise it, or exercises only part of it. Use one only when the user asks for it, and report what it produced as unqualified. Qualification never transfers to another image, model or configuration. The platforms and Pi releases that are supported at all are on [SUPPORT.md](SUPPORT.md).

"Established" below is what this release records. For the features whose status depends on a campaign (transient retries and the registry commands), that is the state before any campaign has exercised them.

| Feature | Status | Platform limit | Established | Not established | Reference |
|---|---|---|---|---|---|
| Compiled application client and native call budgets | Experimental; partial native qualification | Native linux/arm64 Docker daemon only; any other daemon is refused with `feature-requires-arm64` | Offline tests; native observations on Pi 0.87.1 and 1.2.0, each tied to the code, image and model of its time | Any observation on Pi 1.5.2, 1.11.0 or 1.12.0; authenticated browser workflows | [APPLICATION-CLIENT.md](APPLICATION-CLIENT.md) |
| Application owner cleanup | Experimental | The application helper containers it acts on are linux/arm64 | Conformance on synthetic temporary histories | A real owner cleanup or replay | [APPLICATION-OWNER-CLEANUP.md](APPLICATION-OWNER-CLEANUP.md) |
| Legacy owner proof | Experimental | As application owner cleanup | Conformance vectors and fault checks on synthetic histories | A real legacy owner cleanup or replay; no real standard-workspace producer is registered | [OWNER-CLEANUP-COMPATIBILITY.md](OWNER-CLEANUP-COMPATIBILITY.md), [APPLICATION-OWNER-READER.md](APPLICATION-OWNER-READER.md) |
| Operation SDK | Experimental | Linux ARM64 with CPython 3.12.13 in a read-only container; other Python versions and native macOS or Windows execution are unsupported | Fixture-only integration checks | Real credential delivery, model or browser execution, owner-history recovery | [OPERATION-SDK.md](OPERATION-SDK.md) |
| Direct-endpoint `transient_retries` | Experimental | None of its own; only Pi 1.2.0, 1.5.2, 1.11.0 and 1.12.0 accept it, and an indexed binding refuses it | Offline tests | A campaign run with retries on | [PI-COMPATIBILITY.md](PI-COMPATIBILITY.md#transient-provider-retries) |
| `registry-inspect` and `registry-recover` | Experimental | None of their own | Offline tests | A campaign run that uses them | [REGISTRY-RECOVERY.md](REGISTRY-RECOVERY.md) |
| `--network endpoint-only` | Experimental | None of its own; not combined with indexed or parallel execution, compiled plans or native tool budgets | Offline tests with a synthetic Docker engine, also for serial experiments; the proof on Docker Desktop for macOS and on hosted Ubuntu 24.04 runners (ARM64 and AMD64); a preflight, runs and their cleanup against a stub HTTP server on Docker Desktop for macOS | A preflight or a run on a native Linux engine; the minimum Docker version; a run with a real model; an experiment on a real engine; the campaign cells | [SECURITY.md](SECURITY.md#network-modes-and-endpoint-only) |
| `verdict` and `usage_summary` | Experimental | None | Offline tests; both are recorded for every run of the release campaign | Use of either by a calling program in a campaign | [EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md#verdict-for-callers) |
| Run budget options (`--max-turns`, `--max-total-tokens`, `--agent-timeout-seconds`) | Experimental | None; refused together with `--compiled-plan` | Offline tests | A campaign run that sets them | [EVALUATION-CONTRACT.md](EVALUATION-CONTRACT.md#usage-summary-and-run-wide-budgets) |
| Lock holder report | Experimental | None | Offline tests | A campaign run that meets a busy lease | [RESOURCES.md](RESOURCES.md) |
| Run labels, `leftovers` and `cleanup --run` | Experimental | None | Offline tests | A campaign run that leaves containers behind | [REGISTRY-RECOVERY.md](REGISTRY-RECOVERY.md#what-one-run-left-behind) |
