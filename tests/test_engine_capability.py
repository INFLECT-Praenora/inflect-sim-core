import pytest
import importlib.util


def _require(mod):
    # find_spec does not import: avoids co-loading engines (static libSBML clash) in-process
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} not installed")


from viva_simulation_core import engines
from viva_simulation_core.contract import simulate
from viva_simulation_core.engines import (
    EngineNotApplicable, EngineNotInstalled, EngineUnavailable,
    applicable_engines, engine_capability,
)

ANT = "S1 -> S2; k*S1\nk = 0.1\nS1 = 10\nS2 = 0\n"
KW = dict(model_format="antimony", duration=5, interval=1.0, observables=["S1"])


def test_biogears_sbml_is_not_applicable():
    assert engine_capability("sbml", "biogears") == "not_applicable"
    with pytest.raises(EngineNotApplicable):
        simulate(ANT, engine="biogears", **KW)


def test_surrogate_and_non_trajectory_not_applicable():
    for e in ("surrogate", "rust", "julia", "impulse"):
        assert engine_capability("sbml", e) == "not_applicable"


def test_unknown_engine_lists_known():
    with pytest.raises(ValueError) as e:
        simulate(ANT, engine="nope", **KW)
    assert "known engines" in str(e.value).lower()


def test_hierarchy():
    assert issubclass(EngineNotApplicable, EngineUnavailable)
    assert issubclass(EngineNotInstalled, EngineUnavailable)


def test_missing_wrapper_raises_not_installed(monkeypatch):
    monkeypatch.setattr(engines.importlib.util, "find_spec", lambda name: None)
    assert engine_capability("sbml", "amici") == "not_installed"
    with pytest.raises(EngineNotInstalled) as e:
        simulate(ANT, engine="amici", **KW)
    assert "pip install" in str(e.value)


def test_available_and_applicable_list():
    assert engine_capability("sbml", "tellurium") in {"available", "not_installed"}
    assert "biogears" not in applicable_engines("sbml")
    assert set(applicable_engines("sbml")) <= {"tellurium", "copasi", "pysces", "amici"}


def test_tellurium_available_when_roadrunner_importable():
    _require("roadrunner")
    assert engine_capability("sbml", "tellurium") == "available"


def test_copasi_available_when_COPASI_importable():
    _require("COPASI")
    assert engine_capability("sbml", "copasi") == "available"
