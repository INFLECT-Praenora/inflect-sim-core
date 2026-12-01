"""simulate() rejects input it cannot run with a ValueError naming the problem.

Before: a string that is no model reached roadrunner and surfaced as its RuntimeError
(a 500 from the runtime service); COPASI ignored a failed import and then died with an
empty CCopasiException or a TypeError; and ``scenario=`` was silently dropped for anything
but a curated slug.
"""
import importlib.util
import json
import subprocess
import sys

import pytest

from viva_simulation_core.contract import simulate

ANT = "S1 -> S2; k*S1\nk = 0.1\nS1 = 10\nS2 = 0\n"
# Well-formed SBML whose species names a compartment that does not exist.
BAD_SBML = ('<?xml version="1.0" encoding="UTF-8"?><sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" '
            'level="3" version="1"><model id="m"><listOfSpecies><species id="S" compartment="nope" '
            'initialConcentration="1" hasOnlySubstanceUnits="false" boundaryCondition="false" constant="false"/>'
            '</listOfSpecies></model></sbml>')


def test_string_that_is_no_model_is_a_value_error():
    with pytest.raises(ValueError, match="is not SBML text"):
        simulate("notamodel", observables=["S"])


def test_scenario_without_a_curated_slug_is_a_value_error():
    with pytest.raises(ValueError, match="only applies to a curated-model slug"):
        simulate(ANT, model_format="antimony", scenario="aseptic-death", observables=["S1"])


def _simulate_in_child(model, **kw):
    """Run simulate() in a fresh interpreter: each engine statically links libSBML, so
    loading two in one test process can crash it. Returns (exception type, message)."""
    code = ("import json, sys\n"
            "from viva_simulation_core.contract import simulate\n"
            "a = json.load(sys.stdin)\n"
            "try:\n"
            "    simulate(a['model'], **a['kw']); print(json.dumps([None, None]))\n"
            "except Exception as e:\n"
            "    print(json.dumps([type(e).__name__, str(e)]))\n")
    r = subprocess.run([sys.executable, "-c", code], input=json.dumps({"model": model, "kw": kw}),
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("engine,mod,needle", [
    ("tellurium", "roadrunner", "tellurium could not load the model"),
    ("copasi", "COPASI", "COPASI could not import the model"),
])
def test_engine_that_cannot_load_the_model_is_a_value_error(engine, mod, needle):
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} not installed")
    kind, msg = _simulate_in_child(BAD_SBML, engine=engine, observables=["S"], duration=1, interval=1)
    assert kind == "ValueError" and needle in msg, (kind, msg)


def test_invalid_antimony_is_a_value_error():
    if importlib.util.find_spec("tellurium") is None:
        pytest.skip("tellurium not installed")
    kind, msg = _simulate_in_child("S1 -> ((\n", model_format="antimony", observables=["S1"])
    assert kind == "ValueError" and "not valid Antimony" in msg, (kind, msg)


# A valid model with no reactions (S stays at 1).
GOOD_SBML = ('<?xml version="1.0" encoding="UTF-8"?><sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" '
             'level="3" version="1"><model id="m"><listOfCompartments><compartment id="c" size="1" constant="true"/>'
             '</listOfCompartments><listOfSpecies><species id="S" compartment="c" initialConcentration="1" '
             'hasOnlySubstanceUnits="false" boundaryCondition="false" constant="false"/></listOfSpecies></model></sbml>')


def _prefixed(sbml):
    """The same document with a namespace prefix on every element (`<ns0:sbml ...>`), as
    xml.etree writes it when no default namespace is registered. Still valid SBML."""
    import xml.etree.ElementTree as ET
    out = ET.tostring(ET.fromstring(sbml.encode()), encoding="unicode")
    assert out.startswith("<ns0:sbml"), out[:40]
    return out


def test_namespace_prefixed_sbml_is_recognised_as_sbml():
    from viva_simulation_core.contract import SimulationRequest, _resolve_model
    assert _resolve_model(_prefixed(GOOD_SBML), SimulationRequest())[0] == "sbml"


def test_namespace_prefixed_sbml_runs():
    if importlib.util.find_spec("roadrunner") is None:
        pytest.skip("roadrunner not installed")
    kind, msg = _simulate_in_child(_prefixed(GOOD_SBML), engine="tellurium", observables=["S"],
                                   duration=1, interval=1)
    assert kind is None, (kind, msg)


def test_file_that_is_no_model_is_named_not_quoted(tmp_path):
    f = tmp_path / "settings.env"
    f.write_text("API_KEY=sk-not-a-real-secret\n")
    with pytest.raises(ValueError) as e:
        simulate(str(f), observables=["S"])
    assert str(f) in str(e.value) and "sk-not-a-real-secret" not in str(e.value)


def test_slug_with_an_explicit_request_says_so():
    from viva_simulation_core import models_db
    from viva_simulation_core.contract import SimulationRequest
    slug = "reynolds-2006-acute-inflammation"
    if not models_db.is_slug(slug):
        pytest.skip("inflect-models-db not installed")
    with pytest.raises(ValueError, match="resolves only without request="):
        simulate(slug, request=SimulationRequest())


@pytest.mark.parametrize("engine,mod", [("tellurium", "roadrunner"), ("copasi", "COPASI"),
                                        ("pysces", "viva_pysces"), ("amici", "viva_amici")])
def test_engine_failing_mid_run_is_simulation_failed(engine, mod):
    """The model is fine; the integrator gives up (S' = S^2 blows up at t = 1). COPASI used to
    hand back the series up to the failure as a passing run."""
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} not installed")
    kind, msg = _simulate_in_child("J0: -> S; S^2\nS = 1\n", model_format="antimony", engine=engine,
                                   duration=10, interval=1, observables=["S"])
    assert kind == "SimulationFailed" and f"{engine} failed while running the model" in msg, (kind, msg)


@pytest.mark.parametrize("engine,mod,kw,needle", [
    ("tellurium", "roadrunner", {"observables": ["bogus"]}, "has no 'bogus'"),
    ("tellurium", "roadrunner", {"observables": ["S1"], "parameters": {"bogus": 1}}, "cannot set parameter 'bogus'"),
    ("pysces", "viva_pysces", {"observables": ["S1"], "parameters": {"bogus": 1}}, "cannot set parameter 'bogus'"),
])
def test_bad_input_is_a_value_error_not_a_failed_run(engine, mod, kw, needle):
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} not installed")
    kind, msg = _simulate_in_child(ANT, model_format="antimony", engine=engine, duration=10, interval=1, **kw)
    assert kind == "ValueError" and needle in msg, (kind, msg)


@pytest.mark.parametrize("field,value", [("duration", 0), ("duration", -2), ("duration", "10"),
                                         ("duration", float("nan")), ("interval", 0), ("interval", True)])
def test_request_rejects_a_meaningless_time_window(field, value):
    from viva_simulation_core.contract import SimulationRequest
    with pytest.raises(ValueError, match=f"{field} must be a positive number"):
        SimulationRequest(**{field: value})


def test_simulation_failed_is_still_a_runtime_error():
    from viva_simulation_core import SimulationFailed
    assert issubclass(SimulationFailed, RuntimeError)
