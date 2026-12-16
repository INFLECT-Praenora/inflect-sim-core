"""Tests of the predict module on the EnsGen placeholder ensembles.

Fast tests check parameters and model loading. Tests marked slow run tellurium through sim-core
(pytest -m slow); the module-class test also needs praenora.sdk (praenora-runtime's python/
directory on the path) and skips without it.
"""
import copy
import json
import os
import shutil

import pytest

from simcore_predict import core

HERE = os.path.dirname(os.path.abspath(__file__))
PLACEHOLDER = os.path.join(HERE, "..", "examples", "ensgen-placeholder")


def load(problem):
    root = os.path.join(PLACEHOLDER, problem)
    with open(os.path.join(root, "candidates.json")) as f:
        candidates = json.load(f)
    with open(os.path.join(root, "observations.json")) as f:
        observations = json.load(f)
    return root, candidates, observations


def subset(candidates, ids):
    out = copy.deepcopy(candidates)
    out["candidates"] = [c for c in out["candidates"] if c["id"] in ids]
    return out


def test_parameters_defaults_and_checks():
    p = core.parameters(None)
    assert p["horizon"] == 10.0 and p["engine"] == "tellurium" and p["variables"] is None
    for bad in ({"horizon": 0}, {"output_interval": -1}, {"time_scale": True}, {"engine": ""},
                {"variables": {}}, {"variables": {"A": 1}}, {"nope": 1}):
        with pytest.raises(core.PredictError):
            core.parameters(bad)


def test_href_forms(tmp_path):
    assert core.resolve_href("members/a.ant", "/root") == os.path.join("/root", "members/a.ant")
    assert core.resolve_href("/abs/a.ant", "/root") == "/abs/a.ant"
    assert core.resolve_href("file:///abs/my%20a.ant", "/root") == "/abs/my a.ant"
    with pytest.raises(core.PredictError):
        core.resolve_href("https://example.org/a.ant", "/root")


def test_models_are_checked_against_sha256(tmp_path):
    root, candidates, _ = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    shutil.copytree(os.path.join(root, "members"), tmp_path / "members")
    assert len(core.load_models(one, str(tmp_path))) == 1
    href = one["candidates"][0]["model"]["href"]
    with open(tmp_path / href, "a") as f:
        f.write("\n// edited\n")
    with pytest.raises(core.PredictError, match="sha256"):
        core.load_models(one, str(tmp_path))


@pytest.mark.slow
def test_r1_forecast_rows():
    root, candidates, observations = load("r1")
    ids = [c["id"] for c in candidates["candidates"][:3]]
    data = core.predict(subset(candidates, set(ids)), observations,
                        {"horizon": 10.0, "output_interval": 0.5, "model_root": root})
    assert data["issued_at"] == 20.0 and data["time_unit"] == "min"
    assert [m["id"] for m in data["x-members"]] == ids and all(m["used"] for m in data["x-members"])
    times = sorted({r["time"] for r in data["predictions"]})
    assert times[0] == 20.0 and times[-1] == 30.0 and len(times) == 21
    assert len(data["predictions"]) == 3 * 3 * 21  # members x variables x times
    assert {r["draw"] for r in data["predictions"]} == {0, 1, 2}
    # At the window's end every member sits on the data (EnsGen fitted them to RMS <= 0.1).
    last = {r["variable_id"]: r["value"] for r in observations["observations"] if r["time"] == 20.0}
    for r in data["predictions"]:
        if r["time"] == 20.0:
            assert abs(r["value"] - last[r["variable_id"]]) < 0.5
    json.dumps(data, allow_nan=False)  # the runtime must be able to write it


@pytest.mark.slow
def test_failed_member_is_listed_not_predicted():
    root, candidates, observations = load("r3")
    failing, good = "r3-r3_b-02", "r3-r3_a-00"  # r3_b-02 fails at t ~ 21.6 (see the README)
    data = core.predict(subset(candidates, {failing, good}), observations,
                        {"horizon": 20.0, "output_interval": 1.0, "model_root": root})
    by_id = {m["id"]: m for m in data["x-members"]}
    assert by_id[good]["used"] and not by_id[failing]["used"]
    assert by_id[failing]["error"]
    assert {r["x-candidate"] for r in data["predictions"]} == {good}
    assert {r["variable_id"] for r in data["predictions"]} == {"Drug_blood", "Cyt_tissue"}


@pytest.mark.slow
def test_module_class_through_the_sdk_test_kit():
    testing = pytest.importorskip("praenora.sdk.testing")
    from simcore_predict.module import Predict

    root, candidates, observations = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    driver = testing.ModuleDriver(Predict, {"horizon": 2.0, "output_interval": 1.0,
                                            "model_root": root},
                                  step="predict", capability={"id": "pmp.predict", "version": "0.1.0"},
                                  time={"unit": "min", "start": 0.0, "period": 20.0})
    driver.create()
    driver.initialize()
    result = driver.invoke({"candidates": one, "observations": observations}, tick=0)
    rows = result["outputs"]["predictions"]["data"]["predictions"]
    assert len(rows) == 3 * 3  # one member x three variables x times 20, 21, 22
    assert driver.adapter is not None
    driver.finalize()
