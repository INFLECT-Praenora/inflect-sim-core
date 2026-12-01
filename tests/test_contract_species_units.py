"""Every SBML engine reports, and takes ``parameters=`` for, a species as its concentration.

Before: in a compartment of size 2, roadrunner's bare species selection returned the
amount (twice the concentration) and COPASI's time series the particle number (amount x
Avogadro), while pysces and amici returned the concentration; COPASI also ignored
``parameters=`` and looked observables up by display name, not SBML id. So a
tellurium-vs-COPASI cross-engine check on any species model failed (max_rel_diff ~6e23,
or 38.5 on the curated Reynolds 2006 model, whose scenario sets initial values). Each run
is in its own child process: tellurium and COPASI each statically link libSBML and must
not share one.
"""
import importlib.util
import json
import math
import subprocess
import sys

import pytest

# S1 (named "Glucose") starts at concentration 10 in a compartment of size 2 (amount 20).
# The rate k*S1 is an amount per time, so the concentration decays as S1(0)*exp(-k*t/V).
ANT = ('compartment c = 2\nspecies S1 in c, S2 in c\nS1 is "Glucose"\n'
       'S1 -> S2; k*S1\nk = 0.1\nS1 = 10\nS2 = 0\n')
# hasOnlySubstanceUnits: S1's symbol is its amount (10); its concentration is 5.
ANT_HOSU = "compartment c = 2\nsubstanceOnly species S1 in c\nS1 -> ; k*S1\nk = 0.1\nS1 = 10\n"

ENGINES = [("tellurium", "roadrunner"), ("copasi", "COPASI"), ("pysces", "viva_pysces"), ("amici", "viva_amici")]

# Models with initial assignments and rules: S1 = 2*p (initial assignment), k = 2*p,
# c = 2*q (compartment), S3/g defined by assignment rules, and constants (k, c, boundary B).
MODELS = {
    "plain": ANT,
    "hosu": ANT_HOSU,
    "ia_species": "compartment c = 2\nspecies S1 in c\np = 3\nS1 = 2*p\nS1 -> ; k*S1\nk = 0.1\n",
    "ia_param": "species S1\nS1 = 10\np = 0.05\nk = 2*p\nS1 -> ; k*S1\n",
    "ia_compartment": "q = 1\ncompartment c = 2*q\nspecies S1 in c\nS1 = 10\nS1 -> ; k*S1\nk = 0.1\n",
    "rules": "species S1\nS1 = 10\nS1 -> ; k*S1\nk = 0.1\nS3 := 2*S1\ng := 2*k\n",
    "constants": "compartment c = 2\nspecies S1 in c\n$B = 3\nS1 = 10\nS1 -> ; k*S1*B\nk = 0.1\n",
}


@pytest.fixture(scope="module")
def sbml():
    """Each model as SBML, converted in a child process so no test process loads tellurium
    next to COPASI (an Antimony model would make simulate() import tellurium)."""
    _need("tellurium")
    code = ("import json, sys, tellurium as te\n"
            "print(json.dumps({k: te.antimonyToSBML(v) for k, v in json.load(sys.stdin).items()}))\n")
    p = subprocess.run([sys.executable, "-c", code], input=json.dumps(MODELS),
                       capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def _run(model, **kw):
    """simulate() in a child process; returns its results/verification, or {'error': (type, msg)}."""
    code = ("import json, sys\n"
            "from viva_simulation_core.contract import simulate\n"
            "a = json.load(sys.stdin)\n"
            "try:\n"
            "    o = simulate(a['model'], **a['kw'])\n"
            "    print('RESULT' + json.dumps({'results': o.results, 'cross': o.verification.cross_engine,\n"
            "                                 'passed': o.verification.passed}))\n"
            "except Exception as e:\n"
            "    print('RESULT' + json.dumps({'error': [type(e).__name__, str(e)]}))\n")
    if not model.startswith("reynolds"):
        kw = {"duration": 10, "interval": 10, **kw}
    p = subprocess.run([sys.executable, "-c", code], input=json.dumps({"model": model, "kw": kw}),
                       capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))[len("RESULT"):])


def _need(*mods):
    for m in mods:
        if importlib.util.find_spec(m) is None:
            pytest.skip(f"{m} not installed")


@pytest.mark.parametrize("engine,mod", ENGINES)
@pytest.mark.parametrize("parameters,s1_0,decay", [
    ({}, 10.0, 0.05),                    # concentration 10, V = 2
    ({"S1": 5}, 5.0, 0.05),              # a species parameter sets its concentration
    ({"c": 4}, 5.0, 0.025),              # same amount in twice the volume
    ({"c": 4, "S1": 5}, 5.0, 0.025),     # the concentration is taken in the new volume
    ({"k": 0.2}, 10.0, 0.1),
])
def test_species_is_concentration_in_results_and_parameters(sbml, engine, mod, parameters, s1_0, decay):
    _need(mod)
    s1 = _run(sbml["plain"], engine=engine, observables=["S1"], parameters=parameters)["results"]["S1"]
    assert s1[0] == pytest.approx(s1_0)
    assert s1[-1] == pytest.approx(s1_0 * math.exp(-decay * 10), rel=1e-4)


@pytest.mark.parametrize("engine,mod", ENGINES[:3])  # the amici wrapper reports these as amounts (viva-amici#22)
def test_substance_only_species_is_reported_as_concentration(sbml, engine, mod):
    _need(mod)
    assert _run(sbml["hosu"], engine=engine, observables=["S1"])["results"]["S1"][0] == pytest.approx(5.0)


# pysces is left out: its wrapper reports a species declared by initialAmount (which the
# initial-assignment model becomes once parameters are baked into it) as an amount.
@pytest.mark.parametrize("engine,mod", [ENGINES[0], ENGINES[1], ENGINES[3]])
@pytest.mark.parametrize("model,parameters,obs,expected", [
    ("ia_species", {"S1": 5}, "S1", 5 * math.exp(-0.05 * 10)),    # overriding an initially assigned species wins
    ("ia_species", {"p": 4}, "S1", 6 * math.exp(-0.05 * 10)),     # overrides don't flow through initial assignments
    ("ia_param", {"k": 0.3}, "S1", 10 * math.exp(-0.3 * 10)),
    ("ia_param", {"p": 0.1}, "S1", 10 * math.exp(-0.1 * 10)),   # k stays 2*0.05
    ("ia_compartment", {"q": 2}, "S1", 10 * math.exp(-0.05 * 10)),
    ("ia_compartment", {"c": 4}, "S1", 5 * math.exp(-0.025 * 10)),
])
def test_parameters_override_initial_values_after_initial_assignments(sbml, engine, mod, model, parameters,
                                                                    obs, expected):
    _need(mod)
    out = _run(sbml[model], engine=engine, observables=[obs], parameters=parameters)
    assert "error" not in out, out
    assert out["results"][obs][-1] == pytest.approx(expected, rel=1e-4)


@pytest.mark.parametrize("engine,mod", ENGINES)
@pytest.mark.parametrize("target", ["S3", "g"])
def test_setting_an_assignment_rule_target_is_a_value_error(sbml, engine, mod, target):
    _need(mod)
    out = _run(sbml["rules"], engine=engine, observables=["S1"], parameters={target: 1})
    assert out.get("error", [None])[0] == "ValueError" and "assignment rule" in out["error"][1], out


@pytest.mark.parametrize("engine,mod", ENGINES[:2])
def test_unknown_parameter_is_a_value_error(sbml, engine, mod):
    _need(mod)
    out = _run(sbml["plain"], engine=engine, observables=["S1"], parameters={"nope": 1})
    assert out.get("error", [None])[0] == "ValueError" and "nope" in out["error"][1], out


@pytest.mark.parametrize("engine,mod", ENGINES[:2])
def test_constants_are_reported(sbml, engine, mod):
    """COPASI leaves fixed entities out of its time series; they must still come back."""
    _need(mod)
    r = _run(sbml["constants"], engine=engine, observables=["k", "c", "B"])["results"]
    assert (r["k"][0], r["c"][0], r["B"][0]) == (pytest.approx(0.1), pytest.approx(2.0), pytest.approx(3.0))


def test_copasi_finds_an_observable_by_sbml_id_not_display_name(sbml):
    _need("COPASI")
    assert _run(sbml["plain"], engine="copasi", observables=["S1"])["results"]["S1"] is not None


def test_tellurium_and_copasi_agree_on_a_species_model(sbml):
    _need("roadrunner", "COPASI")
    cross = _run(sbml["plain"], engine="tellurium", cross_engine="copasi", observables=["S1", "S2"],
                 parameters={"S1": 5}, interval=1)["cross"]
    assert cross["compared"] == ["S1", "S2"]
    assert cross["within_tolerance"] is True and cross["max_rel_diff"] < 1e-3


def test_tellurium_and_copasi_agree_on_the_curated_model():
    _need("roadrunner", "COPASI", "inflect_models_db")
    out = _run("reynolds-2006-acute-inflammation", cross_engine="copasi")
    assert out["cross"]["within_tolerance"] is True and out["passed"] is True, out["cross"]
