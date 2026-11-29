# Complete the `simulate()` contract for curated models — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `simulate("<curated-slug>")` a first-class, tested, full-contract path — model-in → results → *ran/finite/admissible/cross-engine/reproduces-the-paper* → evidence — reaching every engine that can run the model, demonstrated end-to-end.

**Architecture:** Delegate `simulate()`'s SBML engine dispatch to the existing generalizable exact-ODE runner (`run_engines.run_fullreport`) for pysces/amici; add a capability gate that cleanly reports model-bound engines; derive admissibility bounds and a "reproduces the paper" check from each model's models-db card; add a study that loops the curated models through the full contract.

**Tech Stack:** Python, process-bigraph, tellurium/copasi/pysces/amici engine wrappers, inflect-models-db (optional extra), pytest.

**Spec:** `docs/superpowers/specs/2026-11-28-simulate-contract-curated-models-design.md`

## Global Constraints

- `inflect-models-db` is **optional/lazy**, not in the lockfile: `import viva_simulation_core` and every non-slug feature MUST work with it absent (`models_db.available()` guards it).
- Keep the **direct tellurium/copasi** runners as the fast path; delegate only other engines.
- **rust and julia are excluded** from the `simulate()` trajectory path (final-state-only).
- Delegated trajectory engines this phase: **`{pysces, amici}`**. Model-bound (not applicable to arbitrary SBML): **`{biogears, surrogate}`**.
- `reproduces_card` grades **the contract's own run**, reusing only models-db's `Check` dataclass — never `validate_scenario`/`validate_model` (they re-run the model). Uses the card's **absolute** `tol` and the **convergence guard** (`steady_state.rel_change_below`).
- No AI-attribution in commits/PRs.

## Review Focus

- **models-db absent** → `import viva_simulation_core` + non-slug `simulate()` still work; `simulate("<slug>")` reports model-not-found, no crash. *(test in Task 3)*
- **caller overrides `duration` short of steady state** → `reproduces_card` is flagged not-converged (not a false pass). *(test in Task 5)*
- **engine wrapper not installed** (e.g. pysces absent) → `simulate(sbml, engine="pysces")` raises `EngineNotInstalled` with the `pip install` hint; study skips it. *(test in Task 2)*
- **model-bound engine on arbitrary SBML** (`engine="biogears"`/`"surrogate"`) → `EngineNotApplicable`, not `unknown SBML engine`. *(test in Task 2)*
- **curated model with no `bounds:` block** → admissibility falls back to species non-negativity, no `KeyError`. *(test in Task 4)*

---

### Task 1: Delegate SBML dispatch to the exact-ODE trajectory engines (pysces, amici)

**Files:**
- Modify: `viva_simulation_core/contract.py` (`_run`, add `_run_sbml_via_fullreport`, `_DELEGATED_TRAJECTORY_ENGINES`)
- Test: `tests/test_contract_multi_engine.py`

**Interfaces:**
- Consumes: `viva_simulation_core.analysis.run_engines.run_fullreport(engine, sbml, time, n_points) -> {"columns":[str], "time":[float], "values":[[float]], "final_all":{str:float}, "wall_ms":float}`.
- Produces: `_run_sbml_via_fullreport(sbml: str, engine: str, req: SimulationRequest) -> tuple[dict, float]` returning `({"time":[...], obs:[...]}, wall_s)`; `_DELEGATED_TRAJECTORY_ENGINES = frozenset({"pysces","amici"})`.

- [ ] **Step 0: Verify co-load safety** — Run a one-off: convert the Reynolds Antimony to SBML (`te.antimonyToSBML`, loads tellurium), then `run_fullreport("copasi", …)` then `run_fullreport("pysces", …)` in the same process. Record in the task commit message whether it runs clean. If it segfaults, this task instead routes delegated engines through `_run_isolated` (extend `_engine_subproc` to call `run_fullreport`); if clean, in-process delegation stands.

- [ ] **Step 1: Write the failing test**
```python
def test_simulate_sbml_under_pysces_matches_tellurium():
    ant = _reynolds_antimony()  # read from models-db checkout or a bundled fixture
    obs = ["P", "Nstar", "D", "C_A"]
    tel = simulate(ant, model_format="antimony", engine="tellurium", duration=500, interval=1.0, observables=obs)
    pys = simulate(ant, model_format="antimony", engine="pysces",    duration=500, interval=1.0, observables=obs)
    assert set(pys.results) >= set(obs) | {"time"}
    for k in obs:
        assert abs(pys.results[k][-1] - tel.results[k][-1]) <= 0.05 * (abs(tel.results[k][-1]) + 1e-9)
```
- [ ] **Step 2: Run test to verify it fails** — `pytest tests/test_contract_multi_engine.py::test_simulate_sbml_under_pysces_matches_tellurium -v` → FAIL (`unknown SBML engine 'pysces'`).
- [ ] **Step 3: Implement** `_run_sbml_via_fullreport` (normalize `run_fullreport` output: `n_points = max(2, round(duration/interval))`, map each observable to its `columns` index, slice `values`; `wall = wall_ms/1e3`) and extend `_run` so `kind=="sbml"` with `engine in _DELEGATED_TRAJECTORY_ENGINES` calls it; tellurium/copasi stay on `_RUNNERS`.
- [ ] **Step 4: Run test to verify it passes** — same command → PASS. (Skip with `pytest.importorskip("viva_pysces")` if the wrapper is absent.)
- [ ] **Step 5: Commit** — `fix(contract): simulate() delegates SBML to pysces/amici exact-ODE engines`

---

### Task 2: Capability-gated engine dispatch

**Files:**
- Modify: `viva_simulation_core/engines.py` (add `EngineNotApplicable`, `engine_capability`, `applicable_engines`)
- Modify: `viva_simulation_core/contract.py` (`_run` consults the gate)
- Test: `tests/test_engine_capability.py`

**Interfaces:**
- Produces: `EngineNotApplicable(EngineUnavailable)`; `engine_capability(model_kind: str, engine: str, model=None) -> str` ∈ `{"available","not_installed","not_applicable"}`; `applicable_engines(model_kind: str, model=None) -> list[str]`.
- Model-bound set `_MODEL_BOUND = {"biogears","surrogate"}`; SBML-trajectory set from Task 1 + `{tellurium,copasi}`.

- [ ] **Step 1: Write the failing tests**
```python
def test_biogears_sbml_is_not_applicable():
    assert engine_capability("sbml", "biogears") == "not_applicable"
    with pytest.raises(EngineNotApplicable):
        simulate(_reynolds_antimony(), model_format="antimony", engine="biogears", observables=["P"])

def test_unknown_engine_lists_known():
    with pytest.raises(ValueError) as e:
        simulate(_reynolds_antimony(), model_format="antimony", engine="nope", observables=["P"])
    assert "known engines" in str(e.value).lower()

def test_missing_wrapper_raises_not_installed(monkeypatch):
    # force amici to look absent -> EngineNotInstalled with pip hint
    ...
    assert engine_capability("sbml", "amici") in {"not_installed","available"}
```
- [ ] **Step 2: Run to verify they fail** — `pytest tests/test_engine_capability.py -v`.
- [ ] **Step 3: Implement** `engine_capability` (model-bound → `not_applicable`; else `find_spec` on the wrapper → `available`/`not_installed`) and `applicable_engines`; in `_run`, before dispatch: `not_applicable` → raise `EngineNotApplicable` (message naming the model-bound reason), `not_installed` → raise `EngineNotInstalled` (existing hint), unknown → `ValueError` listing `known_engines()`.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** — `feat(engines): capability-gated dispatch (EngineNotApplicable for model-bound engines)`

---

### Task 3: models-db optional extra + live slug path

**Files:**
- Modify: `pyproject.toml` (`[project.optional-dependencies]` add `models-db`, add to `all`; `[tool.uv.sources]` if needed)
- Test: `tests/test_contract_curated_slug.py`

**Interfaces:**
- Consumes: `models_db.available()`, `models_db.list_models()`, `simulate(slug, scenario=…)` (existing slug path).

- [ ] **Step 1: Write the failing/skipping test**
```python
@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_simulate_curated_slug_runs():
    slug = "reynolds-2006-acute-inflammation"
    out = simulate(slug, scenario="aseptic-death")
    assert out.results["D"][-1] > 10  # aseptic-death damaged steady state
    assert out.verification.ran and out.verification.finite

def test_import_without_models_db_ok():
    # non-slug simulate works regardless; a slug with db absent reports not-found
    assert "P" in simulate(_reynolds_antimony(), model_format="antimony", observables=["P"]).results
```
- [ ] **Step 2: Run** — `test_import_without_models_db_ok` passes already; the skipif test skips until the extra is installed.
- [ ] **Step 3: Implement** — add the `models-db = ["inflect-models-db @ git+https://github.com/INFLECT-Praenora/inflect-models-db@<current-main-sha>"]` extra; install it (`uv pip install -e ../inflect-models-db` for dev) so the skipif test now runs; confirm the existing slug path resolves end-to-end.
- [ ] **Step 4: Run** — with the extra installed, both tests pass.
- [ ] **Step 5: Commit** — `feat(deps): inflect-models-db optional extra; live simulate(slug) path`

---

### Task 4: Card-derived admissibility bounds

**Files:**
- Modify: `viva_simulation_core/models_db.py` (`resolve`/`scenario_request` surface `bounds`; `apply_to_request_kwargs` sets `req.bounds`)
- Test: `tests/test_contract_curated_slug.py` (extend)

**Interfaces:**
- Produces: `scenario_request(...)` dict gains `"bounds": {species:(lo,hi)}`; `apply_to_request_kwargs` sets `out["bounds"]`.
- `_admissible` (unchanged) already merges `req.bounds` over `_DEFAULT_BOUNDS`.

- [ ] **Step 1: Write the failing test**
```python
@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_curated_bounds_are_species_nonnegativity_by_default():
    out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death")
    adm = out.verification.admissible
    assert set(adm) >= {"P","Nstar","D","C_A"}      # card species got bounds
    assert all(adm.values())                         # the healthy run stays non-negative
```
- [ ] **Step 2: Run to verify it fails** — admissible is `None`/empty (no card bounds plumbed).
- [ ] **Step 3: Implement** — in `models_db`, read an optional `model.bounds` / `validation.bounds` block from the card; else synthesize `{sp:(0.0,None) for sp in card species}`; surface as `scenario_request()["bounds"]`; `apply_to_request_kwargs` → `out.setdefault("bounds", …)`. Ensure `"admissible" in req.verify` by default for slug runs.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** — `feat(models-db): card-derived admissibility bounds (species non-negativity fallback)`

---

### Task 5: `reproduces_card` verification (reproduces the paper)

**Files:**
- Modify: `viva_simulation_core/contract.py` (`SimulationRequest.card_validation`, `VerificationReport.reproduces_card`, `verify`, `simulate` passthrough)
- Modify: `viva_simulation_core/models_db.py` (`scenario_request`/`apply_to_request_kwargs` surface `expect` + `rel_change_below` into `card_validation`)
- Test: `tests/test_contract_reproduces_card.py`

**Interfaces:**
- Produces: `SimulationRequest.card_validation: dict | None` = `{"expect":{sp:{"target","tol"}}, "rel_change_below":float, "steady_state_time":float}`; `VerificationReport.reproduces_card: dict | None` = `{"passed":bool, "converged":bool, "checks":[{"species","observed","target","tol","passed"}]}`.
- Grading reuses models-db `Check` when importable (`from inflect_models_db.validate import Check`), else an inline equivalent.

- [ ] **Step 1: Write the failing tests**
```python
@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_reproduces_card_passes_for_aseptic_death():
    out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death")
    rc = out.verification.reproduces_card
    assert rc is not None and rc["converged"] and rc["passed"]
    d = next(c for c in rc["checks"] if c["species"] == "D")
    assert abs(d["observed"] - 17.40) <= 0.6           # card target±tol, absolute
    assert out.verification.passed

@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_reproduces_card_not_converged_when_duration_too_short():
    out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death", duration=5.0)
    assert out.verification.reproduces_card["converged"] is False
    assert out.verification.reproduces_card["passed"] is False
```
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** — add the two dataclass fields; `models_db` surfaces `expect`+`rel_change_below`+scenario end-time into `card_validation` (caller `duration` override preserved); in `verify`, when `req.card_validation` is set: compute convergence (max over species of relative change across the final 10% of the trajectory < `rel_change_below`), build a `Check` per `expect` species from the final value, set `reproduces_card = {passed: converged and all checks pass, converged, checks}`; fold into `passed`. `simulate` passes `req.card_validation` through (already on `req`).
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** — `feat(contract): reproduces_card verification graded from the contract's own run`

---

### Task 6: Curated-models study (end-to-end demonstration)

**Files:**
- Create: `workspace/investigations/simulation-core-contract/studies/01-curated-models/study.yaml`
- Create: `workspace/investigations/simulation-core-contract/studies/01-curated-models/<runner>.py` (loops curated slugs through `simulate()`)
- Test: `tests/test_curated_models_study.py`

**Interfaces:**
- Consumes: `models_db.list_models()`, `simulate(slug, cross_engine="copasi")`, `applicable_engines("sbml")`.

- [ ] **Step 1: Write the failing test**
```python
@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_study_runs_every_curated_model_through_full_contract():
    rows = run_curated_models()  # the study runner, importable
    assert rows and all(r["verification"]["ran"] for r in rows)
    assert all("reproduces_card" in r["verification"] for r in rows)
    assert all(r["engines_applicable"] for r in rows)
```
- [ ] **Step 2: Run to verify it fails** (runner not defined).
- [ ] **Step 3: Implement** the runner: for each `models_db.list_models()` slug, run `simulate(slug, cross_engine="copasi")`, collect `{slug, results-summary, verification (ran/finite/admissible/cross_engine/reproduces_card), engines_applicable}`; author `study.yaml` (schema v4 spine: question/claim, a per-model trajectory + verification table viz, a report-card Test gating reproduces_card + cross-engine agreement) following the sibling `00-contract` study's conventions.
- [ ] **Step 4: Run to verify pass**; render the study (`scripts/serve.sh` or the study's run) and confirm one block per curated model.
- [ ] **Step 5: Commit** — `feat(study): 01-curated-models — curated models through the full contract check`

---

## Notes for the executor

- Fixtures: `_reynolds_antimony()` should read the model from the installed `inflect-models-db` (`models_db.resolve(...)["antimony"]`) or a small committed `.ant` fixture so engine tests don't require the extra. Prefer the fixture for Task 1/2 (engine-only), the live db for Task 3–6.
- Run tests from the worktree with its `.venv`; install the `pysces`/`amici` wrappers (`uv sync --extra …`) for the real-engine tests — they skip cleanly when absent.
- This is a **feature PR** against `main` (ready-for-review, not draft), per the workspace's AGENTS.md.
