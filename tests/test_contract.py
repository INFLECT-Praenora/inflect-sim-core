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
from viva_simulation_core.contract import verify, SimulationRequest, _run_isolated

ROOT = Path(__file__).resolve().parents[1]
SBML = ROOT / "workspace/investigations/biogears-sbml-sepsis/sources/biogears_sepsis.xml"
FIXTURES = ROOT / "tests/fixtures"   # isolated_composites.py: composites that misbehave like native engines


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
    assert ce["compared"] == ["MAP", "SVR"] and out["notes"] == []
    assert out["passed"] is True


def test_verify_cross_nan_difference_is_disagreement_not_agreement():
    # Regression: max(0.0, nan) is 0.0, so a second engine that diverged to NaN passed.
    ok = {"time": [0, 1], "MAP": [1.0, 2.0]}
    req = SimulationRequest(observables=["MAP"], cross_engine="copasi")
    rep = verify(ok, req, cross={"time": [0, 1], "MAP": [float("nan"), 2.0]})
    assert rep.cross_engine["within_tolerance"] is False
    assert rep.cross_engine["max_rel_diff"] == float("inf")
    assert rep.cross_engine["compared"] == ["MAP"]
    assert rep.passed is False
    assert rep.notes == ["cross-engine check (copasi) found non-finite values comparing: MAP"]


def test_verify_cross_scale_uses_overlap_only():
    # Regression: the scale was taken over the whole primary series while the difference
    # covered only the overlap, so an inf past the end of a shorter cross series made a
    # real difference of 3.0 read as 0.0 ("agreement").
    req = SimulationRequest(observables=["MAP"], cross_engine="copasi", verify=())
    rep = verify({"time": [0, 1, 2], "MAP": [1.0, 2.0, float("inf")]}, req,
                 cross={"time": [0, 1], "MAP": [1.0, 5.0]})
    assert rep.cross_engine["max_rel_diff"] == 1.5           # |2 - 5| / max(|1|, |2|)
    assert rep.cross_engine["within_tolerance"] is False and rep.passed is False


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
    # Skipped observables are named in notes, never hidden; passed still means
    # "at least one observable compared and within tolerance".
    results = {"time": [0, 1], "MAP": [95.0, 96.0], "TI": [], "SVR": [1.0, 1.1]}
    cross = {"time": [0, 1], "MAP": [95.0, 96.0], "TI": [], "SVR": []}
    rep = verify(results, SimulationRequest(observables=["MAP", "TI", "SVR"], cross_engine="copasi"), cross)
    assert rep.cross_engine == {"engine": "copasi", "max_rel_diff": 0.0, "within_tolerance": True,
                                "compared": ["MAP"]}
    assert rep.passed is True
    assert rep.notes == ["cross-engine check (copasi) did not compare: TI (empty in primary output)",
                         "cross-engine check (copasi) did not compare: SVR (empty in copasi output)"]


def test_verify_cross_names_missing_and_truncated_observables():
    results = {"time": [0, 1, 2], "MAP": [95.0, 96.0, 97.0], "SVR": [1.0, 1.1, 1.2], "TI": [1.0, 1.0, 1.0]}
    cross = {"time": [0, 1], "MAP": [95.0, 96.0], "SVR": None}
    rep = verify(results, SimulationRequest(observables=["MAP", "SVR", "TI"], cross_engine="copasi"), cross)
    assert rep.cross_engine["compared"] == ["MAP"] and rep.cross_engine["max_rel_diff"] == 0.0
    assert rep.passed is True
    assert rep.notes == [
        "cross-engine check (copasi) compared only the first 2 points of: MAP (primary 3, copasi 2)",
        "cross-engine check (copasi) did not compare: SVR (missing in copasi output)",
        "cross-engine check (copasi) did not compare: TI (missing in copasi output)",
    ]
    json.dumps(rep.as_dict())


def test_verify_cross_with_no_common_observable_fails():
    # Regression: nothing compared left worst=0.0, which reported agreement it never measured.
    results = {"time": [0, 1], "MAP": [95.0, 96.0]}
    rep = verify(results, SimulationRequest(observables=["MAP"], cross_engine="copasi"), {"time": [0, 1]})
    assert rep.cross_engine is None and rep.passed is False
    assert rep.notes == ["cross-engine check (copasi) did not compare: MAP (missing in copasi output)",
                         "cross-engine check (copasi) could not run: no observable could be compared with copasi"]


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


# --- the isolated-engine subprocess itself (real _engine_subproc, misbehaving composites) ---

@pytest.fixture
def isolated_composites(monkeypatch):
    """Make tests/fixtures importable in the _engine_subproc child (it inherits the env)."""
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
        p for p in (str(FIXTURES), os.environ.get("PYTHONPATH")) if p))


_ISO_REQ = SimulationRequest(duration=100, interval=20, observables=["MAP"])


def test_isolated_run_survives_engine_stdout_chatter(isolated_composites):
    # Regression: anything an engine wrote to fd 1 (os.write, or C printf flushed at
    # exit) landed in the JSON reply and broke json.loads on the success path.
    results, wall = _run_isolated("composite", "isolated_composites.chatty", "tellurium", _ISO_REQ)
    assert len(results["time"]) >= 2 and len(results["MAP"]) == len(results["time"])
    assert wall >= 0


def test_isolated_failure_reports_clean_error_despite_chatter(isolated_composites):
    # Regression: the error reply was parsed from the last stdout line, which native
    # chatter flushed at exit replaced. The whole message (newline collapsed) must come
    # from the reply, not from the stderr traceback's last line ("while integrating").
    with pytest.raises(RuntimeError) as ei:
        _run_isolated("composite", "isolated_composites.chatty_failing", "tellurium", _ISO_REQ)
    assert str(ei.value) == ("isolated tellurium run failed: "
                             "RuntimeError: engine exploded while integrating")


def test_isolated_hard_crash_falls_back_to_stderr(isolated_composites):
    with pytest.raises(RuntimeError) as ei:
        _run_isolated("composite", "isolated_composites.hard_crash", "tellurium", _ISO_REQ)
    assert str(ei.value) == "isolated tellurium run failed: fatal: native engine aborted"


def test_isolated_timeout_is_reported_cleanly(isolated_composites):
    with pytest.raises(RuntimeError) as ei:
        _run_isolated("composite", "isolated_composites.hang", "tellurium", _ISO_REQ, timeout_s=3)
    assert str(ei.value) == "isolated tellurium run timed out after 3 s"
