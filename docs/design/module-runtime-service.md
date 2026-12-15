# Module runtime service — the `simulate()` contract over HTTP

**Status:** proposal / working scaffold (2026-11-30). Opened to settle *how
simulation-core provides a concrete runtime service for modules* — today that is
possible only ad hoc, by wiring a generic python service per model.

## Problem

A host runtime (the Praenora runtime, `praenora-runtime-pyenv`) needs to run
simulation-core **modules** as a service. Until now the only served surface was
`serving.ServedModel` / `model_server` — a single SBML model wrapped as a
Tellurium process behind a one-route `POST /step`. Running a *module* (a
registered composite, a curated `inflect-models-db` slug) as a service meant
hand-writing a python service around it each time. There was no single contract
a host could call for any module.

## The contract

`viva_simulation_core.runtime_service.runtime_app()` builds one ASGI app that
exposes the repo's front door — `simulate()` — over HTTP, so **any** module runs
through **one** contract:

| Route | | |
|---|---|---|
| `GET /health` | liveness + capability | `{ok, engines_available, engines_applicable_sbml}` |
| `GET /catalog` | building blocks **and** runnable models | `{modules: [{name, kind, address}, …], models: [{model, kind, …}, …]}` |
| `POST /simulate` | run a module | `SimulationResult` JSON: `{results, engine, wall_s, verification, provenance}` |

`POST /simulate` body (only `model` is required; the rest mirror
`SimulationRequest`):

```json
{"model": "<composite-id | models-db slug | SBML/Antimony text>",
 "engine": "tellurium", "cross_engine": "copasi",
 "duration": 7200, "interval": 60, "observables": ["MAP", "SVR"],
 "parameters": {}, "scenario": "aseptic-death", "model_format": "antimony"}
```

**`GET /catalog` has two lists, deliberately distinct.** `modules` are the registered
process / step **classes** — composition building blocks, *not* runnable on their own.
`models` are what you can actually pass as `/simulate`'s `model`: every registered
**composite** id (its full dotted string, e.g.
`viva_simulation_core.composites.sepsis_sbml.sepsis_sbml`) plus every curated
**inflect-models-db** slug (its user-facing form, e.g. `reynolds-2006-acute-inflammation`;
the internal `modelsdb_*` composite is not double-listed). This is the **discovery
surface a host runtime reads to know what it can simulate** — a Praenora simulation
provider calls `GET /catalog` → `models[].model` → `POST /simulate {model}`, with no
out-of-band knowledge of the workspace's ids.

## How a Praenora `praenora.simulation` provider consumes this

A Praenora provider/module is a **native C-ABI `.so`** (the module-manifest schema has
`abi` / `library` / `platform`, no Python entry point), so the host side is C++ regardless.
It reaches this service two equivalent ways, both over the `simulate()` contract this file
defines:
- **In-process (what the pyenv is for):** the provider embeds `praenora-runtime-pyenv`'s
  CPython — which already bundles `viva_simulation_core` — and calls `simulate()` /
  `runtime_app()` directly. No socket.
- **Over HTTP:** the provider forwards `praenora.simulation@0.simulate` to this app's
  `POST /simulate` (discovering models via `GET /catalog`).
Either way, **this app is the complete sim-core side**: a provider needs no sim-core
knowledge beyond these three routes. The native `.so` is the only remaining piece and
belongs to the praenora-runtime side.

`model` is read exactly as `simulate()` reads it (dotted id → registered
composite; a bare string that is a curated slug → the card; otherwise SBML /
Antimony). An engine the model cannot use comes back as **422** with
`simulate()`'s own actionable message (`EngineNotApplicable` /
`EngineNotInstalled`), never a 500 — the host sees the same error contract as a
library caller. The response carries the full `VerificationReport` (ran / finite
/ admissible / cross-engine / reproduces-card), so every served run is
self-verifying.

Launch: `uv run viva-sim runtime --host 0.0.0.0 --port 8000` (needs the `serve`
extra: `starlette` + `uvicorn`). It is a thin wrapper over `runtime_app()`, which
a host can also mount into its own ASGI stack.

## Deliberately out of scope (the "work out how" to settle together)

This scaffold is the capability + contract, not a production service. Left to the
host runtime, and open for discussion:

- **Process model.** No worker pool. Each `/simulate` runs in the request; a
  `cross_engine=` run already shells out to a subprocess (tellurium + COPASI
  cannot share a process). A host that wants concurrency or isolation per run
  owns that.
- **Lifecycle / statefulness.** `/simulate` is stateless (one request = one run).
  Stepping a long-lived module (the `/step` surface in `serving.py`) is a
  separate, stateful concern not yet unified here.
- **AuthN/Z, TTL, quotas, persistence of results.** None — the host provides them.
- **Streaming / long runs.** Responses are whole-result JSON; a long BioGears run
  blocks the request. Chunked/streamed output or a job+poll shape is a future
  option (compose-api already offers a job contract for the container path — see
  `docs/design/prebuilt-image.md`).
- **Module discovery across the host.** `/catalog` lists what `build_core()`
  registered in *this* process; a multi-bundle host may want a richer registry.

## Relation to the other shipping paths

This is the **in-process, library-level** service (what the pyenv bundle can
expose directly, since it already holds the full `simulate()` capability). It is
orthogonal to the **container** path (`docs/design/prebuilt-image.md`, the
compose-api image + job contract): same `simulate()` underneath, different
delivery. Neither is built from the other.
