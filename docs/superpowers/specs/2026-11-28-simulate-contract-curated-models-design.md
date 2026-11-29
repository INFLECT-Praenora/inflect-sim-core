# Design: complete the `simulate()` contract for curated models

**Date:** 2026-11-28
**Status:** proposed (awaiting approval)
**Branch:** `feat/contract-curated-models`

## Intent / why

The simulation core's headline is "model in, results + verification out — one
interface, any engine." Two things fall short of that promise today:

1. **The contract front door under-delivers on engines.** `simulate()`'s SBML
   path dispatches only `tellurium`/`copasi` (`contract.py:174` `_RUNNERS`) and
   raises a bare `ValueError("unknown SBML engine …")` for anything else — even
   though, as of #33, `viva_simulation_core/analysis/run_engines.py` already runs
   one SBML spec under **tellurium, copasi, pysces, amici** (+ viva-core/rust)
   through the engine-core `UniformTimeCourseStep` / `<Engine>FullReportUTCStep`
   contract. That generalizable multi-engine machinery exists, but the contract
   doesn't use it.

2. **The breadth claim rests on one model.** The whole demonstration is the
   BioGears sepsis model. The `inflect-models-db` slug path (`simulate("<slug>")`)
   is wired (`models_db.py`) but **not installed, not tested, and used by zero
   studies**, and the database holds exactly one curated model today
   (`reynolds-2006-acute-inflammation`).

The goal: make `simulate("<curated-slug>")` a first-class, tested, full-contract
path — model-in → results → **full verification** (ran / finite / admissible /
cross-engine / *reproduces the paper*) → evidence — across every engine that can
run that model, and demonstrate it end-to-end. This is the **contract-first**
phase; growing models-db to several models is the sequenced follow-on that this
foundation makes trivial.

## Goals

- **G1 — `simulate()` reaches every applicable *trajectory* engine**, by
  delegating its SBML run to the existing generalizable runner
  (`run_engines.run_fullreport` on the `FullReportUTCStep` contract) for the
  exact-ODE engines beyond tellurium/copasi — **pysces, amici** — instead of the
  hardcoded 2-entry `_RUNNERS`. Tellurium/copasi keep their direct, fast path.
  **rust (viva-core) and julia return final-state only** (`run_viva_core`/
  `run_julia` yield `time=None, values=None`), so they cannot satisfy the
  contract's `{time, series}` shape or the per-step finite/admissible checks;
  they stay **out of the `simulate()` trajectory path this phase** (rust remains
  the composite-layer execution backend). Delegated trajectory set: `{pysces,
  amici}` on top of the direct `{tellurium, copasi}`. *(Builder-check #3: the
  contract shape requires a trajectory; final-state-only engines are excluded
  rather than given a degenerate single-point path.)*
- **G2 — capability-gated dispatch.** `simulate(model, engine=…)` reports cleanly
  *why* an engine can't run a given model, with typed errors:
  - `EngineNotInstalled` (already exists) — the wrapper isn't installed.
  - **new** `EngineNotApplicable` — the engine is model-bound and this isn't its
    model: `biogears` (the fixed C++ whole-body model the sepsis SBML was
    extracted from) and `surrogate` (learned per-model). `julia` is "not landed"
    (no package yet). *(Builder-check #5: no per-slug surrogate checkpoint
    registry exists, so `surrogate` is statically `not_applicable` for curated
    models this phase; the gate signature still takes `model` so a checkpoint
    lookup can be added later without an API change.)*
  - A `simulate(...).engines_for(model)` / `engine_capability(model)` helper lists
    which engines can run a given model and why not, reusing the in-scope /
    out-of-scope split `run_engines` already encodes.
- **G3 — card-derived admissibility.** `_admissible` bounds come from the model's
  card, not the sepsis hardcode (`_DEFAULT_BOUNDS`). The models-db card gains an
  optional `bounds:` block; absent it, the fallback is **non-negativity for every
  declared species** (all db species are physical concentrations). The sepsis
  defaults stay for the composite path. `models_db.apply_to_request_kwargs` passes
  the card's bounds into the request.
- **G4 — card-validation = "reproduces the paper".** The verification gains an
  optional `reproduces_card` check for curated-model runs that grades **the
  contract's own run under the requested engine** by comparing the final-step
  values against the card scenario's `expect` `{target, tol}` targets — so "did
  *amici* reproduce the paper?" is a real, per-engine question. *(Builder-check
  #1 + #4, load-bearing corrections to the original draft:)*
  - **Do NOT delegate to `inflect_models_db.validate`.** `validate_scenario`/
    `validate_model` **re-run the model through models-db's own tellurium path**
    and would grade *that* run, not the contract's — which guts the per-engine
    and cross-engine meaning. `grade.py` grades *extraction fidelity*, not
    reproduction. Reuse **only** the `Check` primitive (`observed` vs
    `target ± tol`), fed our own final values.
  - **Absolute tolerance.** The card's `expect.tol` is **absolute** (e.g.
    `D: {target: 17.40, tol: 0.6}`), distinct from the contract's *relative*
    cross-engine `tolerance`. `reproduces_card` uses the card's absolute per-
    observable `tol`.
  - **Steady-state / convergence guard.** `expect` is read at the card's
    steady-state end time (Reynolds: t=500 h) under a convergence guard
    (`steady_state.rel_change_below`, ported from `validate.check_convergence`).
    The check only *passes* when the run reached that steady state; if a caller
    overrode `duration` short of it, `reproduces_card` is flagged/skipped rather
    than grading a mid-transient final step.
  - **Plumbing (currently missing).** The `expect` targets + steady-state guard
    are **dropped before `verify()`**: `scenario_request()` returns no
    `expect`/`tol`, and `apply_to_request_kwargs()` discards the slug/card. This
    phase adds that path: `scenario_request` surfaces `expect` + the guard;
    `apply_to_request_kwargs` carries them onto the request (a new
    `card_validation` field on `SimulationRequest`, `None` for non-slug runs);
    `simulate()` passes it through to `verify()`, which grades it when present.
- **G5 — live + tested slug path.** Add `inflect-models-db` as an **optional
  extra** (`models-db`), like the engines, so the slug path is exercised in CI
  with the extra and skips cleanly without it. Package still imports with it
  absent (unchanged).
- **G6 — a study** in the `simulation-core-contract` investigation that runs the
  curated model(s) end-to-end through `simulate()` with the full verification
  (across the applicable engines), one block per model, showing results + a
  per-model verification report. Works for N≥1 and grows as models-db grows.

## Non-goals (this phase)

- **Extracting new models into models-db.** Sequenced follow-on. The study/
  contract are built to accept N models; which papers to extract is a later,
  deliberate pick. (Reynolds + the Lotka-Volterra composite from #33 are what
  exist now.)
- **Landing the `julia` engine** (viva-julia-diffeqs doesn't exist yet). It stays
  a declared-but-unavailable capability; the gate reports it as not-installed.
- **BioGears ground-truth cross-engine agreement** (the "depth on sepsis"
  alternative we did not pick). BioGears stays model-bound.
- **Changing the composite-layer dispatch** beyond what G1 needs.

## Constraints

- `inflect-models-db` is **optional and lazy** — not in the lockfile; `import
  viva_simulation_core` and every non-slug feature must work with it absent
  (`models_db.available()` already guards this).
- **tellurium + copasi cannot share a process** (each static-links libSBML), so
  the cross-engine second run stays isolated in a subprocess (`_engine_subproc`).
  *(Builder-check #2:)* curated cards are **Antimony**, and `_resolve_model`
  converts Antimony→SBML via `te.antimonyToSBML`, which **loads tellurium in the
  primary process** — so a primary `simulate(slug, engine="copasi"|"pysces"|…)`
  co-loads a second libSBML-linked engine in that same process. `run_engines`
  already iterates tellurium + copasi FullReportUTCSteps in one process, so
  either the co-load is safe in practice or latently unsafe. **The build must
  first verify `run_engines`' actual co-load behavior** (a quick tellurium-then-
  copasi-then-pysces smoke run); the decided dispatch then *matches* it — reuse
  `run_engines`' single-process path if safe, else route each delegated engine
  through the existing `_engine_subproc` isolation (extending it to call
  `run_fullreport`, which it currently cannot). This verification gates the
  dispatch architecture and is the first implementation step.
- Only **one** curated model exists today; everything must be correct and
  demonstrated with N=1 and ready for N>1.
- Keep the fast tellurium/copasi direct path — don't regress the common case onto
  the heavier composite/Step machinery.

## Approaches considered

- **A (chosen) — contract-first, then grow the library.** Harden `simulate()` for
  curated models now (G1–G6), demonstrate on Reynolds, let breadth follow as
  models-db grows. Durable foundation, unblocked by the one-model and no-julia
  realities.
- **B — models-first.** Extract several models up front, then wire the contract.
  Front-loads open-ended scientific extraction before the plumbing is proven.
- **C — both at once** via parallel agents. Fastest wall-clock, most tokens,
  hardest to keep coherent.

Chosen **A** because the contract completion is the durable deliverable and
depends on nothing external, whereas "several models" needs new extractions that
deserve a deliberate, separate pick.

**Sub-decision — how admissibility bounds come from a card (G3):** (my call)
universal non-negativity for declared species as the floor, plus an *optional*
explicit `bounds:` block in the card for tighter per-observable checks. Keeps the
one existing card working unchanged and lets cards opt into stricter bounds. (The
alternative — deriving bounds from `expect` targets ± margin — conflates a
steady-state validation target with a physical bound and would reject legitimate
transients.)

## The how (decided)

- **Engine dispatch (`contract._run` / `_RUNNERS`):** keep the direct tellurium
  and copasi runners as the fast path; for any other requested engine, route the
  SBML through the engine-core `UniformTimeCourseStep` path `run_engines` already
  uses (`run_fullreport(engine, sbml, time, n_points)` → `{time, series…}`),
  normalized back into the contract's `{"time": [...], obs: [...]}` result shape.
  `_run` first consults the capability gate (G2).
- **Capability gate (`engines.py` + a small `capability.py` or additions):** a
  pure function `engine_capability(model_kind, engine, model=None)` →
  `available | not_installed | not_applicable(reason)`, reusing `run_engines`'
  in-scope exact-ODE set and the model-bound set `{biogears, surrogate}`.
  `simulate()` raises `EngineNotApplicable` (new, subclass of a shared
  `EngineUnavailable`) for model-bound mismatches; existing `EngineNotInstalled`
  for missing wrappers.
- **Card bounds (`models_db.py`, `contract.py`):** `resolve()`/`scenario_request`
  surface an optional `bounds` from the card; `apply_to_request_kwargs` sets
  `req.bounds`; absent an explicit block, synthesize `{species: (0.0, None)}`
  from `model.species`. `_admissible` already merges `req.bounds` over
  `_DEFAULT_BOUNDS`, so no change there.
- **Card-validation (`contract.verify` + `models_db`):** add `reproduces_card` to
  the `VerificationReport`, graded from the run's own final values against the
  card scenario's `expect` targets using the absolute-tol + convergence-guard
  rules in G4. The `expect` + guard ride on the new `SimulationRequest`
  `card_validation` field (set by `apply_to_request_kwargs`); reuse models-db's
  `Check` primitive only (never its re-running `validate_*`). Gated off for
  non-slug runs (`card_validation is None`).
- **Dependency (`pyproject.toml`):** `models-db = ["inflect-models-db @
  git+…@<sha>"]` optional extra; add to the `all` bundle; a sibling editable
  checkout for dev. CI job runs the slug tests with the extra.
- **Study (`workspace/investigations/simulation-core-contract/studies/…`):** a new
  study (e.g. `01-curated-models`) whose runner loops the available curated slugs
  (`models_db.list_models()`), runs each through `simulate(slug,
  cross_engine=…)`, and records per-model results + the full `VerificationReport`
  (ran/finite/admissible/cross-engine/reproduces-card) + which engines were
  applicable. One figure/table per model; a report-card Test gates
  reproduces-card + cross-engine agreement.

## What's left to the builder

- Exact module boundary for the capability gate (extend `engines.py` vs a new
  `capability.py`) — builder's call, keep it small and pure.
- Whether `reproduces_card` reuses `inflect_models_db.grade` directly or
  reimplements the steady-state compare — prefer reuse; reimplement only if the
  grade API doesn't expose a per-observable pass/margin.
- The study's exact visualization set (trajectory + verification table per model),
  following the existing contract study's conventions.
- Confirm the `pysces`/`amici` FullReportUTCStep wrappers are installed in CI (the
  extras exist per #33); if an engine's wrapper is absent, the gate reports
  not-installed and the study skips it cleanly.
