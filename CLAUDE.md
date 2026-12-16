# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`simulation-core` (package `viva_simulation_core`) is a viva-superpowers / process-bigraph workspace built for
the ARPA-H INFLECT program: any simulator behind one typed contract, with engines swappable behind it. PR
conventions are in `AGENTS.md`: feature PRs target `main` and open ready-for-review; investigation branches
are drafts titled `investigation: …` and never merge.

## Commands

```bash
uv sync --inexact --extra dev --extra serve --extra all   # --inexact: plain sync UNINSTALLS the native pybiogears
uv run pytest                                   # fast suite (pyproject addopts = -m 'not slow')
uv run pytest -m slow                           # real-engine / roadrunner-heavy tests; CI never runs these
uv run pytest tests/test_contract.py::test_contract_sbml_model_in_results_and_verification_out
uv run python scripts/lint-workspace.py         # workspace lint: schema, cross-refs, build_core() introspection
uv lock --check                                 # CI fails on a stale uv.lock
bash scripts/serve.sh                           # vivarium-workbench dashboard
```

CLI (`viva_simulation_core/cli/__main__.py`), each a separate subcommand of `uv run viva-sim`: `simulate`
(the contract), `list`, `call`, `workflow`, `serve`, `runtime` (the module runtime service, below), `run`.

**Triage a red fast run before calling it a regression.** Several fast tests fail rather than skip when an
engine is missing, and they also fail when the venv has drifted from `uv.lock` (a stale `viva-tellurium`
without `TelluriumFullReportUTCStep` breaks `tests/test_run_engines.py`). Re-sync first (with `--inexact`: `pybiogears` and editable sibling checkouts aren't in the lock, and an exact
sync removes them). Then check what
`simulate()` can actually run with `engines.applicable_engines("sbml")`; `engines.available_engines()` only
probes the wrapper packages. `tests/api/test_workflow_registry.py::test_viva_torch_is_importable_as_base_dep`
is stale: viva-torch is the `surrogate` extra, not a base dependency. README's "fast tests need no engine /
engine tests skip cleanly" is not true today.

CI (`.github/workflows/workspace-ci.yml`, Python 3.12), in order: local-path check, `uv pip install -e
".[dev,serve,all]"` (resolved from pyproject, not the lock), `uv lock --check`, lint, README-table freshness
(non-blocking), workflow freshness against viva-template, `pytest tests/`, and a publish render check
(`vivarium-workbench-publish`, after reinstalling `vivarium-workbench@main`). Workflow files and the README tables between `<!-- BEGIN:… -->`
markers are generated: never hand-edit them (`vivarium-workbench gen-readme --workspace .` refreshes the
tables). `julia` and `impulse` are not in the `all` extra, so CI never exercises them (`test_sepsis_hybrid.py`
skips without `viva_impulse`).

## Architecture

**The front door is `simulate()`** (`contract.py`, re-exported from `__init__`): model in, `SimulationResult`
out, carrying results plus a `VerificationReport` (ran / finite / admissible / optional cross-engine agreement /
optional curated-card reproduction). How `model` is read:
- A **curated `inflect-models-db` slug** is resolved in `simulate()` itself, and only when no `request=` is
  passed (the card supplies model, observables, time window; `scenario=` picks initial conditions, and is a `ValueError` for anything but a slug). With an
  explicit `SimulationRequest` a slug raises a `ValueError` saying so, so `viva-sim simulate <slug>`
  (which always builds a request) does not work for slugs.
- `_resolve_model` then treats any dotted id as a **registered composite** (built against `build_core()` and
  stepped) and everything else as **SBML/Antimony** text or a file. Antimony is converted with tellurium even
  when another engine is chosen.

Engine dispatch (`_run`) — **every run is a process-bigraph Composite run**, returning `(results, wall, profile)`
where `profile` is process-bigraph's `timing_summary()` as a JSON-safe dict (`SimulationResult.profile`).
`simulate(..., core=<prebuilt>)` reuses a caller-built core instead of calling `build_core()` (~40% of an SBML
run) per call; `simulate_ensemble`'s serial path builds it once and threads it to every member (the parallel
path can't cross the process boundary, so each worker builds its own). Reuse is safe — a run reads the core's
registries and only re-registers its step link (idempotent), so one core serves many models:
- Composites run through `_run_composite` before any engine gate, so `engine=` is ignored for them (provenance
  still records it); it sets `_profile_per_process` and captures the run's `timing_summary()`.
- SBML: `_run_sbml_via_composite` runs a trajectory **Step** inside a `Composite`, so an SBML run is a composite
  run carrying a timing profile. `tellurium` / `copasi` import their reusable step from the engine wrapper
  (`viva_tellurium.TelluriumTrajectoryStep`, `viva_copasi.CopasiTrajectoryStep` — the runners that used to live
  here moved upstream, `_IMPORTED_TRAJECTORY_STEPS`); `pysces` uses the engine-core FullReportUTCStep
  (`run_engines.run_fullreport`) wrapped in a local `_EngineTrajectoryStep` (`_run_sbml_via_fullreport`). All
  produce the same `{"results", "wall"}` result. `_gate_engine` raises `EngineNotApplicable` /
  `EngineNotInstalled` (naming the extra).
- `cross_engine=` runs the second engine in a subprocess (`_engine_subproc.py`) because tellurium and COPASI
  each statically link libSBML and can segfault in one process. Keep that isolation. The child's stdout
  carries only its one JSON reply (`{results, wall}` or `{error}`): fd 1 points at stderr from the start of
  `main()`, so only output written while the package itself is being imported could reach the reply.
- A requested cross-engine check either runs and compares at least one observable, or fails `passed` with a
  one-line reason in `verification.notes`; it never crashes and never reports agreement it didn't measure (a
  NaN/inf difference counts as unbounded disagreement, `max_rel_diff = inf`).
  It fails that way when the second engine can't run, when no observable can be compared, when
  `cross_engine == engine`, and on a composite (`cross_engine=` doesn't run: cross-engine checks apply to SBML
  models only). When it does run, `cross_engine["compared"]` lists the observables compared, and each one not
  compared (or compared only on a truncated overlap) gets its own note without changing `passed`.

**Engines are optional and lazily imported.** Engine imports sit inside function bodies (`contract.py`,
`analysis/run_engines.py`, `composites/sepsis_engine.py`, `surrogate/backends/neural.py`); `engines.require()`
is the guarded loader. The invariant: nothing reached by `import viva_simulation_core` or `build_core()`
imports an engine at module load. Exception: with the `models-db` extra installed (it is in `all`),
`models_db.register_all()` imports `inflect_models_db`, whose `run.py` imports the `viva_tellurium` wrapper at
top level (not roadrunner itself). (`analysis/vc_adapter.py` imports viva_tellurium at top level but is only
reached by dotted address.) Engine tables live in `engines.py`: `_ENGINES` (wrapper packages) and
`_SBML_TRAJECTORY` (what `simulate()` can run on SBML); delegated engines also need
`contract._DELEGATED_TRAJECTORY_ENGINES` and `run_engines._FULLREPORT_STEPS`.

**`core.build_core()` is the core every composite and test must use**, not a bare `allocate_core()`.
process-bigraph auto-discovery cannot see an editable install, so `build_core()` registers this package's
Process/Step classes explicitly. It walks only top-level modules and subpackage `__init__`s (no recursion): a
class in a subpackage registers only if that package's `__init__` re-exports it (see `steps/__init__.py`).
Report-card Tests in `capability_cards.py` register this way. `build_core()` also chains in `workspace.yaml`
imports, skipping `mode: reference` ones (the engine wrappers) so engines stay lazy.
`tests/test_core_registration.py` checks only that `build_core()` succeeds and the package's classes are
registered; the reference-mode skip in `core.py` is untested.

**Composites register on import.** `composites/__init__.py` imports each `@composite_generator` module
(`sepsis_sbml`, `sepsis_sbml_eventfree_valve`, `sepsis_cosim`, `sepsis_hybrid`, `lotka_volterra`) and calls
`models_db.register_all()`, which registers each curated model as `modelsdb_<slug>` (hyphens to underscores;
naming is done in `inflect_models_db.bigraph`), or does nothing without the database. The sepsis composites
read their SBML from `workspace/investigations/biogears-sbml-sepsis/sources/` in a checkout; a wheel has no
`workspace/`, so `pyproject.toml`'s `[tool.hatch.build.targets.wheel.force-include]` copies those files into the package
and `composites/_sepsis_sources.py` resolves which copy to read. A new file a composite loads must be added to that
table (`tests/test_wheel_model_sources.py` builds a real wheel and runs the composites from it).

**Orchestration is not the simulator.** `orchestration.py` (`catalog`/`call`/`connect`/`run`/`serve`, over
`api/workflow.py` + `serving.py`) is re-exported for backward compatibility only; new run paths go through
`simulate()`.

**The module runtime service** (`runtime_service.runtime_app()`, launched by `viva-sim runtime`; needs the
`serve` extra) is `simulate()` over HTTP for a host runtime such as Praenora: `GET /health` (available engines
and those applicable to SBML), `GET /catalog`, `POST /simulate` (body: `model`, `scenario`, and
`SimulationRequest` fields passed as keyword arguments, so curated slugs resolve; unknown keys are dropped). An
engine the model can't use, a model it can't read (not SBML, invalid Antimony, or SBML that tellurium or COPASI
can't load), a missing composite id or a scenario on anything but a curated slug is a 422 carrying `simulate()`'s
`ValueError`; an engine failing mid-run is a 422 too (`simulate()` raises `SimulationFailed`, a
`RuntimeError`; its message is the engine's own). A bad time window (`duration`/`interval` not a positive number) is
a `ValueError` from `SimulationRequest`. Any other error is a JSON 500 that names only the exception type and logs the
traceback. SBML that pysces can't load is not normalised: pysces answers 422 with its internal message.
Non-finite results go out as `null` (`verification.finite` says so). The service refuses a `model` that is a path on the server (422), so it never reads files. The
primary engine runs inside the server process (only `cross_engine` gets a subprocess), so one server that serves
tellurium and then COPASI holds both libSBML copies, the case the isolation above exists for. `/simulate` runs
synchronously, so a run blocks every other request. A proposal-stage scaffold with no auth, worker pool or
persistence: `docs/design/module-runtime-service.md`. Tests: `tests/test_runtime_service.py` (a successful
`/simulate` is `slow`, so CI never runs one).

**Research content** lives under `workspace/`. Studies are nested inside investigations:
`workspace/investigations/<slug>/investigation.yaml` and `studies/<NN-slug>/study.yaml` (with `charts/`,
`runs.db`, run scripts); many shared run/figure scripts sit at the investigation level (e.g.
`biogears-sbml-sepsis/run_arms.py`, `make_*.py`). `workspace.yaml` `layout.studies` and `layout.composites`
point at directories that do not exist. `tests/investigation/` (no orphans, every declared primary viz on disk)
is hardcoded to `biogears-sbml-sepsis`; `simulation-core-contract` is not covered. `workspace.yaml` sets
`runtime.default_emitter: xarray` (the zarr-via-xarray emitter); the earlier size-3 async-buffer truncation
that forced sqlite was fixed upstream and no longer reproduces at `viva-emitters >= 0.4.8` (base dep now pins
`viva-emitters[xarray]>=0.4.8`; `tests/test_default_emitter.py` drives short runs through the real
`composite.run` path and asserts every tick is kept). The framework still falls back to sqlite if a store ever
lands data-less. Edit studies through the `/viva-*` skills (`/viva-study`, `/viva-investigation`, `/viva-run`,
`/viva-report`), not by hand.

## Invariants

- **Pin by sha.** Ecosystem git deps are `@<sha>`, never a branch: inline in `pyproject.toml` (base deps +
  engine extras), forced graph-wide by `[tool.uv] override-dependencies`, and mirrored as `ref:` in
  `workspace.yaml` `imports:` (keep those refs equal to pyproject's). Check `uv.lock` itself after relocking:
  a `branch=`/`rev=main` source there means a pin did not take effect. A branch pin crashes the publish runner
  (AmbiguousAuthority). Upgrade: bump the rev, `uv lock`, check the lock (viva-biogears: see the next item).
- **BioGears pairing** (`[tool.simulation-core.biogears]` in `pyproject.toml`): the record of the engine's two
  halves that downstream builders (praenora-runtime-pyenv, the planned compose-api image) are meant to read;
  neither reads it yet. `viva_biogears_commit` must equal the `biogears` extra's sha; `pybiogears_commit` (a full
  sha) is the natively built `pybiogears` that viva-biogears pairs with, which is not in `uv.lock`. A mismatched
  pair returns silent all-NaN physiology, no exception. `scripts/check-biogears-pairing.py` (run in CI by
  `tests/test_biogears_pairing.py`) checks only the equality and the full-sha form, not that the pair is right.
  To move viva-biogears: change the extra's sha, `viva_biogears_commit` and the `workspace.yaml` ref together
  (`tests/test_pins.py` fails if the ref differs); set `pybiogears_commit` to the pybiogears commit the new
  viva-biogears pins in its `engine` extra (viva-biogears 0.1.1 and later have one; 0.1.0, `8d02019`, has none,
  so today's pair is recorded rather than derivable); keep the extra plain `viva-biogears`, never
  `viva-biogears[engine]` (that adds a second pybiogears source); `uv lock`; rebuild pybiogears at that commit
  and run the BioGears smoke test (both in `README.md`). A move also stops praenora-runtime-pyenv's build until
  it re-locks, and 0.1.2 and later cap `bigraph-schema` below 1.8.4: see `docs/design/prebuilt-image.md`.
- **Engine extras ↔ `workspace.yaml` imports** (`tests/test_engine_imports_declared.py`): every `viva-*` extra
  must be declared in `imports:` with `mode: reference`. The test ignores non-`viva-*` packages
  (inflect-models-db) and does not compare refs; `tests/test_pins.py` does.
- **`tests/test_docs_no_dead_refs.py`** fails if `README.md` or top-level `docs/*.md` mention the deleted
  digital-twin service or old surrogate modules, if `docs/api.md` / `docs/workflow-api.md` reappear, or if
  README stops naming `viva-sim`, `serve`, `sweep`, `Nextflow`, `connect`, `catalog`. `docs/superpowers/` specs for that service are historical.
- **No local paths** in dependency/build files (`scripts/check-no-local-paths.sh` scans pyproject, uv.lock,
  requirements, setup); use editable installs of sibling checkouts (`uv pip install -e ../inflect-models-db`).

Past feature specs and plans:
`docs/superpowers/`. Workflow API reference: `docs/simulation-core.md`.
