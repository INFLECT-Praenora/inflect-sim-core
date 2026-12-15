# Ensemble simulation → zarr for UQ — design

**Date:** 2026-12-15
**Status:** approved (interactive brainstorm)

## Intent & why

The inflect runtime needs to hand `inflect-sim-core` **an array of models + per-run
metadata**, have sim-core run them **efficiently**, and get back the results as a
**single zarr store laid out for downstream uncertainty-quantification (UQ)**. Today
the simulator contract (`simulate()`) is strictly one-model-in / one-result-out, so
there is no batch surface, and the workspace's default emitter is forced to `sqlite`
because the XArray/zarr emitter truncates runs. This builds the batch surface and makes
the XArray emitter the reliable default.

## Goals

- A batch API `simulate_ensemble(members, request, *, out_uri)` over the existing
  `simulate()`, driving members across a multiprocessing pool.
- A **general ensemble**: members may be distinct models AND/OR carry per-member
  parameter overrides + free-form metadata.
- Output: **one zarr store** readable by `xarray.open_zarr`, laid out as a rectangular
  `(member, time)` UQ cube with inputs (parameters/metadata) as `member` coordinates.
- Make the **XArray emitter the default** (`workspace.yaml default_emitter: xarray`)
  after fixing the truncation that forced `sqlite`.
- Expose it over HTTP on the runtime service (`POST /simulate_ensemble`).

## Non-goals / anti-goals

- Not a ragged-ensemble: all members share one time grid (duration/interval/observables).
  A member needing a different horizon is a *separate* ensemble. (Keeps the cube
  rectangular — the thing UQ tools want.)
- Not a distributed/Ray executor in this pass (multiprocessing only; Ray is a later
  swap behind the same API).
- Not changing `simulate()`'s single-run contract.
- The ensemble zarr is **not** produced by routing members through the per-step emitter
  (see Approaches).

## Constraints

- Two repos. `viva-emitters` is a separate PyPI package (`~/code/viva-emitters`,
  currently 0.4.4), consumed here as a base dep.
- inflect-sim-core invariants (see CLAUDE.md): pin-by-sha across pyproject +
  `override-dependencies` + `workspace.yaml`; `test_pins`, `test_engine_imports_declared`;
  engines lazy; `build_core()` is the core; `uv lock --check` in CI.
- `simulate()` returns full `results` in memory (`{"time":[...], obs:[...]}`) plus
  `wall_s`, `verification`, `provenance` — the ensemble stacks these.

## Approaches (considered → chosen)

**Ensemble zarr producer:**
- **(A) Parent assembles, one-shot write — CHOSEN.** Workers return trajectories; the
  parent stacks them into one `xarray.Dataset` (`member × time`) and writes the zarr
  once. Simple, deterministic, full control of the UQ layout, no concurrent-write
  complexity, independent of the emitter buffer fix.
- (B) Route every member through the XArrayEmitter per-step path into one store with a
  `member` partition. Most literally "the emitter accommodates ensembles" and reuses
  emitter infra, but couples the ensemble to the async buffer + concurrent writes.
  Rejected: more moving parts, worse control of the cube.

**Execution:** multiprocessing pool (chosen) vs Ray vs serial. Pool = parallel, no heavy
dep, isolates roadrunner state per worker; Ray deferred behind the same API.

**Emitter default:** fix the buffer then flip the default (chosen) vs direct-write only.
The user wants the XArray emitter to be the reliable default, so root-cause the
truncation.

## The design

### API (inflect-sim-core, `contract.py`, exported from `__init__`)

```python
@dataclass
class EnsembleMember:
    model: str                      # antimony/SBML text, a registered composite id, or a curated slug
    model_format: str = "antimony"
    parameters: dict = field(default_factory=dict)   # per-member overrides = the UQ sample point
    metadata: dict = field(default_factory=dict)      # free-form tags: sample_id, draw, group, ...

@dataclass
class EnsembleRequest:              # shared across all members -> rectangular cube
    duration: float = 3600.0
    interval: float = 60.0
    observables: list[str] | None = None
    engine: str = "tellurium"
    verify: tuple[str, ...] = ("ran", "finite", "admissible")
    bounds: dict | None = None
    max_workers: int | None = None  # process-pool size; None -> os.cpu_count()

@dataclass
class EnsembleResult:
    out_uri: str
    n_members: int
    observables: list[str]
    dims: dict                      # {"member": N, "time": T}
    members: list[dict]             # per-member: {index, metadata, parameters, verification, wall_s, error?}
    wall_s: float                   # total ensemble wall time
    provenance: dict

def simulate_ensemble(members: list[EnsembleMember | dict],
                      request: EnsembleRequest | None = None, *,
                      out_uri: str, **kwargs) -> EnsembleResult
```

- Each member runs through the existing `simulate()` (one-model path) in a worker, with
  the shared `EnsembleRequest` fields + the member's `parameters`.
- A member that fails (raises `SimulationFailed`/`ValueError`) does not abort the
  ensemble: its row is all-NaN and its `members[i].error` records the reason; its
  `ran` coord is False.

### Zarr / xarray layout (the UQ contract)

`xarray.open_zarr(out_uri)` →
- **dims:** `member` (0..N-1), `time` (T)
- **data variables:** one per observable — `MAP(member, time)`, `PB(member, time)`, …
  (float; NaN where a member didn't produce it / failed)
- **coordinates (all along `member` unless noted):**
  - `time` (seconds) — shared axis
  - `member` — integer index
  - `param_<name>(member)` — one per parameter varied across members (inputs ↔ outputs)
  - caller metadata keys, e.g. `sample_id(member)`
  - `ran(member)`, `finite(member)`, `admissible(member)` — bool verification
- **root attrs:** `engine`, `duration`, `interval`, `observables`, `provenance`,
  `created_at`, sim-core version. Zarr is consolidated-metadata so `open_zarr` is fast.

### Execution

`concurrent.futures.ProcessPoolExecutor(max_workers)`; each task calls `simulate()` on
one member and returns `(index, results, wall_s, verification, error)`. The parent
pre-allocates the `(member, time)` arrays, fills each row as results arrive, builds the
Dataset + coords, and `ds.to_zarr(out_uri, mode="w", consolidated=True)`. Worker
isolation also sidesteps the tellurium/COPASI shared-libSBML hazard.

### Runtime service

`POST /simulate_ensemble` (needs the `serve` extra): body = `{members: [...],
out_uri, ...EnsembleRequest fields}`; returns the `EnsembleResult` as JSON (the zarr
URI + per-member summary). Errors mirror `/simulate`'s contract (422 for bad member
model/engine/time window). The zarr itself is on the server's filesystem / the given
`out_uri`.

### Emitter default (viva-emitters)

Root-cause the XArray emitter's async write-buffer under-fill: the size-3 buffer flushes
non-deterministically so interval-chunked SBML runs record fewer ticks than executed
(`run_runner` then rejects the run as truncated). Fix so every executed tick is durably
written (deterministic flush / await all enqueued writes before close). Add a regression
test that an interval-chunked run records exactly the executed ticks. Release a new
`viva-emitters`; bump the pin in inflect-sim-core; set `workspace.yaml
default_emitter: xarray`.

## Left to the builder

- Exact Dataset construction (xarray/zarr chunking along `member`; dtype of metadata
  coords — strings vs object).
- Whether `param_<name>` coords cover the union of all members' parameter keys (yes;
  missing → NaN/empty).
- The precise viva-emitters flush fix (systematic-debugging during implementation).
- Signature/field bikeshedding consistent with existing `SimulationRequest` naming.
