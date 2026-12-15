"""The module runtime service — simulate() over HTTP.

/health and /catalog need no engine; /simulate's validation paths need none
either. The one real run is guarded on roadrunner being importable.
"""
import importlib.util

import pytest

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from viva_simulation_core.runtime_service import runtime_app  # noqa: E402

_HAS_ROADRUNNER = importlib.util.find_spec("roadrunner") is not None
# Multi-line so _resolve_model reads it as Antimony text, not a dotted composite id.
_DECAY = "S1 -> S2; k*S1\nk = 0.1\nS1 = 10\nS2 = 0\n"


@pytest.fixture(scope="module")
def client():
    return TestClient(runtime_app())


def test_health_reports_capability(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert isinstance(body["engines_available"], list)
    assert isinstance(body["engines_applicable_sbml"], list)


def test_catalog_lists_registered_modules(client):
    r = client.get("/catalog")
    assert r.status_code == 200
    modules = r.json()["modules"]
    assert isinstance(modules, list) and modules  # build_core registers some


def test_catalog_lists_runnable_models_with_exact_model_strings(client):
    # The host runtime (Praenora provider) needs the exact `model` strings /simulate
    # accepts — composite ids + curated slugs — not the process/step building blocks.
    models = client.get("/catalog").json()["models"]
    assert isinstance(models, list) and models
    by_model = {m["model"]: m for m in models}
    # sim-core's own sepsis + lotka_volterra composites are runnable, listed by their
    # full dotted id (exactly what you pass to /simulate)
    assert "viva_simulation_core.composites.lotka_volterra.lotka_volterra" in by_model
    assert any(".composites.sepsis_sbml." in k for k in by_model)
    assert by_model["viva_simulation_core.composites.lotka_volterra.lotka_volterra"]["kind"] == "composite"
    # a curated model appears once, under its user-facing slug (not the modelsdb_* id)
    assert not any("modelsdb_" in k for k in by_model)
    curated = [m for m in models if m["kind"] == "curated-model"]
    assert all("-" in m["model"] for m in curated)  # slugs, e.g. reynolds-2006-acute-inflammation


def test_simulate_requires_model(client):
    assert client.post("/simulate", json={}).status_code == 400


def test_simulate_model_bound_engine_is_422_not_500(client):
    # biogears is model-bound: a 422 with simulate()'s actionable message, not a 500
    r = client.post("/simulate", json={
        "model": _DECAY, "model_format": "antimony",
        "engine": "biogears", "observables": ["S1"],
    })
    assert r.status_code == 422
    assert "biogears" in r.json()["error"].lower()


def test_simulate_unreadable_model_is_422_not_500(client):
    r = client.post("/simulate", json={"model": "notamodel", "observables": ["S"]})
    assert r.status_code == 422, r.text
    assert "is not SBML text" in r.json()["error"]


def test_simulate_does_not_read_server_files(client, tmp_path):
    f = tmp_path / "settings.env"
    f.write_text("API_KEY=sk-not-a-real-secret\n")
    r = client.post("/simulate", json={"model": str(f), "observables": ["S"]})
    assert r.status_code == 422, r.text
    assert "does not read files" in r.json()["error"] and "sk-not-a-real-secret" not in r.text


def _simulate_raising(exc):
    def fake(*a, **k):
        raise exc
    return fake


def test_simulate_engine_failing_mid_run_is_422(client, monkeypatch):
    # The service's mapping is under test here; the real engine failure is covered in
    # test_contract_bad_input.py::test_engine_failing_mid_run_is_simulation_failed.
    from viva_simulation_core import contract
    monkeypatch.setattr(contract, "simulate", _simulate_raising(
        contract.SimulationFailed("tellurium failed while running the model: CVODE Error")))
    r = client.post("/simulate", json={"model": _DECAY, "model_format": "antimony"})
    assert r.status_code == 422, r.text
    assert r.json() == {"error": "tellurium failed while running the model: CVODE Error",
                        "kind": "SimulationFailed"}


def test_simulate_unexpected_error_is_a_json_500_without_internals(client, monkeypatch):
    from viva_simulation_core import contract
    monkeypatch.setattr(contract, "simulate", _simulate_raising(ZeroDivisionError("/srv/secret/path")))
    r = client.post("/simulate", json={"model": _DECAY, "model_format": "antimony"})
    assert r.status_code == 500 and r.headers["content-type"] == "application/json"
    assert r.json()["kind"] == "ZeroDivisionError" and "/srv/secret" not in r.text


def test_simulate_non_finite_results_are_null_not_a_500(client, monkeypatch):
    from viva_simulation_core import contract
    nan = float("nan")
    out = contract.SimulationResult(
        results={"time": [0.0, 1.0], "S": [1.0, nan]}, engine="tellurium", wall_s=0.0,
        verification=contract.VerificationReport(passed=False, ran=True, finite=False),
        provenance={})
    monkeypatch.setattr(contract, "simulate", lambda *a, **k: out)
    r = client.post("/simulate", json={"model": _DECAY, "model_format": "antimony"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["results"]["S"] == [1.0, None] and body["verification"]["finite"] is False


def test_simulate_bad_time_window_is_422(client):
    r = client.post("/simulate", json={"model": _DECAY, "model_format": "antimony", "interval": 0})
    assert r.status_code == 422 and "interval must be a positive number" in r.json()["error"], r.text


def test_simulate_numpy_values_are_serialised(client, monkeypatch):
    import numpy as np
    from viva_simulation_core import contract
    out = contract.SimulationResult(
        results={"time": np.array([0.0, 1.0]), "S": [np.float32(1.5), np.int64(2)]}, engine="tellurium",
        wall_s=np.float64(0.1), verification=contract.VerificationReport(passed=np.bool_(True), ran=True,
                                                                          finite=True), provenance={})
    monkeypatch.setattr(contract, "simulate", lambda *a, **k: out)
    r = client.post("/simulate", json={"model": _DECAY, "model_format": "antimony"})
    assert r.status_code == 200, r.text
    assert r.json()["results"] == {"time": [0.0, 1.0], "S": [1.5, 2]} and r.json()["verification"]["passed"] is True


def test_simulate_scenario_on_a_non_slug_is_422(client):
    r = client.post("/simulate", json={
        "model": _DECAY, "model_format": "antimony", "scenario": "aseptic-death", "observables": ["S1"],
    })
    assert r.status_code == 422, r.text
    assert "curated-model slug" in r.json()["error"]


@pytest.mark.slow  # loads roadrunner in-process; keep it out of the fast suite so it
                   # can't co-load with COPASI and corrupt a later in-process engine test
@pytest.mark.skipif(not _HAS_ROADRUNNER, reason="roadrunner not installed")
def test_simulate_runs_and_returns_verification(client):
    r = client.post("/simulate", json={
        "model": _DECAY, "model_format": "antimony",
        "engine": "tellurium", "duration": 50, "interval": 1.0,
        "observables": ["S1", "S2"],
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "tellurium"
    assert "S1" in body["results"] and "time" in body["results"]
    assert body["verification"]["ran"] and body["verification"]["finite"]


def test_ensemble_empty_members_is_422(client, tmp_path):
    r = client.post("/simulate_ensemble", json={"members": [], "out_uri": str(tmp_path / "e.zarr")})
    assert r.status_code == 422, r.text
    assert r.json()["error"]


def test_ensemble_missing_members_or_out_uri_is_400(client, tmp_path):
    assert client.post("/simulate_ensemble", json={"out_uri": str(tmp_path / "e.zarr")}).status_code == 400
    r = client.post("/simulate_ensemble", json={"members": [{"model": _DECAY}]})
    assert r.status_code == 400 and "out_uri" in r.json()["error"]


def test_ensemble_non_json_is_400(client):
    assert client.post("/simulate_ensemble", content=b"nope").status_code == 400


def test_ensemble_member_path_model_is_422(client, tmp_path):
    r = client.post("/simulate_ensemble", json={
        "members": [{"model": _DECAY}, {"model": "/etc/passwd"}],
        "out_uri": str(tmp_path / "e.zarr")})
    assert r.status_code == 422, r.text
    assert "does not read files" in r.json()["error"]


@pytest.mark.slow
@pytest.mark.skipif(not _HAS_ROADRUNNER, reason="roadrunner not installed")
def test_ensemble_runs_and_writes_zarr(client, tmp_path):
    out = tmp_path / "ens.zarr"
    r = client.post("/simulate_ensemble", json={
        "members": [{"model": _DECAY, "parameters": {"k": 0.1}},
                    {"model": _DECAY, "parameters": {"k": 0.2}}],
        "out_uri": str(out), "engine": "tellurium", "duration": 10, "interval": 1.0,
        "observables": ["S1", "S2"], "bogus": 1,
    })
    assert r.status_code == 200, r.text
    assert r.json()["n_members"] == 2
    assert out.exists()
