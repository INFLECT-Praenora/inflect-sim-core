"""Tests of the predict module on the EnsGen placeholder ensembles.

Fast tests check parameters and model loading. Tests marked slow run tellurium through sim-core
(pytest -m slow); the module-class test also needs praenora.sdk (praenora-runtime's python/
directory on the path) and skips without it.
"""
import base64
import copy
import hashlib
import json
import os
from urllib.parse import quote

import pytest

from simcore_predict import core

HERE = os.path.dirname(os.path.abspath(__file__))
PLACEHOLDER = os.path.join(HERE, "..", "examples", "ensgen-placeholder")
VECTORS = os.path.join(HERE, "..", "vectors.json")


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
    assert p["output_dir"] == "simcore-forecast-out" and p["rows"] == "none"  # zarr by reference
    for bad in ({"horizon": 0}, {"output_interval": -1}, {"time_scale": True}, {"engine": ""},
                {"variables": {}}, {"variables": {"A": 1}}, {"nope": 1}, {"model_root": "."},
                {"output_dir": ""},
                {"rows": "some"}, {"output_dir": None}):  # no store and no rows: no forecasts
        with pytest.raises(core.PredictError):
            core.parameters(bad)
    assert core.parameters({"rows": "all", "output_dir": None})["output_dir"] is None


def test_store_names():
    assert core.store_name("r3", 20.0) == "r3-issued-20.zarr.zip"
    assert core.store_name("patient 7/a", 1.5) == "patient_7_a-issued-1.5.zarr.zip"


def test_only_inline_models_are_read(tmp_path):
    """Members travel in the message; file paths and other URIs are refused, even when the file
    exists (the module reads no files)."""
    root, candidates, _ = load("r1")
    member = copy.deepcopy(candidates["candidates"][0])
    path = os.path.join(root, "members", member["id"] + ".ant")
    assert os.path.isfile(path)
    for href in ("members/%s.ant" % member["id"], os.path.abspath(path),
                 "file://" + os.path.abspath(path), "https://example.org/a.ant", ""):
        member["model"]["href"] = href
        with pytest.raises(core.PredictError, match="model.href"):
            core.load_models({"candidates": [member]})


def test_placeholder_is_self_contained():
    for problem in ("r1", "r3"):
        root, candidates, _ = load(problem)
        models = core.load_models(candidates)
        assert all(c["model"]["href"].startswith("data:") for c in candidates["candidates"])
        for c, text in models:  # the readable copies say the same
            with open(os.path.join(root, "members", c["id"] + ".ant")) as f:
                assert f.read() == text


def test_models_are_checked_against_sha256():
    _, candidates, _ = load("r1")
    member = copy.deepcopy(candidates["candidates"][0])
    [(_, text)] = core.load_models({"candidates": [member]})
    member["model"]["href"] = "data:," + quote(text + "\n// edited\n")
    with pytest.raises(core.PredictError, match="sha256"):
        core.load_models({"candidates": [member]})


def test_data_uri_forms():
    _, candidates, _ = load("r1")
    member = copy.deepcopy(candidates["candidates"][0])
    [(_, text)] = core.load_models({"candidates": [member]})
    for href in ("data:text/plain;base64," + base64.b64encode(text.encode()).decode(),
                 "data:," + quote(text)):
        member["model"]["href"] = href
        [(_, loaded)] = core.load_models({"candidates": [member]})
        assert loaded == text
    member["model"]["href"] = "data:;base64,@@@"
    with pytest.raises(core.PredictError, match="base64"):
        core.load_models({"candidates": [member]})


def test_vectors_file_is_well_formed():
    with open(VECTORS) as f:
        vectors = json.load(f)
    assert vectors["kind"] == "module-test-vectors"
    [case] = vectors["cases"]
    assert case["capability"] == {"id": "pmp.predict", "version": "0.1.0"}
    [tick] = case["ticks"]
    assert set(tick["inputs"]) == {"candidates", "observations"}
    assert set(tick["expect"]["outputs"]) == {"predictions"}
    # Self-contained: the model travels in the message, so the checks need no files.
    assert all(c["model"]["href"].startswith("data:") for c in tick["inputs"]["candidates"]["candidates"])


@pytest.mark.slow
def test_vectors_match_the_current_output():
    """The expected output in vectors.json is what the module gives now (within the file's
    tolerance); regenerate with make_vectors.py after an intended change."""
    with open(VECTORS) as f:
        [case] = json.load(f)["cases"]
    [tick] = case["ticks"]
    got = core.predict(tick["inputs"]["candidates"], tick["inputs"]["observations"], case["parameters"])
    want = tick["expect"]["outputs"]["predictions"]
    tol = tick["expect"]["tolerance"]

    def close(a, b):
        if isinstance(a, dict):
            return isinstance(b, dict) and a.keys() == b.keys() and all(close(a[k], b[k]) for k in a)
        if isinstance(a, list):
            return isinstance(b, list) and len(a) == len(b) and all(close(x, y) for x, y in zip(a, b))
        if isinstance(a, float) and isinstance(b, (int, float)):
            return abs(a - b) <= tol["absolute"] + tol["relative"] * abs(b)
        return a == b

    assert close(got, want)


@pytest.mark.slow
def test_r1_forecast_rows():
    root, candidates, observations = load("r1")
    ids = [c["id"] for c in candidates["candidates"][:3]]
    data = core.predict(subset(candidates, set(ids)), observations,
                        {"horizon": 10.0, "output_interval": 0.5,
                         "rows": "all", "output_dir": None})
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
                        {"horizon": 20.0, "output_interval": 1.0,
                         "rows": "all", "output_dir": None})
    by_id = {m["id"]: m for m in data["x-members"]}
    assert by_id[good]["used"] and not by_id[failing]["used"]
    assert by_id[failing]["error"]
    assert {r["x-candidate"] for r in data["predictions"]} == {good}
    assert {r["variable_id"] for r in data["predictions"]} == {"Drug_blood", "Cyt_tissue"}


@pytest.mark.slow
def test_kept_store_is_referenced_repeatable_and_readable(tmp_path):
    """With output_dir the ensemble is kept as a zarr zip store; the message references it by href
    and sha256; identical runs give a byte-identical file; and the store holds what the rows say."""
    import xarray as xr
    import zarr

    root, candidates, observations = load("r3")
    ids = {"r3-r3_a-00", "r3-r3_a-01", "r3-r3_b-02"}  # r3_b-02 fails at t ~ 21.6 (see the README)
    params = {"horizon": 4.0, "output_interval": 1.0, "rows": "all"}
    first = core.predict(subset(candidates, ids), observations,
                         dict(params, output_dir=str(tmp_path / "a")))
    second = core.predict(subset(candidates, ids), observations,
                          dict(params, output_dir=str(tmp_path / "b")))

    ref = first["x-ensemble"]
    assert ref["href"] == str(tmp_path / "a" / "r3-issued-20.zarr.zip")
    assert ref["format"] == "zarr-zip" and ref["members"] == 3
    assert ref["variables"] == {"Drug_blood": "Drug_blood", "Cyt_tissue": "Cyt_tissue"}
    with open(ref["href"], "rb") as f:
        data = f.read()
    assert hashlib.sha256(data).hexdigest() == ref["sha256"]
    with open(second["x-ensemble"]["href"], "rb") as f:
        assert f.read() == data  # byte-identical: no clock time, fixed zip metadata
    assert second["x-ensemble"]["sha256"] == ref["sha256"]

    ds = xr.open_zarr(zarr.storage.ZipStore(ref["href"], mode="r")).load()
    assert ds.sizes["member"] == 3 and "created_at" not in ds.attrs
    assert list(ds["ran"].values) == [m["ran"] for m in first["x-members"]]
    for r in first["predictions"]:  # every row is in the store, at the same member and time
        k = int(round(r["time"]))
        assert float(ds[r["variable_id"]].values[r["draw"], k]) == r["value"]
    json.dumps(first, allow_nan=False)


@pytest.mark.slow
def test_defaults_hand_off_by_reference(tmp_path, monkeypatch):
    """With the defaults (rows: none, output_dir: simcore-forecast-out) the message carries only the
    store's reference, and the store lands in simcore-forecast-out under the working directory."""
    root, candidates, observations = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    monkeypatch.chdir(tmp_path)
    data = core.predict(one, observations, {"horizon": 2.0})
    assert data["x-ensemble"]["href"] == os.path.join("simcore-forecast-out", "r1-issued-20.zarr.zip")
    assert data["predictions"] == [] and os.path.isfile(data["x-ensemble"]["href"])
    assert [m["used"] for m in data["x-members"]] == [True]


@pytest.mark.slow
def test_module_class_through_the_sdk_test_kit():
    testing = pytest.importorskip("praenora.sdk.testing")
    from simcore_predict.module import Predict

    root, candidates, observations = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    driver = testing.ModuleDriver(Predict, {"horizon": 2.0, "output_interval": 1.0,
                                            "rows": "all",
                                            "output_dir": None},
                                  step="predict", capability={"id": "pmp.predict", "version": "0.1.0"},
                                  time={"unit": "min", "start": 0.0, "period": 20.0})
    driver.create()
    driver.initialize()
    result = driver.invoke({"candidates": one, "observations": observations}, tick=0)
    rows = result["outputs"]["predictions"]["data"]["predictions"]
    assert len(rows) == 3 * 3  # one member x three variables x times 20, 21, 22
    assert driver.adapter is not None
    driver.finalize()
