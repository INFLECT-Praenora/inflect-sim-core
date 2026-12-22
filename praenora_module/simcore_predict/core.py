"""The predict step's work, without the runtime: candidates + observations in, a prediction set out.

Everything here is plain Python over plain dicts (the `data` of the runtime's messages), so it can
be tested without praenora.sdk. module.py is the thin class the runtime calls.

Message layout (PROVISIONAL, pending the team's contract):
  in   pmp.candidate-set@0.1.0: candidates[] {id, model {href, sha256}, parameters, status, origin, x-...};
       href: an RFC 2397 data: URI carrying the member's Antimony text in the message itself (base64
       or percent-encoded, as runtime ADR-0052 defines it); sha256 is the digest of that text.
       Members are not read from files: the runtime's current rules allow a module no file I/O
       (everything it computes from comes through its documents), so a relative path is refused
       (UNSUPPORTED), and any other href is invalid
       pmp.observation-batch@0.1.0: window {start, end}, time_unit, observations[] {series_id, variable_id, ...}
  out  pmp.prediction-set@0.1.0: issued_at (= the window's end), time_unit, and one row per member,
       variable and output time: {series_id, variable_id, time, prediction_kind "state",
       value, draw (the member's position), x-candidate (its id)}. Members whose run failed sim-core's
       checks give no rows; every member, failed or not, is listed in the top-level x-members with
       its flags, error and x- fields, so UQ can see what was left out.
       The message is the whole output: the module writes no files (the runtime records the
       message as the workflow's output) and keeps no state outside its instance.
"""

import base64
import binascii
import hashlib
import math
import re
from urllib.parse import unquote_to_bytes

PREDICTION_KIND = "state"
DEFAULTS = {"horizon": 10.0, "output_interval": 1.0, "engine": "tellurium", "variables": None,
            "time_scale": 1.0, "output_from": "window_end",
            # Solver settings for the tellurium/CVODE integrator, forwarded to sim-core's
            # SimulationRequest. Every default reproduces the previous fixed configuration,
            # so an omitted knob runs exactly as before. They let a stiff member that trips
            # the solver (CVODE CV_TOO_MUCH_WORK between points) be retuned per workflow
            # rather than failing. max_steps None = leave roadrunner's default (20000).
            "rtol": 1e-6, "atol": 1e-10, "max_steps": None, "integrator": "cvode"}
# Where the output times begin. "window_end" (the default) reports only the forecast, from the
# window's end to window end + horizon; "window_start" also reports each member's trajectory over
# the observation window, from the window's start, so the fitted members can be compared with the
# data they were fitted to. issued_at stays the window's end either way.
_OUTPUT_FROM = ("window_end", "window_start")
# Relative tolerance when matching the simulator's time grid to the requested output times.
_TIME_TOL = 1e-9


class PredictError(ValueError):
    """A request the step cannot serve. status names the runtime's status for it (praenora.sdk.Status):
    INVALID_ARGUMENT for bad parameters or messages, DATA_INVALID for a model that does not decode or
    match its sha256, RESOURCE_EXHAUSTED for one beyond MODEL_MAX_BYTES, UNSUPPORTED for a model
    href this module does not read (a file path). module.py raises it as that status."""

    def __init__(self, message, status="INVALID_ARGUMENT"):
        super().__init__(message)
        self.status = status


def parameters(raw):
    """Validated parameters, with defaults. raw: the step's parameters (a dict or None)."""
    p = dict(DEFAULTS)
    for key, value in (raw or {}).items():
        if key not in DEFAULTS:
            raise PredictError("unknown parameter %r" % key)
        p[key] = value
    for key in ("horizon", "output_interval", "time_scale", "rtol", "atol"):
        v = p[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
            raise PredictError("%s must be a positive number" % key)
        p[key] = float(v)
    ms = p["max_steps"]
    if ms is not None and (isinstance(ms, bool) or not isinstance(ms, int) or ms <= 0):
        raise PredictError("max_steps must be a positive integer or null")
    if not isinstance(p["engine"], str) or not p["engine"]:
        raise PredictError("engine must be a non-empty string")
    if not isinstance(p["integrator"], str) or not p["integrator"]:
        raise PredictError("integrator must be a non-empty string")
    v = p["variables"]
    if v is not None and not (isinstance(v, dict) and v and
                              all(isinstance(a, str) and isinstance(b, str) for a, b in v.items())):
        raise PredictError("variables must map variable ids to model species ids")
    if p["output_from"] not in _OUTPUT_FROM:
        raise PredictError("output_from must be one of %s" % ", ".join(map(repr, _OUTPUT_FROM)))
    return p


# The size limit of a model, as praenora.sdk.read_href's default (the simulation service's limit).
MODEL_MAX_BYTES = 64 << 20
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_BASE64 = re.compile(r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$")
_HEX = frozenset("0123456789abcdefABCDEF")


def _shown(href):
    return repr(href if len(href) <= 60 else href[:57] + "...")


def _relative_path(href):
    """Whether href has the form of a relative path of runtime ADR-0052: segments separated by "/",
    none empty, "." or "..", none holding a backslash or U+0000, each at most 255 bytes of UTF-8, no
    ":" in the first, at most 4096 characters."""
    if len(href) > 4096:
        return False
    segments = href.split("/")
    if ":" in segments[0]:
        return False
    return all(seg not in ("", ".", "..") and "\\" not in seg and "\0" not in seg
               and len(seg.encode("utf-8")) <= 255 for seg in segments)


def read_model(href, sha256, max_bytes=MODEL_MAX_BYTES):
    """The bytes of a member's model, checked against sha256, following runtime ADR-0052 and its
    praenora.sdk.read_href for data: URIs.

    href must be an RFC 2397 data: URI ("data:" in lower case, at most 256 bytes of media type and
    parameters, ","). The data is base64 when the last parameter is ";base64" (any case; the
    standard alphabet, padding required, no whitespace), else percent-encoded: "%" and two hex
    digits stand for a byte, every other character for its UTF-8 bytes. A relative path (ADR-0052's
    other form, a file below the work root) is refused with UNSUPPORTED: the module reads no files.
    The checks run in read_href's order: the forms of href and sha256, the data, the size, the
    digest."""
    if not isinstance(href, str) or not isinstance(sha256, str):
        raise PredictError("model.href and model.sha256 must be strings")
    try:
        href.encode("utf-8")
    except UnicodeEncodeError:
        raise PredictError("model.href is not Unicode text")
    is_data = href.startswith("data:")
    if not is_data and _relative_path(href):
        raise PredictError("model.href %s is a file path; this module reads no files, so the model "
                           "must travel in the message as a data: URI" % _shown(href), "UNSUPPORTED")
    if not is_data:
        raise PredictError("model.href %s is neither a data: URI nor a relative path" % _shown(href))
    header, sep, payload = href[5:].partition(",")
    if not sep or len(header.encode("utf-8")) > 256:
        raise PredictError("model.href %s: a data: URI needs at most 256 bytes of media type and "
                           "parameters, then a comma" % _shown(href))
    if not _SHA256.match(sha256):
        raise PredictError("model.sha256 must be 64 lower-case hex digits")
    if header.lower().endswith(";base64"):
        if not _BASE64.match(payload):
            raise PredictError("model.href: the data: URI is not valid base64", "DATA_INVALID")
        data = base64.b64decode(payload)
    else:
        out, i = bytearray(), 0
        while True:
            j = payload.find("%", i)
            if j < 0:
                out += payload[i:].encode("utf-8")
                break
            out += payload[i:j].encode("utf-8")
            digits = payload[j + 1:j + 3]
            if len(digits) != 2 or not set(digits) <= _HEX:
                raise PredictError("model.href: the data: URI has a bad percent escape", "DATA_INVALID")
            out.append(int(digits, 16))
            i = j + 3
        data = bytes(out)
    if len(data) > max_bytes:
        raise PredictError("model.href: the model is larger than %d bytes" % max_bytes,
                           "RESOURCE_EXHAUSTED")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise PredictError("the model does not match its sha256", "DATA_INVALID")
    return data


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
            data = read_model(c["model"].get("href"), c["model"].get("sha256"))
        except PredictError as e:
            raise PredictError("candidate %s: %s" % (c["id"], e), e.status)
        try:
            out.append((c, data.decode("utf-8")))
        except UnicodeDecodeError:
            raise PredictError("candidate %s: the model is not UTF-8 text" % c["id"], "DATA_INVALID")
    return out


def window_of(batch):
    """(window start, window end, time unit, series id, variable ids in order of first appearance).
    The start is None when the batch omits it; it is only needed for output_from='window_start'."""
    if not isinstance(batch, dict):
        raise PredictError("the observation batch is missing")
    window, unit, rows = batch.get("window"), batch.get("time_unit"), batch.get("observations")
    if not isinstance(window, dict) or not isinstance(window.get("end"), (int, float)):
        raise PredictError("the observation batch has no window end")
    if not isinstance(unit, str) or not isinstance(rows, list):
        raise PredictError("the observation batch needs time_unit and observations")
    start = window.get("start")
    if start is not None and (isinstance(start, bool) or not isinstance(start, (int, float))):
        raise PredictError("the observation batch window start must be a number")
    series = sorted({r.get("series_id") for r in rows if isinstance(r, dict)})
    if len(series) != 1:
        raise PredictError("expected observations of exactly one series, got %d" % len(series))
    variables = []
    for r in rows:
        if r.get("variable_id") not in variables:
            variables.append(r.get("variable_id"))
    return (float(start) if start is not None else None), float(window["end"]), unit, series[0], variables


def _nan_grid(n, size):
    import numpy as np
    return np.full((n, size), np.nan)


def _admissible(report):
    """A verification report's admissible entry, read as sim-core's simulate_ensemble reads it."""
    if report is None:
        return True
    if isinstance(report, dict):
        return all(bool(x) for x in report.values())
    return bool(report)


def _run(models, species, p, model_end, model_interval):
    """Runs the members one by one through sim-core's simulate(). Returns (the simulator's time
    axis, {species: member x time values}, [per member: ran, finite, admissible, error]).

    Each member's flags and values are assembled the way sim-core's simulate_ensemble assembles
    them, so a later switch to it gives the same output. simulate_ensemble is not used: it always
    writes its dataset to a zarr store, a file, or memory:// (global mutable state), and the
    runtime's current rules allow a module neither; its sim-core is also newer than the runtime's
    Python environment (praenora-runtime-pyenv 0.1.0, sim-core of 2026-11-24). Members run in this
    process, one after another: the runtime's restricted sandbox allows no fork."""
    import numpy as np
    from viva_simulation_core import SimulationRequest, simulate

    runs = []
    for c, text in models:
        request = SimulationRequest(duration=model_end, interval=model_interval,
                                    observables=list(species), engine=p["engine"],
                                    model_format="antimony",
                                    parameters=dict(c.get("parameters") or {}),
                                    rtol=p["rtol"], atol=p["atol"],
                                    max_steps=p["max_steps"], integrator=p["integrator"])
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


def predict(candidate_set, observation_batch, raw_parameters=None):
    """The prediction set (the output's `data`) for one tick. Raises PredictError on bad input."""
    p = parameters(raw_parameters)
    window_start, window_end, unit, series, data_variables = window_of(observation_batch)
    mapping = p["variables"] or {v: v for v in data_variables}
    models = load_models(candidate_set)

    # Output times in the data's unit, up to window_end + horizon in steps of output_interval.
    # Default (output_from="window_end"): window_end, window_end + interval, ... (the forecast only).
    # output_from="window_start": also the trajectory over the observation window, from its start,
    # so fitted members can be compared with the data. issued_at stays window_end either way.
    n = int(math.floor(p["horizon"] / p["output_interval"] * (1 + _TIME_TOL)))
    first = 0
    if p["output_from"] == "window_start":
        if window_start is None:
            raise PredictError("output_from='window_start' needs the observation batch window start")
        span = (window_end - window_start) / p["output_interval"]
        first = -int(round(span))
        if first > 0 or abs(span + first) > _TIME_TOL * max(1.0, abs(span)):
            raise PredictError("the window's start %g is not a whole number of output_interval steps "
                               "before its end; make window.end - window.start a multiple of "
                               "output_interval" % window_start)
    times = [window_end + j * p["output_interval"] for j in range(first, n + 1)]
    scale = p["time_scale"]  # model time units per data time unit
    axis, values, members = _run(models, list(mapping.values()), p, times[-1] * scale,
                                 p["output_interval"] * scale)
    # Index of each output time on the simulator's grid (which starts at 0).
    index = []
    for t in times:
        k = int(round(t * scale / (p["output_interval"] * scale)))
        if k < 0 or k >= len(axis) or abs(axis[k] - t * scale) > _TIME_TOL * max(1.0, abs(t * scale)):
            raise PredictError("output time %g is not on the simulation grid; make the window's end "
                               "(and, for output_from='window_start', its start) a multiple of "
                               "output_interval" % t)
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
