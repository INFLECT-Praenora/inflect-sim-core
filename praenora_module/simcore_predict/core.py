"""The predict step's work, without the runtime: candidates + observations in, a prediction set out.

Everything here is plain Python over plain dicts (the `data` of the runtime's messages), so it can
be tested without praenora.sdk. module.py is the thin class the runtime calls.

Message layout (PROVISIONAL, pending the team's contract):
  in   pmp.candidate-set@0.1.0: candidates[] {id, model {href, sha256}, parameters, status, origin, x-...};
       href: a local path (relative to the model_root parameter), a file:// URI or a data: URI
       pmp.observation-batch@0.1.0: window {start, end}, time_unit, observations[] {series_id, variable_id, ...}
  out  pmp.prediction-set@0.1.0: issued_at (= the window's end), time_unit, and one row per member,
       variable and output time: {series_id, variable_id, time, prediction_kind "state",
       value, draw (the member's position), x-candidate (its id)}. Members whose run failed sim-core's
       checks give no rows; every member, failed or not, is listed in the top-level x-members with
       its flags, error and x- fields, so UQ can see what was left out.
       By default the forecasts go to UQ by reference: the whole ensemble is kept as a zarr zip store
       (<output_dir>/<series>-issued-<time>.zarr.zip, output_dir "simcore-forecast-out" by default,
       byte-identical for identical runs) and the message carries x-ensemble {href, sha256, format
       "zarr-zip", variables, time_scale, members}, with no rows (rows: "none"). rows: "all" adds the
       rows; output_dir: null (with rows: "all") keeps no store.
"""

import base64
import binascii
import hashlib
import math
import os
import re
import tempfile
import zipfile
from urllib.parse import unquote, unquote_to_bytes, urlparse

PREDICTION_KIND = "state"
DEFAULTS = {"horizon": 10.0, "output_interval": 1.0, "engine": "tellurium", "variables": None,
            "model_root": ".", "time_scale": 1.0, "output_dir": "simcore-forecast-out", "rows": "none"}
ROWS = ("all", "none")
# Relative tolerance when matching the simulator's time grid to the requested output times.
_TIME_TOL = 1e-9


class PredictError(ValueError):
    """A request the step cannot serve (bad parameters or messages, a missing or altered model file).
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
    if not isinstance(p["model_root"], str):
        raise PredictError("model_root must be a string")
    if p["output_dir"] is not None and not (isinstance(p["output_dir"], str) and p["output_dir"]):
        raise PredictError("output_dir must be a non-empty string, or null to keep no store")
    if p["rows"] not in ROWS:
        raise PredictError("rows must be one of %s" % ", ".join(ROWS))
    if p["rows"] == "none" and p["output_dir"] is None:
        raise PredictError("output_dir: null needs rows: all, or the step would return no forecasts")
    v = p["variables"]
    if v is not None and not (isinstance(v, dict) and v and
                              all(isinstance(a, str) and isinstance(b, str) for a, b in v.items())):
        raise PredictError("variables must map variable ids to model species ids")
    return p


def resolve_href(href, model_root):
    """The local path of a model: an absolute path, a file:// URI, or a path relative to model_root."""
    if not isinstance(href, str) or not href:
        raise PredictError("a candidate's model.href must be a non-empty string")
    url = urlparse(href)
    if url.scheme == "file":
        return unquote(url.path)
    if url.scheme and len(url.scheme) > 1:  # one letter is a Windows drive
        raise PredictError("model.href %r: only local paths and file:// URIs are supported" % href)
    return href if os.path.isabs(href) else os.path.join(model_root, href)


def read_model(href, model_root):
    """(bytes, label) of a model. href is a local path or file:// URI (see resolve_href), or an RFC 2397
    data: URI carrying the model in the message itself, base64 (data:...;base64,<text>) or
    percent-encoded. A data: URI makes a candidate set self-contained: the test vectors use one,
    because the contract checks run in a working directory the module cannot know."""
    if isinstance(href, str) and href[:5].lower() == "data:":
        header, sep, payload = href[5:].partition(",")
        if not sep:
            raise PredictError("model.href: a data: URI needs a comma before its data")
        if header.lower().endswith(";base64"):
            try:
                return base64.b64decode(payload, validate=True), "the data: URI"
            except (binascii.Error, ValueError):
                raise PredictError("model.href: the data: URI is not valid base64")
        return unquote_to_bytes(payload), "the data: URI"
    path = resolve_href(href, model_root)
    try:
        with open(path, "rb") as f:
            return f.read(), path
    except OSError as e:
        raise PredictError("cannot read %s (%s)" % (path, e.strerror))


def load_models(candidate_set, model_root):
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
            data, label = read_model(c["model"].get("href"), model_root)
        except PredictError as e:
            raise PredictError("candidate %s: %s" % (c["id"], e))
        if hashlib.sha256(data).hexdigest() != c["model"].get("sha256"):
            raise PredictError("candidate %s: %s does not match its sha256" % (c["id"], label))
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


def _run(models, species, p, model_end, model_interval):
    """Run the members with sim-core; returns (the ensemble as an xarray.Dataset, member summaries).

    simulate_ensemble writes its result as a zarr store (out_uri is required); it goes to a temporary
    directory and is read back into memory. When the step keeps the store (output_dir), keep_store()
    writes it again as a single repeatable file."""
    import xarray as xr
    from viva_simulation_core.ensemble import EnsembleMember, EnsembleRequest, simulate_ensemble

    members = [EnsembleMember(model=text, model_format="antimony",
                              parameters=dict(c.get("parameters") or {}))
               for c, text in models]
    request = EnsembleRequest(duration=model_end, interval=model_interval, observables=list(species),
                              engine=p["engine"], max_workers=1)  # one process: safe in the runtime
    with tempfile.TemporaryDirectory(prefix="simcore-predict-") as tmp:
        result = simulate_ensemble(members, request, out_uri=os.path.join(tmp, "ensemble.zarr"))
        ds = xr.open_zarr(os.path.join(tmp, "ensemble.zarr")).load()
    return ds, result.members


def _zip_deterministic(src, dst):
    """Packs the store directory src into the zip file dst, byte-identical for identical content:
    entries sorted, stored uncompressed (zarr's chunks are compressed already), and every entry with
    the same fixed time, permissions and creating system."""
    files = sorted(os.path.relpath(os.path.join(d, f), src).replace(os.sep, "/")
                   for d, _, names in os.walk(src) for f in names)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED) as z:
        for rel in files:
            info = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3              # the same on every platform
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_STORED
            with open(os.path.join(src, rel), "rb") as f:
                z.writestr(info, f.read())


def keep_store(ds, output_dir, name):
    """Writes the ensemble dataset to output_dir/name as a zarr zip store and returns (href, sha256).

    The store must be byte-identical for identical runs (the runtime's determinism check compares the
    message, which carries the sha256), so the attributes that vary from run to run are dropped:
    sim-core's created_at (the clock time of the run)."""
    ds = ds.copy()
    ds.attrs = {k: v for k, v in ds.attrs.items() if k != "created_at"}
    for v in ds.variables.values():
        v.encoding = {}  # write with xarray's defaults, not the temporary store's
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as e:
        raise PredictError("cannot create output_dir %s (%s)" % (output_dir, e.strerror))
    href = os.path.join(output_dir, name)
    with tempfile.TemporaryDirectory(prefix="simcore-predict-") as tmp:
        store = os.path.join(tmp, "ensemble.zarr")
        ds.to_zarr(store, mode="w", consolidated=True)
        part = href + ".part"  # complete before it appears under its name
        _zip_deterministic(store, part)
        os.replace(part, href)
    with open(href, "rb") as f:
        return href, hashlib.sha256(f.read()).hexdigest()


def store_name(series, issued_at):
    """The file name of a tick's store: <series>-issued-<time>.zarr.zip, safe on every platform."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", series)
    return "%s-issued-%s.zarr.zip" % (safe, format(issued_at, "g"))


def predict(candidate_set, observation_batch, raw_parameters=None):
    """The prediction set (the output's `data`) for one tick. Raises PredictError on bad input."""
    p = parameters(raw_parameters)
    window_end, unit, series, data_variables = window_of(observation_batch)
    mapping = p["variables"] or {v: v for v in data_variables}
    models = load_models(candidate_set, p["model_root"])

    # Output times in the data's unit: window_end, window_end + interval, ... up to the horizon.
    n = int(math.floor(p["horizon"] / p["output_interval"] * (1 + _TIME_TOL)))
    times = [window_end + j * p["output_interval"] for j in range(n + 1)]
    scale = p["time_scale"]  # model time units per data time unit
    ds, members = _run(models, list(mapping.values()), p, times[-1] * scale, p["output_interval"] * scale)
    axis = ds["time"].values
    values = {s: ds[s].values for s in mapping.values()}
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
        if not ok or p["rows"] == "none":
            continue
        for variable, species in mapping.items():
            column = values[species][draw]
            for t, k in zip(times, index):
                rows.append({"series_id": series, "variable_id": variable, "time": t,
                             "prediction_kind": PREDICTION_KIND, "value": float(column[k]),
                             "draw": draw, "x-candidate": candidate["id"]})
    out = {"issued_at": window_end, "time_unit": unit, "predictions": rows,
           "x-members": listed, "x-engine": p["engine"]}
    if p["output_dir"] is not None:
        href, digest = keep_store(ds, p["output_dir"], store_name(series, window_end))
        out["x-ensemble"] = {
            "href": href, "sha256": digest, "format": "zarr-zip",
            # The store holds every member (failed ones as NaN, with their ran/finite/admissible
            # flags) over the whole run, from model time 0 to the horizon's end.
            "variables": dict(mapping), "time_scale": scale, "members": len(members),
        }
    return out
