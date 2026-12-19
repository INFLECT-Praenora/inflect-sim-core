"""Batch ensemble API: run many members through ``simulate()``, assemble one UQ cube.

``simulate_ensemble(members, request, out_uri=...)`` runs each member (serially in
this version) and assembles a single ``(member x time)`` cube: one data variable per
observable, ``param_<name>`` / metadata coords per member, and ``ran`` / ``finite`` /
``admissible`` flags. A member that fails is recorded (NaN data, ``ran=False``), not
fatal. With ``out_uri`` the cube is written to that zarr store; with ``out_uri=None``
nothing is written and the in-memory ``xarray.Dataset`` is returned on
``EnsembleResult.dataset`` (for a caller allowed no file I/O).

Everything the worker needs (``EnsembleMember``, ``EnsembleRequest``, ``_run_member``)
is module-level so a process pool can pickle it. No engine is imported here;
``simulate()`` loads engines lazily.
"""
from __future__ import annotations

import json
import math
import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import numpy as np


@dataclass
class EnsembleMember:
    model: str
    model_format: str = "antimony"
    parameters: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)


@dataclass
class EnsembleRequest:
    duration: float = 3600.0
    interval: float = 60.0
    observables: list[str] | None = None
    engine: str = "tellurium"
    verify: tuple[str, ...] = ("ran", "finite", "admissible")
    bounds: dict | None = None
    max_workers: int | None = None

    def __post_init__(self):
        def positive(x):
            return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0
        if not positive(self.duration):
            raise ValueError(f"duration must be a positive number, got {self.duration!r}")
        if not positive(self.interval):
            raise ValueError(f"interval must be a positive number, got {self.interval!r}")


@dataclass
class EnsembleResult:
    out_uri: str | None
    n_members: int
    observables: list[str]
    dims: dict
    members: list[dict]
    wall_s: float
    provenance: dict = field(default_factory=dict)
    # In-memory mode (out_uri=None): the assembled (member x time) xarray.Dataset,
    # instead of a zarr on disk. None when a zarr was written. Excluded from
    # equality/repr so the dataclass stays comparable and its repr stays small.
    dataset: Any = field(default=None, compare=False, repr=False)

    def as_dict(self) -> dict:
        """JSON-serializable view (plain dict/list/str/float/bool/int only)."""
        return _jsonable({
            "out_uri": self.out_uri, "n_members": self.n_members,
            "observables": self.observables, "dims": self.dims,
            "members": self.members, "wall_s": self.wall_s,
            "provenance": self.provenance,
        })


def _jsonable(x: Any) -> Any:
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        f = float(x)
        return f if math.isfinite(f) else None
    if x is None or isinstance(x, str):
        return x
    return str(x)


def _run_member(member: EnsembleMember, req: EnsembleRequest, core=None) -> dict:
    """Run one member through ``simulate()``. Picklable in/out; never raises on a bad model.
    ``core`` is an optional prebuilt process-bigraph core to reuse across members (the
    serial path builds it once instead of per member — ``build_core()`` is ~40% of a run)."""
    from .contract import SimulationRequest, simulate

    t0 = time.perf_counter()
    try:
        sreq = SimulationRequest(
            duration=req.duration, interval=req.interval,
            observables=list(req.observables) if req.observables is not None else None,
            engine=req.engine, verify=tuple(req.verify), bounds=req.bounds,
            parameters=dict(member.parameters),
            model_format=member.model_format,
        )
        out = simulate(member.model, sreq, core=core)
        v = out.verification
        row = {"results": {k: list(map(float, vals)) for k, vals in out.results.items()},
               "wall_s": float(out.wall_s),
               "verification": v.as_dict() if hasattr(v, "as_dict") else dict(v),
               "profile": getattr(out, "profile", None),   # process-bigraph timing of this member's composite run
               "error": None}
    except Exception as e:  # a failing member must never abort the ensemble
        return {"results": None, "wall_s": time.perf_counter() - t0,
                "verification": {"ran": False, "finite": False, "admissible": None},
                "profile": None,
                "error": f"{type(e).__name__}: {e}"}
    return row


_RESERVED = ("time", "member", "ran", "finite", "admissible")


def _check_metadata_keys(members: list[EnsembleMember], observables) -> None:
    reserved = set(_RESERVED) | set(observables or [])
    for i, m in enumerate(members):
        for k in m.metadata:
            if k in reserved:
                raise ValueError(
                    f"member {i} metadata key {k!r} collides with a reserved "
                    f"coordinate/variable name; rename it")


def _adm_ok(adm: Any) -> bool:
    if adm is None:
        return True
    if isinstance(adm, dict):
        return all(bool(x) for x in adm.values())
    return bool(adm)


def _assemble_dataset(members: list[EnsembleMember], rows: list[dict], req: EnsembleRequest):
    import xarray as xr

    n = len(members)
    first = next((r for r in rows if r.get("results")), None)
    if req.observables is not None:
        obs = list(req.observables)
    elif first is not None:
        obs = [k for k in first["results"] if k != "time"]
    else:
        obs = []
    if first is not None and "time" in first["results"]:
        time_axis = np.asarray(first["results"]["time"], dtype=float)
    else:
        steps = int(round(req.duration / req.interval)) + 1
        time_axis = np.arange(steps, dtype=float) * req.interval
    T = len(time_axis)
    _check_metadata_keys(members, obs)

    data = {o: np.full((n, T), np.nan) for o in obs}
    finite = np.zeros(n, dtype=bool)
    ran = np.zeros(n, dtype=bool)
    admissible = np.zeros(n, dtype=bool)
    for i, r in enumerate(rows):
        res = r.get("results")
        v = r.get("verification") or {}
        ran[i] = bool(res) and bool(v.get("ran", True))
        admissible[i] = ran[i] and _adm_ok(v.get("admissible"))
        if not res:
            continue
        ok = True
        for o in obs:
            if o not in res:
                ok = False  # a member with a hole in the cube must not pass the finite gate
                continue
            a = np.asarray(res[o], dtype=float)
            if not np.isfinite(a).all():
                ok = False
                a = np.where(np.isfinite(a), a, np.nan)
            m = min(T, len(a))
            data[o][i, :m] = a[:m]
        finite[i] = ok

    coords: dict[str, Any] = {"time": time_axis, "member": np.arange(n)}
    pkeys = sorted({k for m in members for k in m.parameters})
    for k in pkeys:
        coords[f"param_{k}"] = ("member", np.array(
            [float(m.parameters.get(k, np.nan)) for m in members], dtype=float))
    mkeys = sorted({k for m in members for k in m.metadata})
    for k in mkeys:
        coords[k] = ("member", np.array(
            [str(m.metadata.get(k, "")) for m in members], dtype=object))
    coords["ran"] = ("member", ran)
    coords["finite"] = ("member", finite)
    coords["admissible"] = ("member", admissible)

    ds = xr.Dataset({o: (("member", "time"), data[o]) for o in obs}, coords=coords)
    ds.attrs.update({
        "engine": req.engine, "duration": float(req.duration),
        "interval": float(req.interval), "observables": json.dumps(obs),
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    return ds


def _write_zarr(ds, out_uri: str) -> None:
    ds.to_zarr(out_uri, mode="w", consolidated=True)


def simulate_ensemble(members: list, request: EnsembleRequest | None = None, *,
                      out_uri: str | None = None, **kwargs) -> EnsembleResult:
    """Run ``members`` through ``simulate()`` and assemble a ``(member x time)`` UQ cube.

    With ``out_uri`` set, the cube is written to that zarr store and
    ``EnsembleResult.dataset`` is ``None``. With ``out_uri=None`` (in-memory mode),
    nothing is written to disk and the assembled ``xarray.Dataset`` is returned on
    ``EnsembleResult.dataset`` instead -- for a caller that may do no file I/O (e.g. a
    Praenora runtime module). Either way the serial path builds the core once and
    reuses it across members.
    """
    if not members:
        raise ValueError("ensemble needs at least one member")
    req = request if request is not None else EnsembleRequest(**kwargs)
    ms = [m if isinstance(m, EnsembleMember) else EnsembleMember(**m) for m in members]

    _check_metadata_keys(ms, req.observables)  # fail fast, before running anything
    t0 = time.perf_counter()
    workers = (os.cpu_count() or 1) if req.max_workers is None else req.max_workers
    workers = min(workers, len(ms))
    if workers <= 1:  # serial fallback: debuggable, no pool overhead
        from .core import build_core
        shared = build_core()   # build the core ONCE, reuse across members (not per member)
        rows = [_run_member(m, req, core=shared) for m in ms]
    else:
        # Parallel: the core can't cross the process boundary, so each worker builds its
        # own (once per member here; still dwarfed by the pool-spawn cost for small models).
        rows = [None] * len(ms)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_run_member, m, req): i for i, m in enumerate(ms)}
            for fut, i in futs.items():  # placed by member index, not completion order
                rows[i] = fut.result()
    for i, r in enumerate(rows):
        r["index"] = i

    ds = _assemble_dataset(ms, rows, req)
    if out_uri is not None:
        _write_zarr(ds, out_uri)
    obs = [v for v in ds.data_vars]
    summary = [{"index": r["index"], "ran": bool(ds["ran"].values[i]),
                "finite": bool(ds["finite"].values[i]),
                "admissible": bool(ds["admissible"].values[i]),
                "wall_s": r["wall_s"], "error": r["error"],
                "profile": r.get("profile"),   # process-bigraph timing of the member's composite run
                "metadata": dict(ms[i].metadata)} for i, r in enumerate(rows)]
    return EnsembleResult(
        out_uri=out_uri, n_members=len(ms), observables=obs,
        dims={"member": int(ds.sizes["member"]), "time": int(ds.sizes["time"])},
        members=summary, wall_s=time.perf_counter() - t0,
        provenance={"engine": req.engine, "duration": req.duration,
                    "interval": req.interval, "created_at": ds.attrs["created_at"]},
        dataset=ds if out_uri is None else None,
    )
