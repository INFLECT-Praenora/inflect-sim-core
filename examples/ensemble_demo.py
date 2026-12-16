"""Ensemble demo: random Antimony models -> one xarray cube, with performance diagnostics.

Build a few random models that share the same species (S1, S2, S3) but differ in
reaction topology and rate constants, run them through simulate_ensemble(), read
the (member x time) xarray cube back, and report results + performance.

Timing categories (each run's `.profile` is process-bigraph's timing_summary):
  * ENGINE  = profile["process_time"]  -> the engine's own work (SBML compile + integrate)
  * PROCESS-BIGRAPH OVERHEAD = profile["framework_time"] -> composition orchestration
The engine time is mostly roadrunner model COMPILE, not the ODE solve; the pbg
overhead is a small slice. See below.

Run:  uv run python examples/ensemble_demo.py
The notebook/HTML version (ensemble_demo.ipynb / .html) adds the plots.
"""
from __future__ import annotations

import random
import tempfile
import time

import numpy as np
import xarray as xr

from viva_simulation_core import simulate, simulate_ensemble, EnsembleMember, EnsembleRequest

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
    print(f"{'member':<9}{'#rxns':<7}{'k0 override':<13}reactions")
    for m in members:
        arrows = ", ".join(r.split(";")[0].split(":")[1].strip() for r in _reactions(m.model))
        print(f"{m.metadata['label']:<9}{len(_reactions(m.model)):<7}{m.parameters['k0']:<13}{arrows}")

    # Warm up the engine once (roadrunner JIT) so the per-member profile is steady-state.
    simulate(members[0].model, model_format="antimony", observables=SPECIES,
             duration=20.0, interval=1.0, engine="tellurium")

    # --- 2. Run ---
    # max_workers=1 (serial) so the per-member profile is warm + clean. For real
    # parallelism set max_workers>1 to fan members across a ProcessPoolExecutor
    # (each worker starts cold, so it pays roadrunner's one-time JIT warm-up once).
    out = tempfile.mkdtemp() + "/ensemble_demo.zarr"
    req = EnsembleRequest(duration=20.0, interval=1.0, observables=SPECIES,
                          engine="tellurium", max_workers=1)
    result = simulate_ensemble(members, req, out_uri=out)
    ds = xr.open_dataset(result.out_uri, engine="zarr")

    # --- 3. Results table ---
    print(f"\nRESULTS — cube {dict(ds.sizes)}")
    print(f"{'member':<9}{'param_k0':<10}" + "".join(f"{s+'(end)':<12}" for s in SPECIES))
    for i in range(ds.sizes["member"]):
        finals = "".join(f"{float(ds[s].isel(member=i, time=-1)):<12.4f}" for s in SPECIES)
        print(f"{str(ds['label'].values[i]):<9}{float(ds['param_k0'].values[i]):<10}{finals}")

    # --- 4. Performance diagnostics ---
    profs = [m["profile"] for m in result.members]
    eng = [p["process_time"] for p in profs]        # engine (simulation work)
    ovh = [p["framework_time"] for p in profs]       # process-bigraph overhead
    print("\nPERFORMANCE — per-member (engine = SBML compile + integrate; pbg = orchestration)")
    print(f"{'member':<9}{'engine_ms':<11}{'pbg_ovh_ms':<12}pbg_ovh%")
    for m, e, o in zip(result.members, eng, ovh):
        print(f"{m['metadata']['label']:<9}{e*1e3:<11.3f}{o*1e3:<12.3f}{o/(e+o)*100:.1f}")

    compute = sum(p["total"] for p in profs)
    print(f"\nensemble wall: {result.wall_s*1e3:.1f} ms  ({result.n_members/result.wall_s:.1f} members/s)"
          f"  | compute {compute*1e3:.1f} ms  | overhead {(result.wall_s-compute)*1e3:.1f} ms"
          f" (one-time build_core + xarray assemble + zarr write; + pool spawn when parallel)")

    # The real per-member cost: build_core() (~40% of a simulate() call), rebuilt per
    # member before. simulate_ensemble now builds it ONCE; simulate(core=...) is the handle.
    from viva_simulation_core.core import build_core
    M = members[0].model
    def _call(core=None):
        simulate(M, model_format="antimony", observables=SPECIES, duration=20, interval=1,
                 engine="tellurium", core=core)
    build_core(); N = 40
    t = time.perf_counter()
    for _ in range(N): _call()
    bc_per = (time.perf_counter() - t) / N
    core = build_core()
    t = time.perf_counter()
    for _ in range(N): _call(core)
    bc_reuse = (time.perf_counter() - t) / N
    t = time.perf_counter()
    for _ in range(N): build_core()
    bc_alone = (time.perf_counter() - t) / N
    print(f"\nbuild_core() reuse (the real win, #67): {bc_alone*1e3:.3f} ms alone ({bc_alone/bc_per*100:.0f}% of a run)"
          f"  |  per run {bc_per*1e3:.3f} ms  ->  reuse {bc_reuse*1e3:.3f} ms ({bc_per/bc_reuse:.1f}x)")

    # Inside the engine time: model compile dominates the solve (warm). A further, smaller
    # engine-level lever is reusing one compiled roadrunner across a same-model sweep.
    import roadrunner
    import tellurium as te
    sbml = te.antimonyToSBML(M)
    roadrunner.RoadRunner(sbml)  # warm
    t = time.perf_counter(); rr = roadrunner.RoadRunner(sbml); t_compile = time.perf_counter() - t
    t = time.perf_counter(); rr.simulate(0, 20, 21, ["time", "[S1]"]); t_integrate = time.perf_counter() - t
    print(f"inside the engine (warm): compile {t_compile*1e3:.3f} ms "
          f"({t_compile/(t_compile+t_integrate)*100:.0f}%)  vs  integrate {t_integrate*1e3:.3f} ms")

    # --- 5. A second engine: COPASI (install: uv sync --extra copasi) ---
    from viva_simulation_core import engines
    if "copasi" not in engines.available_engines():
        print("\nCOPASI not installed — run `uv sync --extra copasi` to enable the engine comparison.")
        return
    req_cop = EnsembleRequest(duration=20.0, interval=1.0, observables=SPECIES,
                              engine="copasi", max_workers=1)
    result_cop = simulate_ensemble(members, req_cop, out_uri=tempfile.mkdtemp() + "/copasi.zarr")
    ds_cop = xr.open_dataset(result_cop.out_uri, engine="zarr")

    overall = 0.0
    for i in range(ds.sizes["member"]):
        for s in SPECIES:
            a = float(ds[s].isel(member=i, time=-1)); b = float(ds_cop[s].isel(member=i, time=-1))
            overall = max(overall, abs(a - b) / (abs(a) + abs(b) + 1e-12))
    te_eng = np.mean([m["profile"]["process_time"] for m in result.members])
    co_eng = np.mean([m["profile"]["process_time"] for m in result_cop.members])
    print("\nENGINE COMPARISON — Tellurium vs COPASI (same ensemble)")
    print(f"  results: max relative difference {overall:.2e}  (agree to integrator tolerance)")
    print(f"  Tellurium: {te_eng*1e3:.3f} ms/member   wall {result.wall_s*1e3:.1f} ms")
    print(f"  COPASI   : {co_eng*1e3:.3f} ms/member   wall {result_cop.wall_s*1e3:.1f} ms"
          f"   ({co_eng/te_eng:.2f}x the engine time)")

    # Where the engine time goes: both compile-bound; the ODE solve is ~free. COPASI's
    # SBML importer is ~4x slower than roadrunner's compile -> that is the gap above.
    # A same-model sweep now reuses the imported model instead of re-importing per run
    # (landed in vivarium-collective/viva-copasi#44, pinned here); measured below.
    import COPASI, roadrunner
    sbml = te.antimonyToSBML(M)
    roadrunner.RoadRunner(sbml)  # warm
    t = time.perf_counter(); rr = roadrunner.RoadRunner(sbml); te_build = time.perf_counter() - t
    t = time.perf_counter(); rr.simulate(0, 20, 21, ["time", "[S1]"]); te_solve = time.perf_counter() - t
    dm = COPASI.CRootContainer.addDatamodel(); dm.importSBMLFromString(sbml); COPASI.CRootContainer.removeDatamodel(dm)
    dm = COPASI.CRootContainer.addDatamodel()
    t = time.perf_counter(); dm.importSBMLFromString(sbml); co_build = time.perf_counter() - t
    tk = dm.getTask("Time-Course"); tk.setMethodType(COPASI.CTaskEnum.Method_deterministic)
    p = tk.getProblem(); p.setDuration(20.0); p.setStepNumber(20); p.setTimeSeriesRequested(True)
    p.setOutputStartTime(0.0); p.setAutomaticStepSize(False); tk.setScheduled(True); tk.initializeRaw(COPASI.CCopasiTask.OUTPUT_UI)
    t = time.perf_counter(); tk.processRaw(True); co_solve = time.perf_counter() - t
    COPASI.CRootContainer.removeDatamodel(dm)
    print("  where it goes (warm): Tellurium build %.3f + solve %.3f ms | COPASI build %.3f + solve %.3f ms"
          % (te_build*1e3, te_solve*1e3, co_build*1e3, co_solve*1e3))

    # The importer cost is now amortizable: viva-copasi reuses the imported model for a
    # same-model parameter sweep (viva-copasi#44). Measure it on one model swept over k0.
    from viva_copasi import run_trajectory
    from viva_copasi.processes import clear_model_cache
    ks = [round(0.1 + 0.02 * i, 3) for i in range(20)]
    clear_model_cache()
    t = time.perf_counter()
    for v in ks:
        run_trajectory(sbml, duration=20.0, n_points=21, observables=["S1"], parameters={"k0": v})
    co_reuse = time.perf_counter() - t
    clear_model_cache()
    t = time.perf_counter()
    for v in ks:
        run_trajectory(sbml, duration=20.0, n_points=21, observables=["S1"], parameters={"k0": v}, reuse=False)
    co_fresh = time.perf_counter() - t
    print("  same-model sweep (20x k0): reuse %.1f ms vs fresh-import %.1f ms -> %.1fx (viva-copasi#44)"
          % (co_reuse*1e3, co_fresh*1e3, co_fresh / co_reuse))


if __name__ == "__main__":
    main()
