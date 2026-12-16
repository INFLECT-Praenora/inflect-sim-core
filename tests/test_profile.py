"""simulate() always runs through a process-bigraph Composite, so every result
carries process-bigraph's built-in timing profile."""
import pytest

from viva_simulation_core import simulate, SimulationRequest

ANT = """model m
  S1 = 10
  S2 = 0
  k1 = 0.3
  J1: S1 -> S2; k1*S1
end"""


def _run():
    return simulate(ANT, SimulationRequest(
        duration=10.0, interval=1.0, observables=["S1", "S2"],
        engine="tellurium", model_format="antimony"))


def test_result_carries_a_timing_profile():
    r = _run()
    assert r.profile is not None, "SimulationResult.profile must be populated (always-composite)"
    p = r.profile
    assert p["total"] > 0
    assert p["process_time"] >= 0 and p["framework_time"] >= 0
    assert 0.0 <= p["fraction_in_processes"] <= 1.0
    # per-process breakdown names at least the engine step
    assert p["per_process"], "per_process timing should name the engine step"


def test_profile_is_json_safe():
    import json
    json.dumps(_run().profile)  # must not raise


def test_trajectory_still_correct_through_the_composite():
    r = _run()
    # S1 decays 10 -> 10*e^-3 ~= 0.498 over t=10 at k=0.3
    assert abs(r.results["S1"][-1] - 0.498) < 0.02
    assert r.verification.ran and r.verification.finite
