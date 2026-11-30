"""The simulation-core contract: model in, results + verification out.

Engine-exercising cases run in a subprocess: tellurium (roadrunner) and COPASI are
native extensions that can crash the interpreter when churned in one pytest process,
so — like test_nextflow_underlying — we drive them out-of-process and read JSON back.
The pure verify() logic is tested in-process.
"""
import json
import math
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from viva_simulation_core import engines
from viva_simulation_core.contract import verify, SimulationRequest

ROOT = Path(__file__).resolve().parents[1]
SBML = ROOT / "workspace/investigations/biogears-sbml-sepsis/sources/biogears_sepsis.xml"


def _simulate_subprocess(snippet: str) -> dict:
    """Run `snippet` (which must build `out` via simulate) and return out as JSON."""
    code = textwrap.dedent(f"""
        import json
        from viva_simulation_core import simulate, SimulationRequest
        SBML = {str(SBML)!r}
        {snippet}
        v = out.verification
        print("RESULT" + json.dumps({{
            "engine": out.engine, "n": len(out.results.get("time", [])),
            "obs": [k for k in out.results if k != "time"],
            "passed": v.passed, "ran": v.ran, "finite": v.finite,
            "admissible": v.admissible, "cross_engine": v.cross_engine,
            "notes": v.notes,
        }}))
    """)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=600)
    assert p.returncode == 0, f"subprocess failed: {p.stderr[-800:]}"
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


def test_contract_sbml_model_in_results_and_verification_out():
    out = _simulate_subprocess(
        'out = simulate(SBML, duration=120, interval=60, observables=["MAP","SVR","TI"])')
    assert out["engine"] == "tellurium"
    assert set(["MAP", "SVR", "TI"]).issubset(out["obs"]) and out["n"] >= 2
    assert out["ran"] and out["finite"] and out["passed"]
    assert out["admissible"] == {"MAP": True, "SVR": True, "TI": True}


@pytest.mark.skipif(engines.engine_capability("sbml", "copasi") != "available",
                    reason="copasi engine not installed")
def test_contract_cross_engine_verification():
    out = _simulate_subprocess(
        'out = simulate(SBML, duration=120, interval=60, observables=["MAP","SVR"], cross_engine="copasi")')
    ce = out["cross_engine"]
    assert ce is not None and ce["engine"] == "copasi"
    assert ce["within_tolerance"] is True and ce["max_rel_diff"] < 1e-2


def test_contract_failed_cross_engine_is_recorded_not_fatal():
    # Regression: a failed isolated cross-engine run used to put its error string into
    # `results` ("_cross_error"), which made verify()'s finiteness check raise ValueError.
    # biogears is never applicable to an SBML model, so the real `_run_isolated`
    # subprocess fails deterministically regardless of which engines are installed.
    out = _simulate_subprocess(
        'out = simulate(SBML, duration=120, interval=60, observables=["MAP","SVR"], cross_engine="biogears")')
    assert out["obs"] == ["MAP", "SVR"]                      # results hold only time series
    assert out["ran"] and out["finite"]
    assert out["cross_engine"] is None                       # no agreement was measured
    assert out["passed"] is False                            # requested-but-unverified != passed
    assert len(out["notes"]) == 1
    note = out["notes"][0]
    # A clean one-line reason from the subprocess, not a raw stderr tail of the traceback.
    assert ("isolated biogears run failed: EngineNotApplicable: engine 'biogears' cannot run "
            "this sbml model") in note
    for leak in ("Traceback", 'File "', ".py", str(ROOT), "viva_simulation_core/", "\n"):
        assert leak not in note, f"note leaks {leak!r}: {note}"


def test_contract_composite_cross_engine_is_not_a_fake_pass():
    # Regression: _run_composite ignores the engine, so the "cross" run re-ran the same
    # composite and compared it with itself (max_rel_diff 0.0, passed=True).
    out = _simulate_subprocess(
        'out = simulate("viva_simulation_core.composites.sepsis_sbml.sepsis_sbml", '
        'SimulationRequest(duration=100, interval=20, observables=["MAP","TI"], parameters={"severity":1}, '
        'cross_engine="copasi"))')
    assert out["n"] >= 2 and out["ran"] and out["finite"]
    assert out["cross_engine"] is None and out["passed"] is False
    assert len(out["notes"]) == 1 and "SBML models only" in out["notes"][0]


def test_contract_cross_engine_equal_to_engine_is_not_a_check():
    # Regression: cross_engine == engine used to be skipped silently, leaving passed=True.
    out = _simulate_subprocess(
        'out = simulate(SBML, duration=120, interval=60, observables=["MAP","SVR"], cross_engine="tellurium")')
    assert out["ran"] and out["finite"]
    assert out["cross_engine"] is None and out["passed"] is False
    assert len(out["notes"]) == 1 and "equals primary engine (tellurium)" in out["notes"][0]


def test_verify_cross_skips_empty_series():
    # Regression: an empty series on either side raised "zero-size array" in np.max.
    results = {"time": [0, 1], "MAP": [95.0, 96.0], "TI": [], "SVR": [1.0, 1.1]}
    cross = {"time": [0, 1], "MAP": [95.0, 96.0], "TI": [], "SVR": []}
    rep = verify(results, SimulationRequest(observables=["MAP", "TI", "SVR"], cross_engine="copasi"), cross)
    assert rep.cross_engine == {"engine": "copasi", "max_rel_diff": 0.0, "within_tolerance": True}
    assert rep.passed is True and rep.notes == []


def test_verify_cross_with_no_common_observable_fails():
    # Regression: nothing compared left worst=0.0, which reported agreement it never measured.
    results = {"time": [0, 1], "MAP": [95.0, 96.0]}
    rep = verify(results, SimulationRequest(observables=["MAP"], cross_engine="copasi"), {"time": [0, 1]})
    assert rep.cross_engine is None and rep.passed is False
    assert rep.notes == ["cross-engine check (copasi) could not run: no observable in common with copasi"]


def test_verify_cross_error_fails_and_is_noted():
    ok = {"time": [0, 1], "MAP": [95.0, 96.0]}
    req = SimulationRequest(observables=["MAP"], cross_engine="copasi")
    rep = verify(ok, req, cross=None, cross_error="isolated copasi run failed")
    assert rep.passed is False and rep.cross_engine is None
    assert rep.notes == ["cross-engine check (copasi) could not run: isolated copasi run failed"]
    json.dumps(rep.as_dict())


def test_contract_composite_id_path():
    out = _simulate_subprocess(
        'out = simulate("viva_simulation_core.composites.sepsis_sbml.sepsis_sbml", '
        'SimulationRequest(duration=100, interval=20, observables=["MAP","TI"], parameters={"severity":1}))')
    assert out["n"] >= 2 and out["passed"]


def test_verify_flags_inadmissible_values():
    bad = {"time": [0, 1, 2], "MAP": [95.0, 10.0, -5.0]}
    rep = verify(bad, SimulationRequest(observables=["MAP"], verify=("ran", "finite", "admissible")))
    assert rep.admissible == {"MAP": False}
    assert rep.passed is False


def test_verify_flags_nonfinite():
    bad = {"time": [0, 1], "MAP": [95.0, math.nan]}
    rep = verify(bad, SimulationRequest(observables=["MAP"], verify=("ran", "finite")))
    assert rep.finite is False
    assert rep.passed is False
