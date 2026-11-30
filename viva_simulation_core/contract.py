"""The simulation-core contract: one interface — model in, results + verification out.

This is the simulation core's front door. You hand it a model (an SBML/Antimony
string or file, or a registered composite), say what to run, and get back the
results AND a structured verification of whether the run can be trusted:

    from viva_simulation_core import simulate
    out = simulate(model, duration=7200, interval=60, observables=["MAP", "PB"])
    out.results        # {"time": [...], "MAP": [...], "PB": [...]}
    out.verification   # ran / finite / admissible / (optional) cross-engine agreement
    out.verification.passed

The engine is swappable behind the same interface (``engine="tellurium"`` is the
main exact-SBML engine; ``engine="copasi"`` is a second one), and the verification
layer reuses the core's own checks — finiteness, physical admissibility, and
cross-engine agreement — so every simulation carries its own evidence.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import numpy as np


# ---------------------------------------------------------------- request / result

@dataclass
class SimulationRequest:
    """What to run. ``observables`` are the model ids to return."""
    duration: float = 3600.0
    interval: float = 60.0
    observables: list[str] | None = None
    engine: str = "tellurium"
    model_format: str = "sbml"          # for a raw model string: 'sbml' | 'antimony'
    parameters: dict = field(default_factory=dict)   # {id: value} overrides applied before the run
    verify: tuple[str, ...] = ("ran", "finite", "admissible")
    bounds: dict | None = None          # {observable: [lo, hi]} for admissibility
    cross_engine: str | None = None     # e.g. "copasi" — re-run and check agreement
    tolerance: float = 1.0e-3           # max relative diff for cross-engine agreement
    # Curated-card grading: {"expect": {sp: {"target","tol"}}, "rel_change_below": float,
    # "watch": [species]}. When set, verify() grades THIS run against the card targets.
    card_validation: dict | None = None


@dataclass
class VerificationReport:
    passed: bool
    ran: bool
    finite: bool
    admissible: dict | None = None      # {observable: bool}
    cross_engine: dict | None = None     # {engine, max_rel_diff, within_tolerance, compared}
    reproduces_card: dict | None = None  # {passed, converged, max_rel_change, checks:[...]}
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SimulationResult:
    results: dict                       # {"time": [...], <observable>: [...]}
    engine: str
    wall_s: float
    verification: VerificationReport
    provenance: dict

    def as_dict(self) -> dict:
        d = {k: v for k, v in asdict(self).items()}
        return d


# -------------------------------------------------------------------- model intake

# Default physical bounds for the shared sepsis observables (admissibility checks).
_DEFAULT_BOUNDS = {
    "SBP": [0, 300], "DBP": [0, 300], "MAP": [0, 300], "HR": [0, 400], "CO": [0, 50],
    "COmeas": [0, 50], "SVR": [0, 50], "Vblood": [0, 1e5], "blood_volume": [0, 1e5],
    "TI": [0.0, 1.0], "tissue_integrity": [0.0, 1.0], "PB": [0, None], "blood_pathogen": [0, None],
}


def _looks_like_path(model: Any) -> bool:
    return isinstance(model, (str, Path)) and len(str(model)) < 400 and Path(str(model)).exists()


def _resolve_model(model: Any, req: SimulationRequest):
    """Return ('sbml', sbml_text) or ('composite', spec). Accepts an SBML/Antimony
    string or file, or a dotted registered-composite id."""
    # a registered composite id, e.g. "viva_simulation_core.composites.sepsis_sbml.sepsis_sbml"
    if isinstance(model, str) and "." in model and "\n" not in model and "<" not in model \
            and not _looks_like_path(model):
        return ("composite", model)
    text = Path(str(model)).read_text() if _looks_like_path(model) else str(model)
    if req.model_format == "antimony" and "<sbml" not in text:
        import tellurium as te
        text = te.antimonyToSBML(text)
    return ("sbml", text)


# ------------------------------------------------------------------- engine runners

def _run_sbml_tellurium(sbml: str, req: SimulationRequest):
    import roadrunner
    rr = roadrunner.RoadRunner(sbml)
    rr.getIntegrator().setValue("relative_tolerance", 1e-6)
    rr.getIntegrator().setValue("absolute_tolerance", 1e-10)
    rr.reset()
    for k, v in (req.parameters or {}).items():
        rr.setValue(k, float(v))
    obs = req.observables or []
    sel = ["time"] + list(obs)
    n = max(2, int(round(req.duration / req.interval)) + 1)
    t0 = time.perf_counter()
    arr = np.array(rr.simulate(0, req.duration, n, sel))
    wall = time.perf_counter() - t0
    results = {"time": arr[:, 0].tolist()}
    for i, k in enumerate(obs, start=1):
        results[k] = arr[:, i].tolist()
    return results, wall


def _run_sbml_copasi(sbml: str, req: SimulationRequest):
    import COPASI
    dm = COPASI.CRootContainer.addDatamodel()
    dm.importSBMLFromString(sbml)
    task = dm.getTask("Time-Course"); task.setMethodType(COPASI.CTaskEnum.Method_deterministic)
    prob = task.getProblem()
    n = max(2, int(round(req.duration / req.interval)) + 1)
    prob.setDuration(float(req.duration)); prob.setStepNumber(n - 1)
    prob.setTimeSeriesRequested(True); prob.setOutputStartTime(0.0); prob.setAutomaticStepSize(False)
    task.setScheduled(True); m = task.getMethod()
    for pn, v in (("Relative Tolerance", 1e-6), ("Absolute Tolerance", 1e-10), ("Max Internal Steps", 1000000)):
        p = m.getParameter(pn);  p.setValue(float(v)) if p else None
    task.initializeRaw(COPASI.CCopasiTask.OUTPUT_UI)
    t0 = time.perf_counter(); task.processRaw(True); wall = time.perf_counter() - t0
    ts = task.getTimeSeries(); col = {ts.getTitle(i): i for i in range(ts.getNumVariables())}
    steps = ts.getRecordedSteps()
    results = {"time": [ts.getData(s, col.get("Time", 0)) for s in range(steps)]}
    for k in (req.observables or []):
        c = col.get(k) or col.get("Values[%s]" % k)
        results[k] = [ts.getData(s, c) for s in range(steps)] if c is not None else None
    return results, wall


def _run_composite(cid: str, req: SimulationRequest):
    from process_bigraph import Composite, gather_emitter_results
    from process_bigraph.emitter import RAMEmitter
    from process_bigraph.composite_spec import discover_specs, get as get_spec
    import importlib
    from .core import build_core
    core = build_core(); core.register_link("ram-emitter", RAMEmitter)
    spec = get_spec(cid)
    if spec is None and "." in cid:
        importlib.import_module(cid.rsplit(".", 1)[0]); spec = get_spec(cid)
    if spec is None:
        raise ValueError(f"composite not found: {cid}")
    # to_document(emit=True) carries the generator's emitter; to_composite() drops it.
    doc = spec.to_document(req.parameters or {}, core=core)
    doc = doc.get("state", doc)
    comp = Composite({"state": doc}, core=core)
    n = max(1, int(round(req.duration / req.interval)))
    t0 = time.perf_counter()
    for _ in range(n):
        comp.run(req.interval)
    wall = time.perf_counter() - t0
    er = gather_emitter_results(comp)
    rows = er.get(("emitter",)) or (next(iter(er.values())) if er else [])
    params = next((r.get("parameters") for r in reversed(rows) if r.get("parameters")), {})
    results = {"time": [r.get("global_time", r.get("time", 0.0)) for r in rows if r.get("parameters")]}
    for k in (req.observables or list(params.keys())):
        results[k] = [r["parameters"][k] for r in rows if r.get("parameters") and k in r["parameters"]]
    return results, wall


_RUNNERS = {"tellurium": _run_sbml_tellurium, "copasi": _run_sbml_copasi}

# Exact-ODE engines reached through the engine-core FullReportUTCStep contract
# (viva_simulation_core.analysis.run_engines). tellurium/copasi keep their direct runners.
_DELEGATED_TRAJECTORY_ENGINES = frozenset({"pysces", "amici"})


def _run_sbml_via_fullreport(sbml: str, engine: str, req: SimulationRequest):
    """Run SBML under a delegated engine; normalize to the `_run_sbml_tellurium` shape
    (same time grid: n+1 points including t=0; req.parameters applied; unknown observable raises)."""
    import os
    import tempfile
    from .analysis.run_engines import run_fullreport
    if req.parameters:
        # bake overrides into the SBML initial values, as tellurium's rr.setValue does
        import roadrunner
        rr = roadrunner.RoadRunner(sbml)
        for k, v in req.parameters.items():
            rr.setValue(k, float(v))
        sbml = rr.getCurrentSBML()
    n = max(2, int(round(req.duration / req.interval)) + 1)   # includes t=0
    # The pysces/amici wrappers take a model *file path*, not SBML text.
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-8") as f:
        f.write(sbml)
        path = f.name
    try:
        rep = run_fullreport(engine, path, float(req.duration), n)
    finally:
        os.unlink(path)
    cols = list(rep["columns"])
    values = rep["values"]
    results = {"time": list(rep["time"])}
    for k in (req.observables or []):
        if k not in cols:
            raise ValueError(f"observable {k!r} not in {engine} output columns {cols}")
        i = cols.index(k)
        results[k] = [row[i] for row in values]
    return results, rep["wall_ms"] / 1e3


def _gate_engine(kind: str, engine: str) -> None:
    from . import engines
    cap = engines.engine_capability(kind, engine)   # ValueError (lists known) if unknown
    if cap == "not_applicable":
        why = ("it is bound to one specific model (biogears = the fixed C++ model; surrogate = "
               "learned per model, no checkpoint registry)"
               if engine in engines._MODEL_BOUND else
               "it is not an SBML trajectory engine")
        raise engines.EngineNotApplicable(
            f"engine {engine!r} cannot run this {kind} model: {why}. "
            f"Applicable engines: {engines.applicable_engines(kind) or sorted(engines._SBML_TRAJECTORY)}.")
    if cap == "not_installed":
        extra = engines._SBML_TRAJECTORY.get(engine, (None, engine))[1]
        raise engines.EngineNotInstalled(
            f"the {engine!r} engine is not installed. Install it with:\n"
            f"    pip install 'simulation-core[{extra}]'")


def _run(kind: str, payload, engine: str, req: SimulationRequest):
    if kind == "composite":
        return _run_composite(payload, req)
    _gate_engine(kind, engine)
    if engine in _DELEGATED_TRAJECTORY_ENGINES:
        return _run_sbml_via_fullreport(payload, engine, req)
    runner = _RUNNERS.get(engine)
    if runner is None:
        raise ValueError(f"unknown SBML engine {engine!r}; have {sorted(_RUNNERS)}")
    return runner(payload, req)


def _run_isolated(kind: str, payload, engine: str, req: SimulationRequest,
                  timeout_s: float = 1800.0):
    """Run one engine in its own process (tellurium and COPASI can't share one —
    each statically links libSBML). Used for the cross-engine verification."""
    import json as _json
    import subprocess
    import sys
    from dataclasses import asdict
    spec = {"kind": kind, "payload": payload,
            "request": {**asdict(req), "engine": engine, "cross_engine": None,
                        "verify": list(req.verify)}}
    try:
        proc = subprocess.run([sys.executable, "-m", "viva_simulation_core._engine_subproc"],
                              input=_json.dumps(spec), capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"isolated {engine} run timed out after {timeout_s:g} s") from None
    # stdout is exactly one JSON document: {results, wall} or {error} (see _engine_subproc).
    try:
        data = _json.loads(proc.stdout)
    except ValueError:  # no reply: the child died before writing one (e.g. a segfault)
        data = {}
    if not isinstance(data, dict):  # stray non-reply JSON on stdout
        data = {}
    if proc.returncode == 0 and "results" in data:
        return data["results"], data["wall"]
    why = data.get("error")
    if why is None:
        lines = [ln.strip() for ln in proc.stderr.splitlines() if ln.strip()]
        why = lines[-1] if lines else f"exit code {proc.returncode}"
    raise RuntimeError(f"isolated {engine} run failed: {why}")


# ---------------------------------------------------------------------- verification

def _finite(results: dict) -> bool:
    for k, v in results.items():
        if k == "time" or v is None:
            continue
        a = np.asarray(v, float)
        if a.size and not np.all(np.isfinite(a)):
            return False
    return True


def _admissible(results: dict, req: SimulationRequest) -> dict:
    bounds = {**_DEFAULT_BOUNDS, **(req.bounds or {})}
    out = {}
    for k, v in results.items():
        if k == "time" or v is None or k not in bounds:
            continue
        lo, hi = bounds[k]
        a = np.asarray(v, float)
        ok = True
        if lo is not None:
            ok = ok and bool(np.all(a >= lo - 1e-9))
        if hi is not None:
            ok = ok and bool(np.all(a <= hi + 1e-9))
        out[k] = ok
    return out


def _reproduces_card(results: dict, cv: dict) -> dict:
    """Grade the contract's OWN trajectory against the card's steady-state targets
    (same convergence formula + absolute-tol checks as inflect_models_db.validate,
    but on ``results`` rather than a fresh re-run)."""
    try:
        from inflect_models_db.validate import Check
    except Exception:  # noqa: BLE001 — inline equivalent
        from dataclasses import dataclass

        @dataclass(frozen=True)
        class Check:  # type: ignore[no-redef]
            species: str
            observed: float
            target: float
            tol: float

            @property
            def ok(self) -> bool:
                return abs(self.observed - self.target) <= self.tol

    expect = cv.get("expect") or {}
    thr = float(cv.get("rel_change_below", 1e-3))
    n = len(results.get("time") or [])
    window = max(2, n // 10)
    worst = 0.0
    missing = False
    for sp in dict.fromkeys([*expect, *(cv.get("watch") or [])]):
        series = results.get(sp)
        if not series:
            if sp in expect:
                missing = True
            continue
        tail = series[-window:]
        scale = max(abs(v) for v in series) or 1.0
        worst = max(worst, (max(tail) - min(tail)) / scale)
    converged = bool(n) and not missing and worst <= thr
    checks, all_ok = [], True
    for sp, spec in expect.items():
        series = results.get(sp)
        if not series:
            checks.append({"species": sp, "observed": None, "target": spec["target"],
                           "tol": spec["tol"], "passed": False})
            all_ok = False
            continue
        c = Check(sp, float(series[-1]), spec["target"], spec["tol"])
        all_ok = all_ok and bool(c.ok)
        checks.append({"species": sp, "observed": c.observed, "target": c.target,
                       "tol": c.tol, "passed": bool(c.ok)})
    return {"passed": bool(converged and all_ok), "converged": bool(converged),
            "max_rel_change": worst, "checks": checks}


def verify(results: dict, req: SimulationRequest, cross: dict | None = None,
           cross_error: str | None = None) -> VerificationReport:
    """``cross_error`` is why a requested cross-engine run could not produce results;
    a requested check that could not run is unverified evidence, so it fails ``passed``."""
    checks = set(req.verify)
    ran = bool(results) and any(k != "time" and v for k, v in results.items())
    finite = _finite(results) if "finite" in checks else True
    admissible = _admissible(results, req) if "admissible" in checks else None
    cross_engine = None
    notes = []
    if cross is not None:
        worst, compared = 0.0, []
        eng = req.cross_engine
        for k, v in results.items():
            if k == "time":
                continue
            other = cross.get(k)
            why = ("empty in primary output" if v is None or not len(v) else
                   f"missing in {eng} output" if other is None else
                   f"empty in {eng} output" if not len(other) else None)
            if why:   # never hide an observable that was not compared
                notes.append(f"cross-engine check ({eng}) did not compare: {k} ({why})")
                continue
            if len(v) != len(other):
                notes.append(f"cross-engine check ({eng}) compared only the first "
                             f"{min(len(v), len(other))} points of: {k} (primary {len(v)}, {eng} {len(other)})")
            n = min(len(v), len(other))   # compare and scale over the overlap only
            a = np.asarray(v, float)[:n]; b = np.asarray(other, float)[:n]
            with np.errstate(invalid="ignore"):   # inf - inf -> nan is handled just below
                diff = np.abs(a - b)
            if not np.all(np.isfinite(diff)):
                # A NaN/inf difference is unbounded disagreement, never agreement
                # (Python's max(0.0, nan) would otherwise return 0.0).
                notes.append(f"cross-engine check ({eng}) found non-finite values comparing: {k}")
                worst = float("inf")
            else:
                sc = max(np.abs(a).max(), 1e-12)
                worst = max(worst, float(np.max(diff) / sc))   # plain float: keeps the report JSON-serializable
            compared.append(k)
        if compared:
            cross_engine = {"engine": eng, "max_rel_diff": worst,
                            "within_tolerance": worst <= req.tolerance, "compared": compared}
        elif cross_error is None:   # nothing compared = nothing verified
            cross_error = f"no observable could be compared with {req.cross_engine}"
    passed = ran and finite
    if admissible is not None:
        passed = passed and all(admissible.values())
    if cross_engine is not None:
        passed = passed and cross_engine["within_tolerance"]
    if cross_error is not None:
        notes.append(f"cross-engine check ({req.cross_engine}) could not run: {cross_error}")
        passed = False
    reproduces_card = None
    if req.card_validation is not None:
        reproduces_card = _reproduces_card(results, req.card_validation)
        passed = passed and reproduces_card["passed"]
    return VerificationReport(passed=passed, ran=ran, finite=finite,
                              admissible=admissible, cross_engine=cross_engine,
                              reproduces_card=reproduces_card, notes=notes)


# --------------------------------------------------------------------- the front door

def simulate(model: Any, request: SimulationRequest | None = None, *,
             scenario: str | None = None, **kwargs) -> SimulationResult:
    """Run ``model`` and return results + verification. One interface, any engine.

    ``model`` is an SBML/Antimony string or file path, a dotted registered-composite
    id, OR the **slug of a curated model** in ``inflect-models-db`` (e.g.
    ``"reynolds-2006-acute-inflammation"``) — then the card supplies the model, the
    observables, and the time window, and ``scenario`` picks one of the card's named
    scenarios (its initial conditions). Pass a :class:`SimulationRequest` or request
    fields as keyword arguments (``duration``, ``interval``, ``observables``,
    ``engine``, ``cross_engine`` ...).
    """
    # A bare curated-model slug resolves to the card's run spec (model + scenario
    # initials + observables + time), filling only what the caller didn't set.
    if request is None and isinstance(model, str):
        from . import models_db
        if models_db.is_slug(model):
            model, kwargs = models_db.apply_to_request_kwargs(model, scenario, kwargs)
    elif scenario is not None:
        raise ValueError("scenario=... only applies to a curated-model slug "
                         "(and not together with an explicit request=)")
    req = request or SimulationRequest(**kwargs)
    kind, payload = _resolve_model(model, req)
    results, wall = _run(kind, payload, req.engine, req)

    cross = cross_error = None
    if req.cross_engine and kind == "composite":
        # _run_composite ignores the engine, so a "second" run would compare the composite with itself.
        cross_error = "cross-engine checks apply to SBML models only; a composite runs its own engine"
    elif req.cross_engine and req.cross_engine == req.engine:
        cross_error = f"cross engine equals primary engine ({req.engine}), so it is not an independent check"
    elif req.cross_engine:
        try:
            # isolate the second engine in its own process — tellurium + COPASI
            # cannot safely share one (libSBML static-link conflict).
            cross, _ = _run_isolated(kind, payload, req.cross_engine, req)
        except Exception as e:  # never fatal; recorded in the verification, not the results
            cross_error = str(e)
    report = verify(results, req, cross, cross_error)
    provenance = {"model_kind": kind, "engine": req.engine, "cross_engine": req.cross_engine,
                  "duration": req.duration, "interval": req.interval,
                  "observables": req.observables, "parameters": req.parameters}
    return SimulationResult(results=results, engine=req.engine, wall_s=wall,
                            verification=report, provenance=provenance)
