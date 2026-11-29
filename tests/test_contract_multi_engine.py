"""simulate() runs an SBML/Antimony model under the exact-ODE trajectory engines."""
import pytest

from viva_simulation_core.contract import simulate

# Newlines matter: _resolve_model treats a single-line string containing "." as a composite id.
ANT = "S1 -> S2; k*S1\nk = 0.1\nS1 = 10\nS2 = 0\n"
OBS = ["S1", "S2"]


def test_simulate_sbml_under_pysces_matches_tellurium():
    pytest.importorskip("viva_pysces")
    tel = simulate(ANT, model_format="antimony", engine="tellurium", duration=50, interval=1.0, observables=OBS)
    pys = simulate(ANT, model_format="antimony", engine="pysces", duration=50, interval=1.0, observables=OBS)
    assert set(pys.results) >= set(OBS) | {"time"}
    for k in OBS:
        t, p = tel.results[k][-1], pys.results[k][-1]
        assert abs(p - t) <= 0.05 * (abs(t) + 1e-9)
