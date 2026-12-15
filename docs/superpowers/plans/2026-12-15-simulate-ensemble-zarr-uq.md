# Ensemble simulation → zarr for UQ — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the inflect runtime a batch surface — hand sim-core an array of models (+ per-member parameters/metadata), run them across a process pool, and return one zarr store laid out for downstream UQ; and make the XArray emitter the reliable default.

**Architecture:** A new `simulate_ensemble()` over the existing `simulate()`. Members run in a `ProcessPoolExecutor`; the parent stacks the returned trajectories into one `xarray.Dataset` (`member × time`) with inputs/metadata/verification as `member` coordinates and writes it to zarr once. Separately, root-cause and fix the `viva-emitters` XArray async-buffer truncation, release it, and flip `workspace.yaml` to `default_emitter: xarray`.

**Tech Stack:** Python 3.12, process-bigraph, xarray + zarr, numpy, `concurrent.futures`, tellurium (default engine), Starlette (runtime service), pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-15-simulate-ensemble-zarr-uq-design.md`

## Global Constraints

- **Two repos, one worktree each.** Repo B = `inflect-sim-core` (branch `feat/simulate-ensemble-zarr-uq`, already created). Repo A = `viva-emitters` (new worktree off its `origin/main`, currently v0.4.8). Never commit in a canonical `~/code/<repo>` checkout.
- **No AI attribution** in commits or PRs.
- **inflect-sim-core invariants:** pins are `@<sha>` consistent across `pyproject.toml` + `[tool.uv] override-dependencies` + `workspace.yaml` (`test_pins`); every `viva-*` engine extra is a `mode: reference` import (`test_engine_imports_declared`); engines stay lazy (nothing reached by `import viva_simulation_core` / `build_core()` imports an engine at module load); `uv lock --check` must pass; tellurium is the default engine and a base dependency.
- **Ensemble shape:** one shared time grid (`duration`/`interval`/`observables`) → rectangular `(member, time)` arrays. Variation lives in each member's model + parameters + metadata.
- **A failing member never aborts the ensemble:** its row is all-NaN, `ran(member)=False`, and `members[i].error` records the reason.
- Run commands from the worktree `.venv` (`uv sync --inexact --extra dev --extra serve`; add `--extra all` only when a task needs non-tellurium engines).

## Review Focus

- **Members with different parameter keys** → the zarr's `param_<name>` coords must be the union over members; a member missing a key gets NaN/empty there, not a crash.
- **A member that raises mid-run** (`SimulationFailed`/`ValueError`) → ensemble completes, that row is NaN, `ran=False`, error recorded; other members unaffected.
- **An observable a member doesn't emit** → NaN in that `(member, ·)` slice, `finite`/`admissible` reflect it; no KeyError.
- **Non-finite values** (inf/nan from the engine) → written as NaN, `finite(member)=False`.
- **Reopen round-trip:** `xarray.open_zarr(out_uri)` returns the same dims/coords/vars without needing to recompute (consolidated metadata); a 1-member and an empty-member ensemble both behave (empty → `ValueError` with a clear message, not a zarr crash).

---

## Task 1 (inflect-sim-core): ensemble dataclasses + serial `simulate_ensemble` → UQ zarr

**Files:**
- Create: `viva_simulation_core/ensemble.py`
- Modify: `viva_simulation_core/__init__.py` (export `simulate_ensemble`, `EnsembleMember`, `EnsembleRequest`, `EnsembleResult` via the lazy `__getattr__`)
- Modify (if needed): `pyproject.toml` base `dependencies` — ensure `xarray` and `zarr` are resolvable (they arrive transitively via `viva-emitters`, but the ensemble module imports them directly, so add them explicitly to base deps if a bare `import xarray`/`import zarr` is not guaranteed; relock + `uv lock --check`).
- Test: `tests/test_ensemble.py`

**Interfaces:**
- Consumes: `viva_simulation_core.contract.simulate`, `SimulationRequest`, `SimulationResult`.
- Produces:
  - `EnsembleMember(model: str, model_format: str = "antimony", parameters: dict = {}, metadata: dict = {})`
  - `EnsembleRequest(duration=3600.0, interval=60.0, observables: list[str]|None=None, engine="tellurium", verify=("ran","finite","admissible"), bounds: dict|None=None, max_workers: int|None=None)`
  - `EnsembleResult(out_uri: str, n_members: int, observables: list[str], dims: dict, members: list[dict], wall_s: float, provenance: dict)` with `as_dict() -> dict` (JSON-able, for the HTTP response in Task 3)
  - `simulate_ensemble(members: list[EnsembleMember|dict], request: EnsembleRequest|None=None, *, out_uri: str, **kwargs) -> EnsembleResult` (this task: serial execution; Task 2 adds the pool)
  - `_run_member(member: EnsembleMember, req: EnsembleRequest) -> dict` returning `{"index"?, "results": dict|None, "wall_s": float, "verification": dict, "error": str|None}` — module-level + picklable (Task 2 reuses it in workers).
  - `_assemble_dataset(members, rows, req) -> xarray.Dataset` and `_write_zarr(ds, out_uri)`.

- [ ] **Step 1: Write the failing test** — `tests/test_ensemble.py`

```python
import numpy as np, xarray as xr, pytest
from viva_simulation_core import simulate_ensemble, EnsembleMember, EnsembleRequest

ANT = "S1 -> S2; k*S1\nk=0.1\nS1=10\nS2=0\n"   # simple decay, antimony

def test_serial_ensemble_writes_uq_zarr(tmp_path):
    out = str(tmp_path / "ens.zarr")
    members = [
        EnsembleMember(model=ANT, parameters={"k": 0.1}, metadata={"sample_id": "a"}),
        EnsembleMember(model=ANT, parameters={"k": 0.3}, metadata={"sample_id": "b"}),
        EnsembleMember(model=ANT, parameters={"k": 0.5}, metadata={"sample_id": "c"}),
    ]
    res = simulate_ensemble(members, EnsembleRequest(duration=10, interval=1, observables=["S1"]), out_uri=out)
    assert res.n_members == 3 and res.out_uri == out
    ds = xr.open_zarr(out)
    assert ds["S1"].dims == ("member", "time")
    assert ds.sizes["member"] == 3 and ds.sizes["time"] == 11
    np.testing.assert_allclose(ds["param_k"].values, [0.1, 0.3, 0.5])
    assert list(ds["sample_id"].values) == ["a", "b", "c"]
    assert bool(ds["ran"].values.all())
    # faster decay -> lower S1 at the end
    assert ds["S1"].isel(member=2, time=-1) < ds["S1"].isel(member=0, time=-1)

def test_failing_member_is_nan_not_fatal(tmp_path):
    out = str(tmp_path / "ens.zarr")
    members = [EnsembleMember(model=ANT), EnsembleMember(model="this is not a model")]
    res = simulate_ensemble(members, EnsembleRequest(duration=10, interval=1, observables=["S1"]), out_uri=out)
    ds = xr.open_zarr(out)
    assert bool(ds["ran"].isel(member=0)) and not bool(ds["ran"].isel(member=1))
    assert np.isnan(ds["S1"].isel(member=1).values).all()
    assert res.members[1]["error"]

def test_union_of_param_keys(tmp_path):
    out = str(tmp_path / "ens.zarr")
    members = [EnsembleMember(model=ANT, parameters={"k": 0.1}),
               EnsembleMember(model=ANT, parameters={"S1": 5.0})]
    simulate_ensemble(members, EnsembleRequest(duration=5, interval=1, observables=["S1"]), out_uri=out)
    ds = xr.open_zarr(out)
    assert "param_k" in ds.coords and "param_S1" in ds.coords
    assert np.isnan(ds["param_k"].isel(member=1))  # member 1 didn't set k

def test_empty_members_is_value_error(tmp_path):
    with pytest.raises(ValueError, match="at least one member"):
        simulate_ensemble([], EnsembleRequest(), out_uri=str(tmp_path / "e.zarr"))
```

- [ ] **Step 2: Run to verify it fails** — `uv run pytest tests/test_ensemble.py -q`. Expected: FAIL (`simulate_ensemble` not importable).

- [ ] **Step 3: Implement `viva_simulation_core/ensemble.py`.** Dataclasses as in Interfaces. `_run_member` builds a `SimulationRequest(duration, interval, observables, engine, verify, bounds, parameters=member.parameters)`, calls `simulate(member.model, req, model_format=member.model_format)`, catches `(ValueError, RuntimeError)` → `{"error": str(e), "results": None}`. `simulate_ensemble`: validate non-empty (else `ValueError("ensemble needs at least one member")`), coerce dict members to `EnsembleMember`, run each via `_run_member` (serial here), then `_assemble_dataset` + `_write_zarr`. Dataset: data var per observable, shape `(len(members), T)`, filled per row (NaN where `results is None` or obs missing / non-finite). Coords: `time` (from the first successful member, else computed `np.arange`), `member` = range, `param_<name>` for the union of member parameter keys (NaN where absent), one coord per metadata key (object/str dtype; "" where absent), `ran`/`finite`/`admissible` bool from each member's verification. Root attrs: engine, duration, interval, observables (json), provenance, `created_at`. Write `ds.to_zarr(out_uri, mode="w", consolidated=True)`. Keep all engine/zarr imports inside the function body (lazy). Lazy-export the four names from `__init__.__getattr__`.

- [ ] **Step 4: Run tests** — `uv run pytest tests/test_ensemble.py -q`. Expected: PASS (install `xarray`/`zarr` if not present — they arrive with `vivarium-workbench`/`viva-emitters`; otherwise add to base deps in Task 4's lock).

- [ ] **Step 5: Commit** — `feat(ensemble): simulate_ensemble() writes an (member×time) UQ zarr (serial)`

---

## Task 2 (inflect-sim-core): multiprocessing executor

**Files:**
- Modify: `viva_simulation_core/ensemble.py`
- Test: `tests/test_ensemble.py` (add)

**Interfaces:**
- Consumes: `_run_member` (Task 1), `EnsembleRequest.max_workers`.
- Produces: `simulate_ensemble` runs members in a `concurrent.futures.ProcessPoolExecutor(max_workers or os.cpu_count())`; results reassembled by member index (order-independent). `max_workers=1` or `=0` → serial path (keeps a debuggable fallback).

- [ ] **Step 1: Write the failing test**

```python
def test_parallel_matches_serial(tmp_path):
    members = [EnsembleMember(model=ANT, parameters={"k": k}) for k in (0.1, 0.2, 0.3, 0.4)]
    req = EnsembleRequest(duration=10, interval=1, observables=["S1"])
    a = tmp_path / "s.zarr"; b = tmp_path / "p.zarr"
    simulate_ensemble(members, EnsembleRequest(**{**req.__dict__, "max_workers": 1}), out_uri=str(a))
    simulate_ensemble(members, EnsembleRequest(**{**req.__dict__, "max_workers": 4}), out_uri=str(b))
    import xarray as xr, numpy as np
    np.testing.assert_allclose(xr.open_zarr(a)["S1"].values, xr.open_zarr(b)["S1"].values)
```

- [ ] **Step 2: Run to verify it fails** (if Task 1 was already pool-based, this still pins order-independence). Expected: FAIL or absent behavior.
- [ ] **Step 3: Implement** the `ProcessPoolExecutor` path: submit `_run_member` per member, collect `(index, row)`, place by index. Ensure `EnsembleMember`/`EnsembleRequest` and `_run_member` are top-level (picklable). Guard against engine state leaking by running each member in a fresh worker (default pool behavior). `max_workers in (0,1)` → serial loop.
- [ ] **Step 4: Run tests** — `uv run pytest tests/test_ensemble.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** — `feat(ensemble): run members across a ProcessPoolExecutor`

---

## Task 3 (inflect-sim-core): runtime service `POST /simulate_ensemble`

**Files:**
- Modify: `viva_simulation_core/runtime_service.py`
- Test: `tests/test_runtime_service.py` (add a fast test; a real-engine ensemble run is `slow`)

**Interfaces:**
- Consumes: `simulate_ensemble`, `EnsembleRequest`, `EnsembleMember`.
- Produces: a `POST /simulate_ensemble` Starlette route. Body: `{"members": [{model, model_format?, parameters?, metadata?}, ...], "out_uri": "...", ...EnsembleRequest fields}`. Returns the `EnsembleResult` as JSON (`out_uri`, `n_members`, `observables`, `dims`, `members`, `wall_s`, `provenance`). Mirrors `/simulate`'s error contract: a bad member model/engine/time window or empty members → 422 with the `ValueError` message; a `model` that is a server path → 422 (never read files); other errors → JSON 500 naming the exception type.

- [ ] **Step 1: Write the failing test** (fast, no real engine): post an empty-members body and a path-as-model body, assert 422 with the expected messages; post a 2-member body with a trivial antimony model and assert 200 + a zarr written at `out_uri` under `tmp_path`, with `n_members == 2`. Mark the real-run assertion `slow` if it needs tellurium; keep the 422 cases non-slow.
- [ ] **Step 2: Run to verify it fails** — `uv run pytest tests/test_runtime_service.py -q -k ensemble`. Expected: FAIL (route 404).
- [ ] **Step 3: Implement** `_simulate_ensemble(request)` analogous to `_simulate`: parse body, build `EnsembleRequest` from known keys (drop unknowns), coerce members, reject a `model` that `_looks_like_path`, call `simulate_ensemble(..., out_uri=body["out_uri"])`, return `JSONResponse(result.as_dict())`; map `ValueError`→422, `RuntimeError`→422, else 500. Register the route in `runtime_app()`.
- [ ] **Step 4: Run tests** — `uv run pytest tests/test_runtime_service.py -q -k ensemble`. Expected: PASS.
- [ ] **Step 5: Commit** — `feat(runtime): POST /simulate_ensemble over the ensemble contract`

---

## Task E1 (viva-emitters): fix the XArray async-buffer truncation + release

**Repo:** `viva-emitters` (new worktree off `origin/main`, v0.4.8). Independent of Tasks 1–3.

**Files:**
- Modify: `viva_emitters/xarray_emitter/writer.py` and/or `_base.py` (root cause lives in the async buffer flush/close path: `AsyncBufferWriter`, `sync`/`_async`, `num_writes`, `mark_success`, and `BufferedEmitter.flush(final=...)`/`close`).
- Test: `tests/` (new regression test).
- Modify: `pyproject.toml` (version bump), changelog if present.

**Interfaces:**
- Produces: a released `viva-emitters` version whose XArray emitter records **every executed tick** for interval-chunked runs, deterministically.

- [ ] **Step 1: Write the failing regression test** — drive the XArray emitter (or a composite that uses it) through an interval-chunked run of a known tick count `N`, flush/close, reopen the zarr, and assert the recorded history length `== N`. **Repeat the run many times (e.g. 50×) in the test** to catch the non-deterministic under-fill; assert every repetition records exactly `N`.
- [ ] **Step 2: Run to verify it fails** — `uv run pytest tests/<new> -q`. Expected: FLAKY/FAIL (some repetitions short). Use superpowers:systematic-debugging to find the root cause (final partial buffer not awaited/flushed on close, or a race in the async write queue) before changing code — do not patch the symptom.
- [ ] **Step 3: Implement the fix** at the root cause: ensure the trailing (sub-`buffer_size`) buffer is flushed and **all enqueued async writes are awaited** before the store is marked complete / closed.
- [ ] **Step 4: Run tests** — the new test (all repetitions pass) + the existing suite green. Expected: PASS.
- [ ] **Step 5: Commit + release** — `fix(xarray): record every tick — await the trailing async buffer on close`; bump the version per the repo's release convention (a `chore/release-*` PR). **Publishing to PyPI may be a maintainer step — flag to the user if the release/publish isn't automated.**

---

## Task 4 (inflect-sim-core): adopt the fixed emitter + default to XArray

**Depends on:** Task E1 released (new `viva-emitters` version resolvable from PyPI, or a temporary git pin via `override-dependencies` if the PyPI publish lags — flag to the user).

**Files:**
- Modify: `pyproject.toml`/`uv.lock` (viva-emitters version), `workspace.yaml` (`default_emitter`), `CLAUDE.md` (update the "forces sqlite" note).
- Test: `tests/test_default_emitter.py` (new).

**Interfaces:**
- Consumes: the fixed `viva-emitters`.
- Produces: `workspace.yaml` `runtime.default_emitter: xarray`; a single interval-chunked run recorded through the default emitter keeps all its ticks.

- [ ] **Step 1: Write the failing test** — assert `workspace.yaml` `runtime.default_emitter == "xarray"`, and (an engine-gated / `slow` case) that a short interval-chunked single run recorded through the default emitter returns the full tick count (not truncated).
- [ ] **Step 2: Run to verify it fails** — `uv run pytest tests/test_default_emitter.py -q`. Expected: FAIL (still sqlite).
- [ ] **Step 3: Implement** — bump `viva-emitters` to the fixed release (`uv lock`; `uv lock --check` clean); set `workspace.yaml runtime.default_emitter: xarray`; update the CLAUDE.md note (the truncation that forced sqlite is fixed in viva-emitters `>=<new>`).
- [ ] **Step 4: Run tests** — the new test + `tests/test_pins.py` + a smoke that an interval-chunked run records fully (`-m slow` locally with tellurium). Expected: PASS.
- [ ] **Step 5: Commit** — `feat(runtime): default to the XArray emitter now that it records every tick`

---

## Notes on ordering & PRs

- Tasks 1→2→3 are one inflect-sim-core PR (branch `feat/simulate-ensemble-zarr-uq`); Task E1 is a separate viva-emitters PR; Task 4 is a follow-up inflect-sim-core change gated on E1's release (can be the same PR if the release lands in time, else a second PR).
- Rebase the inflect-sim-core branch onto `main` after `#57` (drop-amici) merges — it touches `contract.py`/`engines.py`; this plan mostly adds a new module, so conflicts should be minimal.
