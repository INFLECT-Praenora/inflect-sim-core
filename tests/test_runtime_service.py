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
