"""simulate(core=...) lets a caller reuse a prebuilt process-bigraph core across
runs (the ensemble builds it once instead of per member). Reusing a core across
different models must give the same results as a fresh core — no state leak."""
from viva_simulation_core import simulate, SimulationRequest
from viva_simulation_core.core import build_core

M1 = """model a
  S1 = 10
  k1 = 0.3
  J1: S1 -> ; k1*S1
end"""
M2 = """model b
  S1 = 5
  k1 = 0.1
  J1: S1 -> ; k1*S1
end"""


def _req():
    return SimulationRequest(duration=10, interval=1, observables=["S1"],
                             engine="tellurium", model_format="antimony")


def test_shared_core_matches_fresh_core():
    fresh = simulate(M1, _req()).results["S1"][-1]
    shared = simulate(M1, _req(), core=build_core()).results["S1"][-1]
    assert abs(shared - fresh) < 1e-9


def test_reusing_one_core_across_models_is_independent():
    core = build_core()
    a = simulate(M1, _req(), core=core).results["S1"][-1]
    b = simulate(M2, _req(), core=core).results["S1"][-1]
    # M1: 10*e^-3 ~= 0.4979 ; M2: 5*e^-1 ~= 1.8394 — each correct, no cross-run leak
    assert abs(a - 0.497870) < 1e-3
    assert abs(b - 1.839397) < 1e-3
    # and running M1 again on the same core still gives M1's answer
    a2 = simulate(M1, _req(), core=core).results["S1"][-1]
    assert abs(a2 - a) < 1e-9


def test_ensemble_serial_builds_core_once_and_stays_correct():
    from viva_simulation_core import simulate_ensemble, EnsembleMember, EnsembleRequest
    import tempfile

    members = [EnsembleMember(model=M1, model_format="antimony",
                              parameters={"k1": k}, metadata={"label": f"m{i}"})
               for i, k in enumerate((0.1, 0.3, 0.5))]
    req = EnsembleRequest(duration=10, interval=1, observables=["S1"],
                          engine="tellurium", max_workers=1)
    out = simulate_ensemble(members, req, out_uri=tempfile.mkdtemp() + "/e.zarr")
    assert out.n_members == 3 and all(m["ran"] and m["finite"] for m in out.members)
    import xarray as xr
    ds = xr.open_dataset(out.out_uri, engine="zarr")
    # faster decay (bigger k1) leaves less S1
    finals = [float(ds["S1"].isel(member=i, time=-1)) for i in range(3)]
    assert finals[0] > finals[1] > finals[2]
