"""The predict step's work, without the runtime: candidates + observations in, a prediction set out.

Everything here is plain Python over plain dicts (the `data` of the runtime's messages), so it can
be tested without praenora.sdk. module.py is the thin class the runtime calls.

Message layout (PROVISIONAL, pending the team's contract):
  in   pmp.candidate-set@0.1.0: candidates[] {id, model {href, sha256}, parameters, status, origin, x-...};
       href: an RFC 2397 data: URI carrying the member's Antimony text in the message itself (base64
       or percent-encoded); sha256 is the digest of that text. Members are not read from files: the
       runtime's current rules allow a module no file I/O (everything it computes from comes
       through its documents), so file paths and file:// URIs are refused
       pmp.observation-batch@0.1.0: window {start, end}, time_unit, observations[] {series_id, variable_id, ...}
  out  pmp.prediction-set@0.1.0: issued_at (= the window's end), time_unit, and one row per member,
       variable and output time: {series_id, variable_id, time, prediction_kind "state",
       value, draw (the member's position), x-candidate (its id)}. Members whose run failed sim-core's
       checks give no rows; every member, failed or not, is listed in the top-level x-members with
       its flags, error and x- fields, so UQ can see what was left out.
       The message is the whole output: the module writes no files (the runtime records the
       message as the workflow's output).
"""

import base64
import binascii
import hashlib
import itertools
import math
import os
from urllib.parse import unquote_to_bytes

PREDICTION_KIND = "state"
DEFAULTS = {"horizon": 10.0, "output_interval": 1.0, "engine": "tellurium", "variables": None,
            "time_scale": 1.0}
# Relative tolerance when matching the simulator's time grid to the requested output times.
_TIME_TOL = 1e-9


class PredictError(ValueError):
    """A request the step cannot serve (bad parameters or messages, a model not inline or altered).
    module.py turns it into the runtime's INVALID_ARGUMENT."""


def parameters(raw):
    """Validated parameters, with defaults. raw: the step's parameters (a dict or None)."""
    p = dict(DEFAULTS)
    for key, value in (raw or {}).items():
        if key not in DEFAULTS:
            raise PredictError("unknown parameter %r" % key)
        p[key] = value
    for key in ("horizon", "output_interval", "time_scale"):
        v = p[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
            raise PredictError("%s must be a positive number" % key)
        p[key] = float(v)
    if not isinstance(p["engine"], str) or not p["engine"]:
        raise PredictError("engine must be a non-empty string")
    v = p["variables"]
    if v is not None and not (isinstance(v, dict) and v and
                              all(isinstance(a, str) and isinstance(b, str) for a, b in v.items())):
        raise PredictError("variables must map variable ids to model species ids")
    return p


def read_model(href):
    """The bytes of a member's model. href is an RFC 2397 data: URI carrying the model in the message
    itself, base64 (data:...;base64,<text>) or percent-encoded (data:,<text>). Anything else (a file
    path, a file:// or other URI) is refused: the module reads no files."""
    if not isinstance(href, str) or not href:
        raise PredictError("model.href must be a non-empty string")
    if href[:5].lower() != "data:":
        raise PredictError("model.href must be a data: URI carrying the model (got %r); the module "
                           "reads no files, so put the member's Antimony text in the candidate set"
                           % (href if len(href) <= 60 else href[:57] + "..."))
    header, sep, payload = href[5:].partition(",")
    if not sep:
        raise PredictError("model.href: a data: URI needs a comma before its data")
    if header.lower().endswith(";base64"):
        try:
            return base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            raise PredictError("model.href: the data: URI is not valid base64")
    return unquote_to_bytes(payload)


def load_models(candidate_set):
    """[(candidate, Antimony text)] in the message's order; checks each model against its sha256."""
    candidates = candidate_set.get("candidates") if isinstance(candidate_set, dict) else None
    if not isinstance(candidates, list) or not candidates:
        raise PredictError("the candidate set has no candidates")
    seen, out = set(), []
    for c in candidates:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not isinstance(c.get("model"), dict):
            raise PredictError("every candidate needs an id and a model {href, sha256}")
        if c["id"] in seen:
            raise PredictError("candidate id %r appears twice" % c["id"])
        seen.add(c["id"])
        try:
            data = read_model(c["model"].get("href"))
        except PredictError as e:
            raise PredictError("candidate %s: %s" % (c["id"], e))
        if hashlib.sha256(data).hexdigest() != c["model"].get("sha256"):
            raise PredictError("candidate %s: the model does not match its sha256" % c["id"])
        try:
            out.append((c, data.decode("utf-8")))
        except UnicodeDecodeError:
            raise PredictError("candidate %s: the model is not UTF-8 text" % c["id"])
    return out


def window_of(batch):
    """(window end, time unit, series id, variable ids in order of first appearance)."""
    if not isinstance(batch, dict):
        raise PredictError("the observation batch is missing")
    window, unit, rows = batch.get("window"), batch.get("time_unit"), batch.get("observations")
    if not isinstance(window, dict) or not isinstance(window.get("end"), (int, float)):
        raise PredictError("the observation batch has no window end")
    if not isinstance(unit, str) or not isinstance(rows, list):
        raise PredictError("the observation batch needs time_unit and observations")
    series = sorted({r.get("series_id") for r in rows if isinstance(r, dict)})
    if len(series) != 1:
        raise PredictError("expected observations of exactly one series, got %d" % len(series))
    variables = []
    for r in rows:
        if r.get("variable_id") not in variables:
            variables.append(r.get("variable_id"))
    return float(window["end"]), unit, series[0], variables


def _ensemble_api():
    """sim-core's simulate_ensemble with what reading its store from memory needs, or None where
    they are missing (as in praenora-runtime-pyenv 0.1.0, whose sim-core predates simulate_ensemble
    and which has no xarray, zarr or fsspec)."""
    try:
        import fsspec
        import xarray
        import zarr  # noqa: F401  (xarray writes and reads the store with it)
        from viva_simulation_core.ensemble import EnsembleMember, EnsembleRequest, simulate_ensemble
    except ImportError:
        return None
    return fsspec, xarray, EnsembleMember, EnsembleRequest, simulate_ensemble


_STORE_IDS = itertools.count()


def _run_ensemble(api, models, species, p, model_end, model_interval):
    """The members through sim-core's simulate_ensemble, its zarr store kept in memory.

    simulate_ensemble always writes its (member x time) dataset to a zarr store at out_uri. Here
    that is fsspec's in-memory filesystem (memory://), not a file: the store is read back and
    removed again, and nothing touches the disk. Its name is unique within the process (no
    randomness) and never reaches the output."""
    fsspec, xr, EnsembleMember, EnsembleRequest, simulate_ensemble = api
    members = [EnsembleMember(model=text, model_format="antimony",
                              parameters=dict(c.get("parameters") or {}))
               for c, text in models]
    request = EnsembleRequest(duration=model_end, interval=model_interval, observables=list(species),
                              engine=p["engine"], max_workers=1)  # one process: the runtime's sandbox
    uri = "memory://simcore-predict/%d-%d.zarr" % (os.getpid(), next(_STORE_IDS))  # allows no fork
    memory = fsspec.filesystem("memory")
    try:
        result = simulate_ensemble(members, request, out_uri=uri)
        ds = xr.open_zarr(uri).load()  # load() copies the data out before the store goes
    finally:
        if memory.exists(uri):
            memory.rm(uri, recursive=True)
    n, size = len(models), ds.sizes["time"]
    values = {s: (ds[s].values if s in ds else _nan_grid(n, size)) for s in species}
    flags = [{k: bool(m[k]) for k in ("ran", "finite", "admissible")} for m in result.members]
    for f, m in zip(flags, result.members):
        f["error"] = m["error"]
    return [float(t) for t in ds["time"].values], values, flags


def _nan_grid(n, size):
    import numpy as np
    return np.full((n, size), np.nan)


def _admissible(report):
    """simulate_ensemble's reading of a verification report's admissible entry."""
    if report is None:
        return True
    if isinstance(report, dict):
        return all(bool(x) for x in report.values())
    return bool(report)


def _run_members(models, species, p, model_end, model_interval):
    """The members one by one through sim-core's simulate(), as simulate_ensemble does them, for a
    sim-core without simulate_ensemble. Returns what _run_ensemble returns, built the same way
    (simulate_ensemble's own assembly of a member's flags and values)."""
    import numpy as np
    from viva_simulation_core import SimulationRequest, simulate

    runs = []
    for c, text in models:
        request = SimulationRequest(duration=model_end, interval=model_interval,
                                    observables=list(species), engine=p["engine"],
                                    model_format="antimony",
                                    parameters=dict(c.get("parameters") or {}))
        try:
            out = simulate(text, request)
            v = out.verification
            runs.append({"results": out.results,
                         "verification": v.as_dict() if hasattr(v, "as_dict") else dict(v),
                         "error": None})
        except Exception as e:  # a failing member must not stop the others
            runs.append({"results": None, "verification": {"ran": False, "finite": False,
                                                            "admissible": None},
                         "error": "%s: %s" % (type(e).__name__, e)})

    first = next((r["results"] for r in runs if r["results"]), None)
    if first is not None and "time" in first:
        axis = np.asarray(first["time"], dtype=float)
    else:
        axis = np.arange(int(round(model_end / model_interval)) + 1, dtype=float) * model_interval
    values = {s: _nan_grid(len(models), len(axis)) for s in species}
    flags = []
    for i, r in enumerate(runs):
        res, v = r["results"], r["verification"] or {}
        ran = bool(res) and bool(v.get("ran", True))
        finite = False
        if res:
            finite = True
            for s in species:
                if s not in res:
                    finite = False  # a member with a hole must not pass the finite check
                    continue
                a = np.asarray(res[s], dtype=float)
                if not np.isfinite(a).all():
                    finite = False
                    a = np.where(np.isfinite(a), a, np.nan)
                m = min(len(axis), len(a))
                values[s][i, :m] = a[:m]
        flags.append({"ran": ran, "finite": finite,
                      "admissible": ran and _admissible(v.get("admissible")), "error": r["error"]})
    return [float(t) for t in axis], values, flags


def _run(models, species, p, model_end, model_interval):
    """Runs the members with sim-core. Returns (the simulator's time axis, {species: member x time
    values}, [per member: ran, finite, admissible, error], which sim-core function ran them).

    simulate_ensemble where the environment has it, else simulate() member by member; both give
    the same values and flags, so the output does not depend on which one ran."""
    api = _ensemble_api()
    if api is not None:
        return _run_ensemble(api, models, species, p, model_end, model_interval) + ("simulate_ensemble",)
    return _run_members(models, species, p, model_end, model_interval) + ("simulate",)


def predict(candidate_set, observation_batch, raw_parameters=None, info=None):
    """The prediction set (the output's `data`) for one tick. Raises PredictError on bad input.
    info, a dict, if given, receives "simulation": the sim-core function that ran the members."""
    p = parameters(raw_parameters)
    window_end, unit, series, data_variables = window_of(observation_batch)
    mapping = p["variables"] or {v: v for v in data_variables}
    models = load_models(candidate_set)

    # Output times in the data's unit: window_end, window_end + interval, ... up to the horizon.
    n = int(math.floor(p["horizon"] / p["output_interval"] * (1 + _TIME_TOL)))
    times = [window_end + j * p["output_interval"] for j in range(n + 1)]
    scale = p["time_scale"]  # model time units per data time unit
    axis, values, members, simulation = _run(models, list(mapping.values()), p, times[-1] * scale,
                                             p["output_interval"] * scale)
    if info is not None:
        info["simulation"] = simulation
    # Index of each output time on the simulator's grid (which starts at 0).
    index = []
    for t in times:
        k = int(round(t * scale / (p["output_interval"] * scale)))
        if k >= len(axis) or abs(axis[k] - t * scale) > _TIME_TOL * max(1.0, abs(t * scale)):
            raise PredictError("output time %g is not on the simulation grid; make the window's end "
                               "a multiple of output_interval" % t)
        index.append(k)

    rows, listed = [], []
    for draw, ((candidate, _), member) in enumerate(zip(models, members)):
        ok = member["ran"] and member["finite"] and member["admissible"]
        listed.append({"draw": draw, "id": candidate["id"], "ran": member["ran"],
                       "finite": member["finite"], "admissible": member["admissible"],
                       "error": member["error"], "used": ok,
                       **{k: v for k, v in candidate.items() if k.startswith("x-")}})
        if not ok:
            continue
        for variable, species in mapping.items():
            column = values[species][draw]
            for t, k in zip(times, index):
                rows.append({"series_id": series, "variable_id": variable, "time": t,
                             "prediction_kind": PREDICTION_KIND, "value": float(column[k]),
                             "draw": draw, "x-candidate": candidate["id"]})
    return {"issued_at": window_end, "time_unit": unit, "predictions": rows,
            "x-members": listed, "x-engine": p["engine"]}
