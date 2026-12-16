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

import math
import re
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
    # Output spacing. None (the default) = every 60 time units for an SBML model, and the
    # composite's own step for a composite (see _run_composite).
    interval: float | None = None
    observables: list[str] | None = None
    engine: str = "tellurium"
    model_format: str = "sbml"          # for a raw model string: 'sbml' | 'antimony'
    # {SBML id: value} initial-value overrides, the same on every engine: applied after the model's
    # own initial assignments are evaluated (they don't flow through them); a species id sets its
    # concentration, any other id its value; an id an assignment rule defines is a ValueError.
    parameters: dict = field(default_factory=dict)
    verify: tuple[str, ...] = ("ran", "finite", "admissible")
    bounds: dict | None = None          # {observable: [lo, hi]} for admissibility
    cross_engine: str | None = None     # e.g. "copasi" — re-run and check agreement
    tolerance: float = 1.0e-3           # max relative diff for cross-engine agreement
    # Curated-card grading: {"expect": {sp: {"target","tol"}}, "rel_change_below": float,
    # "watch": [species]}. When set, verify() grades THIS run against the card targets.
    card_validation: dict | None = None

    def __post_init__(self):
        # Reject a run that can't mean anything here, as a ValueError (a 422 from the runtime
        # service), rather than letting it surface as a ZeroDivisionError/TypeError mid-run.
        def positive(x):
            return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0
        if not positive(self.duration):
            raise ValueError(f"duration must be a positive number, got {self.duration!r}")
        if self.interval is not None and not positive(self.interval):
            raise ValueError(f"interval must be a positive number, got {self.interval!r}")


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
    # process-bigraph's built-in run profile (every run goes through a Composite):
    # {"total","process_time","framework_time","fraction_in_processes","per_process","top"}.
    profile: dict | None = None

    def as_dict(self) -> dict:
        d = {k: v for k, v in asdict(self).items()}
        return d


class SimulationFailed(RuntimeError):
    """The engine accepted the model but failed while running it (e.g. the integrator gave up).
    A RuntimeError, so callers that caught the engine's own RuntimeError still do."""


# -------------------------------------------------------------------- model intake

# Output spacing for an SBML model when the request sets none.
_SBML_DEFAULT_INTERVAL = 60.0


def _sbml_interval(req: SimulationRequest) -> float:
    return _SBML_DEFAULT_INTERVAL if req.interval is None else req.interval


# Default physical bounds for the shared sepsis observables (admissibility checks).
_DEFAULT_BOUNDS = {
    "SBP": [0, 300], "DBP": [0, 300], "MAP": [0, 300], "HR": [0, 400], "CO": [0, 50],
    "COmeas": [0, 50], "SVR": [0, 50], "Vblood": [0, 1e5], "blood_volume": [0, 1e5],
    "TI": [0.0, 1.0], "tissue_integrity": [0.0, 1.0], "PB": [0, None], "blood_pathogen": [0, None],
}


# The SBML root element, with or without a namespace prefix (`<sbml` or e.g. `<ns0:sbml`).
_SBML_ROOT = re.compile(r"<(?:[A-Za-z_][\w.-]*:)?sbml\b")


def _looks_like_path(model: Any) -> bool:
    return isinstance(model, (str, Path)) and len(str(model)) < 400 and Path(str(model)).exists()


def _resolve_model(model: Any, req: SimulationRequest):
    """Return ('sbml', sbml_text) or ('composite', spec). Accepts an SBML/Antimony
    string or file, or a dotted registered-composite id."""
    # a registered composite id, e.g. "viva_simulation_core.composites.sepsis_sbml.sepsis_sbml"
    if isinstance(model, str) and "." in model and "\n" not in model and "<" not in model \
            and not _looks_like_path(model):
        return ("composite", model)
    from_file = _looks_like_path(model)
    text = Path(str(model)).read_text() if from_file else str(model)
    is_sbml = bool(_SBML_ROOT.search(text))
    if req.model_format == "antimony" and not is_sbml:
        import tellurium as te
        try:
            text = te.antimonyToSBML(text)
        except Exception as e:  # tellurium raises a bare Exception for a syntax error
            raise ValueError(f"model is not valid Antimony: {e}") from e
    elif not is_sbml:
        # Name a file rather than quote it: its contents are not the caller's to see in an error.
        what = f"file {str(model)!r}" if from_file else f"model {text[:80]!r}"
        raise ValueError(f"{what} is not SBML text, an existing file, a registered composite id or a "
                         "curated-model slug (pass model_format='antimony' for Antimony; slugs need the "
                         "models-db extra)")
    return ("sbml", text)


# ------------------------------------------------------------------- engine runners

def _rr_species(rr) -> set[str]:
    return set(rr.model.getFloatingSpeciesIds()) | set(rr.model.getBoundarySpeciesIds())


def _rr_apply_parameters(rr, parameters) -> None:
    """Apply ``req.parameters`` to a RoadRunner model. A species id sets its concentration, the
    quantity every engine reports for a species (a bare species id in roadrunner is the amount);
    any other id (parameter, compartment) sets its value. Non-species go first, so a species
    concentration is taken in the compartment size being set."""
    species = _rr_species(rr)
    for k, v in sorted((parameters or {}).items(), key=lambda kv: kv[0] in species):
        try:
            rr.setValue(f"[{k}]" if k in species else k, float(v))
        except RuntimeError as e:   # unknown id, or one an assignment rule defines
            raise ValueError(f"cannot set parameter {k!r}: {e}") from e


def _run_sbml_tellurium(sbml: str, req: SimulationRequest):
    import roadrunner
    try:
        rr = roadrunner.RoadRunner(sbml)
    except RuntimeError as e:  # unreadable or invalid SBML
        raise ValueError(f"tellurium could not load the model: {e}") from e
    rr.getIntegrator().setValue("relative_tolerance", 1e-6)
    rr.getIntegrator().setValue("absolute_tolerance", 1e-10)
    rr.reset()
    _rr_apply_parameters(rr, req.parameters)
    obs = req.observables or []
    for k in obs:   # an unknown id is the caller's mistake, not a failed run
        try:
            rr.getValue(k)
        except RuntimeError as e:
            raise ValueError(f"tellurium: the model has no {k!r} to report ({e})") from e
    # Report a species as its concentration ("[S]"), as COPASI, pysces and viva-tellurium do;
    # roadrunner's bare "S" selection is the amount, which differs whenever the compartment isn't 1.
    species = _rr_species(rr)
    sel = ["time"] + [f"[{k}]" if k in species else k for k in obs]
    n = max(2, int(round(req.duration / _sbml_interval(req))) + 1)
    t0 = time.perf_counter()
    arr = np.array(rr.simulate(0, req.duration, n, sel))
    wall = time.perf_counter() - t0
    results = {"time": arr[:, 0].tolist()}
    for i, k in enumerate(obs, start=1):
        results[k] = arr[:, i].tolist()
    return results, wall


def _copasi_apply_parameters(COPASI, model, parameters) -> dict:
    """Apply ``req.parameters`` by SBML id with the roadrunner runner's meaning, and return the
    model's entities by SBML id. The model's initial assignments are evaluated first and then
    frozen (as roadrunner's set-after-reset and its getCurrentSBML do), so an override changes only
    the entity it names: a species its initial concentration, a compartment or global parameter its
    initial value. An id an assignment rule defines can't be set (ValueError, as on roadrunner)."""
    entities = {e.getSBMLId(): e for e in [*model.getCompartments(), *model.getModelValues(),
                                           *model.getMetabolites()]}
    if not parameters:
        return entities
    unknown = sorted(set(parameters) - set(entities))
    if unknown:
        raise ValueError(f"COPASI: the model has no species, compartment or parameter with id {unknown}")
    ruled = sorted(k for k in parameters if entities[k].getStatus() == COPASI.CModelEntity.Status_ASSIGNMENT)
    if ruled:
        raise ValueError(f"COPASI: {ruled} is defined by an assignment rule, so it can't be set")
    frozen = [ent for ent in entities.values() if ent.getInitialExpression()]
    for ent in frozen:   # freeze initial assignments at the values import computed
        ent.setInitialExpression("")
    if frozen:   # rebuild the dependency graph, or updateInitialValues still applies the old expressions
        model.setCompileFlag(True)
        model.compileIfNecessary()
    species = {k for k in parameters if isinstance(entities[k], COPASI.CMetab)}
    # Non-species first, so a species concentration is taken in the compartment size being set.
    for keys, setter, ref in ((set(parameters) - species, "setInitialValue", "getInitialValueReference"),
                              (species, "setInitialConcentration", "getInitialConcentrationReference")):
        changed = COPASI.ObjectStdVector()
        for k in sorted(keys):
            getattr(entities[k], setter)(float(parameters[k]))
            changed.append(getattr(entities[k], ref)())
        if changed.size():
            model.updateInitialValues(changed)   # recompute what follows from them (e.g. amounts)
    return entities


def _copasi_constant(COPASI, ent):
    """A fixed entity's value, which COPASI leaves out of the time series; None if it can change."""
    fixed = COPASI.CModelEntity.Status_FIXED
    if ent is None or ent.getStatus() != fixed:
        return None
    if isinstance(ent, COPASI.CMetab):
        return ent.getInitialConcentration() if ent.getCompartment().getStatus() == fixed else None
    return ent.getInitialValue()


def _run_sbml_copasi(sbml: str, req: SimulationRequest):
    import COPASI
    dm = COPASI.CRootContainer.addDatamodel()
    try:
        return _copasi_run(COPASI, dm, sbml, req)
    finally:
        COPASI.CRootContainer.removeDatamodel(dm)


def _copasi_run(COPASI, dm, sbml: str, req: SimulationRequest):
    COPASI.CCopasiMessage.getAllMessageText()  # drop earlier messages so an error names only this model
    try:
        imported = dm.importSBMLFromString(sbml)
    except COPASI.CCopasiException:
        imported = False
    if not imported:
        raise ValueError(f"COPASI could not import the model: {COPASI.CCopasiMessage.getAllMessageText().strip()}")
    entities = _copasi_apply_parameters(COPASI, dm.getModel(), req.parameters)
    task = dm.getTask("Time-Course"); task.setMethodType(COPASI.CTaskEnum.Method_deterministic)
    prob = task.getProblem()
    n = max(2, int(round(req.duration / _sbml_interval(req))) + 1)
    prob.setDuration(float(req.duration)); prob.setStepNumber(n - 1)
    prob.setTimeSeriesRequested(True); prob.setOutputStartTime(0.0); prob.setAutomaticStepSize(False)
    task.setScheduled(True); m = task.getMethod()
    for pn, v in (("Relative Tolerance", 1e-6), ("Absolute Tolerance", 1e-10), ("Max Internal Steps", 1000000)):
        p = m.getParameter(pn);  p.setValue(float(v)) if p else None
    task.initializeRaw(COPASI.CCopasiTask.OUTPUT_UI)
    COPASI.CCopasiMessage.getAllMessageText()
    t0 = time.perf_counter(); ok = task.processRaw(True); wall = time.perf_counter() - t0
    if not ok:   # COPASI keeps the time series up to the failure; don't pass it off as a run
        raise RuntimeError(f"COPASI time course failed: {COPASI.CCopasiMessage.getAllMessageText().strip()}")
    ts = task.getTimeSeries()
    # Look observables up by SBML id first: a column's title is the entity's display name,
    # which differs from its id in many BioModels (e.g. species S1 named "Glucose").
    by_id = {ts.getSBMLId(i, dm): i for i in range(1, ts.getNumVariables())}
    col = {ts.getTitle(i): i for i in range(ts.getNumVariables())}
    steps = ts.getRecordedSteps()
    results = {"time": [ts.getData(s, col.get("Time", 0)) for s in range(steps)]}
    for k in (req.observables or []):
        c = next((x for x in (by_id.get(k), col.get(k), col.get("Values[%s]" % k)) if x is not None), None)
        # getConcentrationData: a species' concentration (getData is its particle number); any
        # other entity's value, same as getData.
        if c is not None:
            results[k] = [ts.getConcentrationData(s, c) for s in range(steps)]
        else:   # not in the series: a fixed entity is constant; anything else (e.g. a flux) is None
            v = _copasi_constant(COPASI, entities.get(k))
            results[k] = [v] * steps if v is not None else None
    return results, wall


# Generator parameters that set a composite's per-update step, by ecosystem convention:
# the workspace composites declare ``interval_s``; the curated inflect-models-db
# composites declare ``interval``. In a coupled composite it is also the coupling step.
_STEP_PARAMS = ("interval_s", "interval")
# A composite's default observables: the model's state vector and its parameters store.
_DEFAULT_OBSERVABLE_STORES = ("species", "parameters")
# Emitted values that are the time axis, never observables.
_TIME_STORES = ("time", "global_time")
# Tolerance (in units of one step / one output interval) for float step and grid checks.
_GRID_TOL = 1e-6


def _time_rounding_keeps(step: float) -> bool:
    """Whether process-bigraph's time rounding leaves ``step`` unchanged. A Composite rounds
    update times to its edge intervals' decimal precision, ``interval_time_precision``,
    which it reads off ``str(step)`` (``'2.5e-05'`` -> 5 places -> 3e-05), and does not
    round at all when that precision is 0."""
    from process_bigraph import interval_time_precision
    p = interval_time_precision(step)
    return p == 0 or round(step, p) == step


def _on_time_grid(step: float) -> bool:
    """A short decimal step that process-bigraph's time rounding keeps exact, so every
    update lands exactly on a multiple of the step."""
    from process_bigraph import interval_time_precision
    return interval_time_precision(step) <= 9 and _time_rounding_keeps(step)


def _model_step(interval: float, default: float) -> float:
    """The largest step no coarser than ``default`` that divides ``interval`` evenly.

    When the step has to divide ``interval`` unevenly, it is the largest such step on
    process-bigraph's decimal time grid (25 over a default of 10 -> 6.25, not 8.333...),
    which keeps every update time an exact multiple of the interval. Raises ValueError
    when process-bigraph's time rounding would change the step (e.g. ``2.5e-05``, which
    it rounds to ``3e-05``).
    """
    k = interval / default
    if k <= 1 + _GRID_TOL:
        step = interval
    elif abs(k - round(k)) <= _GRID_TOL:
        step = default
    else:
        n = math.ceil(k)
        step = next((interval / m for m in range(n, min(10 * n, n + 1000) + 1)
                     if _on_time_grid(interval / m)), interval / n)
    if not _time_rounding_keeps(step):
        raise ValueError(f"interval {interval!r} needs a step of {step!r}, which process-bigraph's "
                         f"decimal time grid cannot represent exactly")
    return step


def _vector_ids(comp, emitter_path: tuple) -> dict[str, dict[str, int]]:
    """Emitter row key -> {element id: index}, for each emitted array store that a process
    names: viva-tellurium's bulk ``species`` port, ordered by ``get_species_ids()``."""
    from bigraph_schema import resolve_path

    def store(edge_path, wire):
        wire = [wire] if isinstance(wire, str) else wire
        return resolve_path(edge_path[:-1] + tuple(wire)) if isinstance(wire, (list, tuple)) else None

    ids_at = {}
    for path, edge in comp.edge_paths.items():
        get_ids = getattr(edge.get("instance"), "get_species_ids", None)
        target = store(path, (edge.get("outputs") or {}).get("species"))
        if callable(get_ids) and target is not None:
            ids_at[target] = {sid: i for i, sid in enumerate(get_ids())}
    wires = (comp.edge_paths.get(emitter_path) or {}).get("inputs") or {}
    return {key: ids_at[s] for key, wire in wires.items()
            if (s := store(emitter_path, wire)) is not None and s in ids_at}


def _names_in(store: str, value, vector_ids: dict):
    """The names one emitted store carries: a map's keys, a named array's element ids,
    or, for any other value, the store's own name."""
    if isinstance(value, dict):
        return value
    ids = vector_ids.get(store)
    return ids if ids is not None else (store,)


def _value_of(row: dict, store: str, name: str, vector_ids: dict) -> float | None:
    """The number ``name`` holds in ``row``'s ``store``, or None if it holds none there."""
    value = row.get(store)
    ids = vector_ids.get(store)
    if isinstance(value, dict):
        x = value.get(name)
    elif ids is not None:
        ok = isinstance(value, (list, tuple, np.ndarray)) and len(value) == len(ids) and name in ids
        x = value[ids[name]] if ok else None
    else:
        x = value if name == store else None
    return float(x) if isinstance(x, (int, float, np.number)) and not isinstance(x, bool) else None


def _row_time(row: dict) -> float:
    return row.get("global_time", row.get("time", 0.0))


def _run_composite(cid: str, req: SimulationRequest):
    """Run a registered composite for ``req.duration`` and read its emitted rows.

    ``cid`` is the composite's registered dotted id. A curated inflect-models-db model is
    reachable as a composite only by ``inflect_models_db.bigraph.modelsdb_<slug>``, not a
    bare ``modelsdb_<slug>`` (or by its slug, which simulate() runs as SBML).

    The step is the generator's ``interval_s`` / ``interval`` parameter (``_STEP_PARAMS``).
    In a coupled composite it is also the coupling step, so it changes the result, and
    it is never coarsened past the generator's declared default. The composite runs for
    ``req.duration`` in one ``run()`` call and emits a row at each of its own updates:

    - ``req.interval`` None: nothing is passed in; the composite runs at its own step and
      every emitted row is returned.
    - ``req.interval`` set: the step becomes the largest one no coarser than the default
      that divides ``req.interval`` evenly (``req.interval`` itself when finer than the
      default; see ``_model_step``), and only rows on the ``req.interval`` grid (from the
      composite's start time, up to ``req.duration``) are returned. A step the caller put
      in ``req.parameters`` wins, and must be a positive step that divides
      ``req.interval`` on process-bigraph's time grid (else ValueError); the output grid
      still follows ``req.interval``. A composite with no step parameter keeps its own
      step, so only the grid times that land on its updates are returned.

    Observables resolve from any store in the emitted rows: a top-level value, a key of a
    map store such as ``parameters``, or a named element of the ``species`` array. With
    none requested, every name in the ``species`` and ``parameters`` stores is returned.
    ValueError is raised for an observable that is the time axis, is in no row, is in
    more than one store, or holds no number, and for one missing from a row after it
    first appears; only leading rows from before every observable appears are dropped.
    """
    from difflib import get_close_matches
    from process_bigraph import Composite, gather_emitter_results
    from process_bigraph.emitter import RAMEmitter
    from process_bigraph.composite_spec import get as get_spec
    import importlib
    from .core import build_core
    core = build_core(); core.register_link("ram-emitter", RAMEmitter)
    spec = get_spec(cid)
    if spec is None and "." in cid:
        importlib.import_module(cid.rsplit(".", 1)[0]); spec = get_spec(cid)
    if spec is None:
        raise ValueError(f"composite not found: {cid}")
    if req.interval is not None and not req.interval > 0:
        raise ValueError(f"interval must be positive, got {req.interval!r}")
    for k in req.observables or ():
        if k in _TIME_STORES:
            raise ValueError(f"{k!r} is the time axis (results['time']), not an observable")
    params = dict(req.parameters or {})
    knob = next((p for p in _STEP_PARAMS if p in spec.parameters), None)
    default = spec.parameters[knob].get("default") if knob else None
    if not (isinstance(default, (int, float)) and not isinstance(default, bool) and default > 0):
        knob = None   # no declared positive default step: leave the step alone
    if knob and req.interval is not None:
        if knob in params:   # the caller's step wins, but must land on the output grid
            step = float(params[knob])
            g = req.interval / step if step > 0 else 0.5
            if abs(g - round(g)) > _GRID_TOL or not _time_rounding_keeps(step):
                raise ValueError(f"{knob}={params[knob]!r} is not a positive step that divides "
                                 f"interval={req.interval!r} on process-bigraph's time grid, so "
                                 f"composite {cid!r} would have no updates on that output grid")
        else:
            params[knob] = _model_step(req.interval, float(default))
    # to_document(emit=True) carries the generator's emitter; to_composite() drops it.
    doc = spec.to_document(params, core=core)
    doc = doc.get("state", doc)
    comp = Composite({"state": doc}, core=core)
    comp._profile_per_process = True   # per-process invoke timing for the run profile
    # One run() over the whole duration: the composite steps itself, and the output is
    # thinned to the grid below (rows exist only at its own updates).
    start = comp.state.get("global_time", 0.0)   # the output grid's origin
    t0 = time.perf_counter()
    comp.run(req.duration)
    wall = time.perf_counter() - t0
    profile = _profile_dict(comp.timing_summary())
    er = gather_emitter_results(comp)
    epath = ("emitter",) if ("emitter",) in er else next(iter(er), None)
    rows = er.get(epath) or []
    if req.interval is not None:
        rows = [r for r in rows if abs((g := (_row_time(r) - start) / req.interval) - round(g)) <= _GRID_TOL]
    vector_ids = _vector_ids(comp, epath) if rows else {}
    # Index names per store once (ordered unions), then build only the requested columns.
    names_by_store: dict[str, dict] = {}
    for row in rows:
        for store, value in row.items():
            names_by_store.setdefault(store, {}).update(dict.fromkeys(_names_in(store, value, vector_ids)))
    where: dict[str, list[str]] = {}
    for store, names in names_by_store.items():
        for name in names:
            where.setdefault(name, []).append(store)
    source = {}   # observable -> the one store it is read from
    if req.observables:
        known = sorted(k for k in where if k not in _TIME_STORES)
        for k in req.observables:
            stores = where.get(k)
            if not stores:
                msg = (f"observable {k!r} not in composite {cid!r} outputs ({len(known)} names; "
                       f"closest: {get_close_matches(k, known, n=5)})")
                raise ValueError(msg + (f": {known}" if len(known) < 50 else ""))
            if len(stores) > 1:
                raise ValueError(f"observable {k!r} is ambiguous in composite {cid!r}: "
                                 f"found in stores {sorted(stores)}")
            source[k] = stores[0]
    else:
        for s in _DEFAULT_OBSERVABLE_STORES:
            for k in names_by_store.get(s, {}):
                source.setdefault(k, s)
    cols = {k: [_value_of(r, s, k, vector_ids) for r in rows] for k, s in source.items()}
    have = [all(col[i] is not None for col in cols.values()) for i in range(len(rows))]
    first = have.index(True) if True in have else len(rows)
    for k, col in cols.items():
        if rows and all(x is None for x in col):
            raise ValueError(f"observable {k!r} in composite {cid!r} store {source[k]!r} "
                             f"holds no number")
        gap = next((i for i in range(first, len(rows)) if col[i] is None), None)
        if gap is not None:
            raise ValueError(f"observable {k!r} in composite {cid!r} is missing from the row "
                             f"at t={_row_time(rows[gap])} after it first appears")
    results = {"time": [_row_time(r) for r in rows[first:]]}
    results.update({k: col[first:] for k, col in cols.items()})
    return results, wall, profile


_RUNNERS = {"tellurium": _run_sbml_tellurium, "copasi": _run_sbml_copasi}

# Exact-ODE engines reached through the engine-core FullReportUTCStep contract
# (viva_simulation_core.analysis.run_engines). tellurium/copasi keep their direct runners.
_DELEGATED_TRAJECTORY_ENGINES = frozenset({"pysces"})


def _profile_dict(ts) -> dict:
    """JSON-safe view of process-bigraph's TimingSummary from one Composite.run()."""
    def _key(p):
        return "/".join(str(x) for x in p) if isinstance(p, tuple) else str(p)
    return {
        "total": float(ts.total),
        "process_time": float(ts.process_time),
        "framework_time": float(ts.framework_time),
        "fraction_in_processes": float(ts.fraction_in_processes()),
        "per_process": {_key(p): float(s) for p, s in ts.per_process.items()},
        "top": [[_key(p), float(s)] for p, s in ts.top(10)],
    }


def _run_sbml_via_fullreport(sbml: str, engine: str, req: SimulationRequest):
    """Run SBML under a delegated engine (pysces) via its engine-core FullReportUTCStep;
    normalize to the tellurium runner shape (n+1 points incl. t=0; ``req.parameters``
    applied; unknown observable raises)."""
    import os
    import tempfile
    from .analysis.run_engines import run_fullreport
    if req.parameters:
        import roadrunner
        rr = roadrunner.RoadRunner(sbml)
        _rr_apply_parameters(rr, req.parameters)
        sbml = rr.getCurrentSBML()
    n = max(2, int(round(req.duration / _sbml_interval(req))) + 1)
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
        results[k] = [row[cols.index(k)] for row in values]
    return results, rep["wall_ms"] / 1e3


# An SBML run's direct runner is the source of truth for its columns/units/parameter
# semantics. `_run_sbml_via_composite` wraps whichever one applies in a process-bigraph
# Step so every run is a Composite run (and carries a timing profile) WITHOUT changing
# results.
def _sbml_runner(engine: str):
    if engine in _DELEGATED_TRAJECTORY_ENGINES:
        return lambda sbml, req: _run_sbml_via_fullreport(sbml, engine, req)
    runner = _RUNNERS.get(engine)
    if runner is None:
        raise ValueError(f"unknown SBML engine {engine!r}; have {sorted(_RUNNERS)}")
    return runner


def _make_engine_step_cls():
    """A process-bigraph Step that wraps an SBML engine's direct runner, so an SBML
    run executes INSIDE a Composite (and `timing_summary()` sees it) while producing
    byte-identical results to the direct runner. Defined lazily to keep process_bigraph
    out of module import (the lazy-engine invariant)."""
    from process_bigraph import Step

    class _EngineTrajectoryStep(Step):
        # The run spec travels as config (schema-friendly scalars + maps); the step
        # rebuilds a minimal request and calls the engine's direct runner in update().
        config_schema = {
            "model_source": "string",
            "engine": "string",
            "duration": "float",
            "interval": "maybe[float]",
            "model_format": {"_type": "string", "_default": "sbml"},
            "observables": "list[string]",
            "parameters": "tree",
        }

        def inputs(self):
            return {}

        def outputs(self):
            return {"result": "tree"}

        def update(self, state):
            c = self.config
            req = SimulationRequest(
                duration=float(c["duration"]),
                interval=(None if c.get("interval") is None else float(c["interval"])),
                observables=list(c.get("observables") or []) or None,
                engine=c["engine"], model_format=c.get("model_format", "sbml"),
                parameters=dict(c.get("parameters") or {}),
            )
            results, wall = _sbml_runner(c["engine"])(c["model_source"], req)
            return {"result": {"results": results, "wall": float(wall)}}

    return _EngineTrajectoryStep


def _run_sbml_via_composite(sbml: str, engine: str, req: SimulationRequest):
    """Run an SBML model INSIDE a process-bigraph Composite (wrapping the engine's
    direct runner in a Step), so every run is a composite run carrying a timing
    profile. Results are identical to the direct runner. Returns ``(results, wall, profile)``."""
    from process_bigraph import Composite
    from .core import build_core
    core = build_core()
    core.register_link("_EngineTrajectoryStep", _make_engine_step_cls())
    doc = {
        "result": {},
        "engine": {
            "_type": "step", "address": "local:_EngineTrajectoryStep",
            "config": {
                "model_source": sbml, "engine": engine,
                "duration": float(req.duration),
                "interval": req.interval, "model_format": req.model_format,
                "observables": list(req.observables or []),
                "parameters": dict(req.parameters or {}),
            },
            "outputs": {"result": ["result"]},
        },
    }
    comp = Composite({"state": doc}, core=core)
    comp._profile_per_process = True
    comp.run(float(req.duration))
    rep = comp.state.get("result") or {}
    if "results" not in rep:   # the step did not fire / produced nothing
        raise RuntimeError(f"{engine} produced no trajectory in the composite run")
    return rep["results"], float(rep["wall"]), _profile_dict(comp.timing_summary())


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
    """Every run is a process-bigraph Composite run, returning
    ``(results, wall, profile)`` — a registered composite, or an SBML model run
    through its engine's FullReportUTCStep inside a Composite."""
    if kind == "composite":
        return _run_composite(payload, req)
    _gate_engine(kind, engine)
    return _run_sbml_via_composite(payload, engine, req)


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
    from . import models_db
    if request is None and models_db.is_slug(model):
        model, kwargs = models_db.apply_to_request_kwargs(model, scenario, kwargs)
    elif request is not None and models_db.is_slug(model):
        raise ValueError(f"{model!r} is a curated-model slug, which resolves only without request=; "
                         "pass the request fields as keyword arguments instead")
    elif scenario is not None:
        raise ValueError("scenario=... only applies to a curated-model slug "
                         "(and not together with an explicit request=)")
    req = request or SimulationRequest(**kwargs)
    kind, payload = _resolve_model(model, req)
    try:
        results, wall, profile = _run(kind, payload, req.engine, req)
    except (NotImplementedError, RecursionError):   # RuntimeError subclasses that mean a code defect
        raise
    except RuntimeError as e:   # an engine failing mid-run; bad input is a ValueError, raised earlier
        what = "the composite" if kind == "composite" else req.engine
        raise SimulationFailed(f"{what} failed while running the model: {e}") from e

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
    # The interval used: an SBML run always has one; a composite's None = its own step.
    interval = req.interval if kind == "composite" else _sbml_interval(req)
    provenance = {"model_kind": kind, "engine": req.engine, "cross_engine": req.cross_engine,
                  "duration": req.duration, "interval": interval,
                  "observables": req.observables, "parameters": req.parameters}
    return SimulationResult(results=results, engine=req.engine, wall_s=wall,
                            verification=report, provenance=provenance, profile=profile)
