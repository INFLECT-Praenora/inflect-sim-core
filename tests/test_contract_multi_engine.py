"""simulate() runs an SBML/Antimony model under the exact-ODE trajectory engines."""
import numpy as np
import pytest
import importlib.util


def _require(mod):
    # find_spec does not import: avoids co-loading engines (static libSBML clash) in-process
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} not installed")


from viva_simulation_core.contract import simulate

# Newlines matter: _resolve_model treats a single-line string containing "." as a composite id.
ANT = "S1 -> S2; k*S1\nk = 0.1\nS1 = 10\nS2 = 0\n"
OBS = ["S1", "S2"]


def _both(engine, **kw):
    base = dict(model_format="antimony", duration=50, interval=1.0, observables=OBS)
    tel = simulate(ANT, engine="tellurium", **base, **kw)
    oth = simulate(ANT, engine=engine, **base, **kw)
    return tel, oth


def _check_match(tel, oth):
    assert set(oth.results) >= set(OBS) | {"time"}
    assert len(oth.results["time"]) == len(tel.results["time"])
    assert oth.results["time"][0] == pytest.approx(0.0)
    np.testing.assert_allclose(oth.results["time"], tel.results["time"], atol=1e-9)
    for k in OBS:
        t, p = np.array(tel.results[k]), np.array(oth.results[k])
        np.testing.assert_allclose(p, t, rtol=0.05, atol=1e-3)  # per-index trajectory
        assert abs(p[-1] - t[-1]) <= 0.05 * (abs(t[-1]) + 1e-9)


@pytest.mark.parametrize("engine,mod", [("pysces", "viva_pysces"), ("amici", "viva_amici")])
def test_simulate_sbml_delegated_matches_tellurium(engine, mod):
    _require(mod)
    _check_match(*_both(engine))


@pytest.mark.parametrize("engine,mod", [("pysces", "viva_pysces"), ("amici", "viva_amici")])
def test_delegated_honors_parameter_override(engine, mod):
    _require(mod)
    base_tel, base_oth = _both(engine)
    tel, oth = _both(engine, parameters={"S1": 5.0, "k": 0.2})
    assert tel.results["S1"][0] == pytest.approx(5.0)
    assert oth.results["S1"][0] == pytest.approx(5.0)
    assert oth.results["S1"][10] != pytest.approx(base_oth.results["S1"][10])
    _check_match(tel, oth)


def test_delegated_unknown_observable_raises():
    _require("viva_pysces")
    with pytest.raises(Exception):
        simulate(ANT, model_format="antimony", engine="pysces", duration=10, interval=1.0, observables=["nope"])
