"""Solver settings on SimulationRequest flow through simulate() to the integrator.

The SBML trajectory path used to fix CVODE's tolerances and leave max_steps / the
integrator unreachable, so a stiff model that tripped the solver hard-failed with
no way to retune it. These tests pin: the new request fields are validated; their
defaults reproduce the previous fixed configuration; the run records them in
provenance; and a tiny max_steps actually reaches CVODE (the model fails to run,
rather than the knob being silently ignored).

The pure validation runs in-process; the engine-exercising cases run in a
subprocess, like test_contract.py (roadrunner is a native extension).
"""
import json
import os
import subprocess
import sys
import textwrap

import pytest

from viva_simulation_core.contract import SimulationRequest


# ---- pure: request validation + defaults (no engine) ----

def test_solver_defaults_preserve_previous_configuration():
    req = SimulationRequest(duration=10)
    assert req.rtol == 1e-6 and req.atol == 1e-10
    assert req.max_steps is None and req.integrator == "cvode"


@pytest.mark.parametrize("kw", [
    {"rtol": 0}, {"rtol": -1}, {"rtol": float("inf")},
    {"atol": 0}, {"atol": -1e-9},
    {"max_steps": 0}, {"max_steps": -5}, {"max_steps": 1.5}, {"max_steps": True},
    {"integrator": ""}, {"integrator": None},
])
def test_bad_solver_setting_is_a_value_error(kw):
    with pytest.raises(ValueError):
        SimulationRequest(duration=10, **kw)


def test_valid_solver_settings_accepted():
    req = SimulationRequest(duration=10, rtol=1e-4, atol=1e-8, max_steps=50000, integrator="gillespie")
    assert req.max_steps == 50000 and req.integrator == "gillespie"


# ---- engine: knobs reach the integrator and are recorded ----

_MODEL = textwrap.dedent("""
    model osc
      P = 10; W = 10
      J1: -> P; kg*P
      J2: P -> W; kc*P*W
      J3: W -> ; kd*W
      kg = 1.0; kc = 0.1; kd = 1.0
    end
""")


def _run_in_child(snippet: str) -> dict:
    code = (
        "import json\n"
        "from viva_simulation_core import simulate, SimulationRequest\n"
        f"MODEL = {_MODEL!r}\n"
        "out = {}\n"
        + snippet + "\n"
        'print("RESULT" + json.dumps(out))\n'
    )
    env = {**os.environ}
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=600)
    assert p.returncode == 0, f"subprocess failed: {p.stderr[-800:]}"
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


def test_run_records_solver_settings_in_provenance():
    res = _run_in_child(
        'req = SimulationRequest(duration=20, interval=2, observables=["P"], '
        'model_format="antimony", rtol=1e-4, atol=1e-8, max_steps=50000)\n'
        'r = simulate(MODEL, request=req)\n'
        'out = {"solver": r.provenance["solver"], "n": len(r.results["time"])}')
    assert res["solver"] == {"integrator": "cvode", "rtol": 1e-4, "atol": 1e-8, "max_steps": 50000}
    assert res["n"] >= 2


def test_tiny_max_steps_makes_the_run_fail():
    """max_steps=1 must reach CVODE and make it give up — proof the knob is wired."""
    res = _run_in_child(
        'from viva_simulation_core.contract import SimulationFailed\n'
        'req = SimulationRequest(duration=20, interval=2, observables=["P"], '
        'model_format="antimony", max_steps=1)\n'
        'try:\n'
        '    simulate(MODEL, request=req); out = {"raised": None}\n'
        'except SimulationFailed as e:\n'
        '    out = {"raised": "SimulationFailed", "msg": str(e)}')
    assert res["raised"] == "SimulationFailed"
    assert "mxstep" in res["msg"] or "CV_TOO_MUCH_WORK" in res["msg"]
