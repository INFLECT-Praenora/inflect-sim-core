"""Ensemble demo: random Antimony models -> one xarray cube, with run profiling.

Build a few random models that share the same species (S1, S2, S3) but differ in
reaction topology and rate constants, run them through simulate_ensemble(), read
the (member x time) xarray cube back, and print process-bigraph's per-member timing
profile (every run executes inside a Composite, so each carries a profile).

Run:  uv run python examples/ensemble_demo.py
The ProcessPoolExecutor uses spawn, so the run is guarded by __main__.
"""
from __future__ import annotations

import random
import tempfile

import numpy as np
import xarray as xr

from viva_simulation_core import simulate_ensemble, EnsembleMember, EnsembleRequest

SPECIES = ["S1", "S2", "S3"]
EDGES = [("S1", "S2"), ("S2", "S3"), ("S3", "S1"), ("S1", "S3"), ("S2", "S1")]


def random_model(rng: random.Random) -> str:
    inits = {s: round(rng.uniform(2.0, 10.0), 2) for s in SPECIES}
    extra = rng.sample([e for e in EDGES if e != ("S1", "S2")], k=rng.randint(1, 2))
    edges = [("S1", "S2")] + extra
    lines = ["model rnd"] + [f"  {s} = {inits[s]}" for s in SPECIES]
    rxns = []
    for j, (a, b) in enumerate(edges):
        lines.append(f"  k{j} = {round(rng.uniform(0.05, 0.6), 3)}")
        rxns.append(f"  J{j}: {a} -> {b}; k{j}*{a}")
    return "\n".join(lines + rxns + ["end"])


def main() -> None:
    rng = random.Random(7)
    members = [
        EnsembleMember(
            model=random_model(rng), model_format="antimony",
            parameters={"k0": round(rng.uniform(0.1, 0.5), 3)},
            metadata={"label": f"model-{i}"},
        )
        for i in range(5)
    ]
    print("example input model (member 0):\n" + members[0].model)

    out = tempfile.mkdtemp() + "/ensemble_demo.zarr"
    req = EnsembleRequest(duration=20.0, interval=1.0, observables=SPECIES,
                          engine="tellurium")   # parallel: default pool (this __main__ guard makes it safe)
    result = simulate_ensemble(members, req, out_uri=out)

    ds = xr.open_dataset(result.out_uri, engine="zarr")
    print("\ncube:", dict(ds.sizes), "observables:", result.observables)
    print("S1 final / member:", np.round(ds["S1"].isel(time=-1).values, 3))
    print("param_k0 / member:", ds["param_k0"].values)

    print("\nper-member process-bigraph profile:")
    print("  member   total(s)  process(s)  framework(s)")
    for m in result.members:
        p = m["profile"]
        print("  %-7s %8.4f  %9.4f  %11.4f" % (
            m["metadata"]["label"], p["total"], p["process_time"], p["framework_time"]))


if __name__ == "__main__":
    main()
