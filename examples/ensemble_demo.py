"""Ensemble demo: random Antimony models -> one xarray cube, with run profiling.

Build a few random models that share the same species (S1, S2, S3) but differ in
reaction topology and rate constants, run them through simulate_ensemble(), read
the (member x time) xarray cube back, and report results + process-bigraph's
per-member timing profile (every run executes inside a Composite).

Run:  uv run python examples/ensemble_demo.py
The ProcessPoolExecutor uses spawn, so the run is guarded by __main__.
The notebook/HTML version (ensemble_demo.ipynb / .html) adds the plots.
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


def _reactions(model: str) -> list[str]:
    return [ln.strip() for ln in model.splitlines() if ln.strip().startswith("J")]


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

    # --- 1. Input: the models (shared species, varied reactions + params) ---
    print(f"INPUT — shared species {SPECIES}; each model varies reactions + rates\n")
    print("example model (member 0):\n" + members[0].model)
    print(f"\n{'member':<9}{'#rxns':<7}{'k0 override':<13}reactions")
    for m in members:
        rxns = _reactions(m.model)
        arrows = ", ".join(r.split(";")[0].split(":")[1].strip() for r in rxns)
        print(f"{m.metadata['label']:<9}{len(rxns):<7}{m.parameters['k0']:<13}{arrows}")

    # --- 2. Run ---
    out = tempfile.mkdtemp() + "/ensemble_demo.zarr"
    req = EnsembleRequest(duration=20.0, interval=1.0, observables=SPECIES, engine="tellurium")
    result = simulate_ensemble(members, req, out_uri=out)
    ds = xr.open_dataset(result.out_uri, engine="zarr")

    # --- 3. Results table (final value per observable per member) ---
    print(f"\nRESULTS — cube {dict(ds.sizes)}")
    print(f"{'member':<9}{'param_k0':<10}" + "".join(f"{s+'(end)':<12}" for s in SPECIES))
    for i in range(ds.sizes["member"]):
        finals = "".join(f"{float(ds[s].isel(member=i, time=-1)):<12.4f}" for s in SPECIES)
        print(f"{str(ds['label'].values[i]):<9}{float(ds['param_k0'].values[i]):<10}{finals}")

    # --- 4. Runtime & performance (per-member process-bigraph profile) ---
    print(f"\nPERFORMANCE — {result.n_members} members in {result.wall_s:.4f} s "
          f"({result.n_members / result.wall_s:.1f} members/s)")
    print(f"{'member':<9}{'wall_s':<10}{'process_s':<11}{'framework_s':<13}in-proc%")
    for m in result.members:
        p = m["profile"]
        print(f"{m['metadata']['label']:<9}{m['wall_s']:<10.4f}{p['process_time']:<11.4f}"
              f"{p['framework_time']:<13.4f}{p['fraction_in_processes'] * 100:5.0f}%")


if __name__ == "__main__":
    main()
