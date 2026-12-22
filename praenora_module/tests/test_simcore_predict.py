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
    assert p["output_from"] == "window_end"
    # Solver knobs default to the previous fixed configuration.
    assert p["rtol"] == 1e-6 and p["atol"] == 1e-10
    assert p["max_steps"] is None and p["integrator"] == "cvode"
    for bad in ({"horizon": 0}, {"output_interval": -1}, {"time_scale": True}, {"engine": ""},
                {"variables": {}}, {"variables": {"A": 1}}, {"nope": 1}, {"model_root": "."},
                {"output_dir": "out"}, {"rows": "all"},  # the module keeps no store
                {"output_from": "nope"}, {"output_from": "window_middle"}, {"output_from": 1},
                {"rtol": 0}, {"atol": -1e-9}, {"max_steps": 0}, {"max_steps": 1.5},
                {"max_steps": True}, {"integrator": ""}, {"integrator": 1}):
        with pytest.raises(core.PredictError):
            core.parameters(bad)


def test_solver_knobs_pass_validation():
    p = core.parameters({"rtol": 1e-4, "atol": 1e-8, "max_steps": 50000, "integrator": "gillespie"})
    assert p["rtol"] == 1e-4 and p["atol"] == 1e-8
    assert p["max_steps"] == 50000 and p["integrator"] == "gillespie"


def test_window_start_needs_an_aligned_start_before_running():
    """output_from='window_start' validates the window before any engine runs: it needs the
    window start, and the start must be a whole number of output_interval steps before the end."""
    _, candidates, observations = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    no_start = copy.deepcopy(observations)
    no_start["window"] = {"end": observations["window"]["end"]}  # window start omitted
    with pytest.raises(core.PredictError, match="window start"):
        core.predict(one, no_start, {"output_from": "window_start"})
    off_grid = copy.deepcopy(observations)
    off_grid["window"] = {"start": 0.3, "end": 20.0}  # 0.3 is not 20.0 minus whole 1.0 steps
    with pytest.raises(core.PredictError, match="output_interval"):
        core.predict(one, off_grid, {"output_from": "window_start", "output_interval": 1.0})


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


HREF_CASES = os.path.join(HERE, "href_cases.json")


def _href_cases():
    with open(HREF_CASES) as f:
        return json.load(f)["cases"]


@pytest.mark.parametrize("case", _href_cases(), ids=lambda c: c["name"])
def test_href_cases_of_the_runtime(case):
    """The runtime's shared cases for praenora.sdk.read_href (tests/href_cases.json, copied from
    praenora-runtime tests/fixtures/hrefs/cases.json, PR #73 at 495ffa8). For a data: URI and for
    an invalid href the module answers as read_href does; a valid relative path, which read_href
    reads below the work root, the module refuses with UNSUPPORTED, since it reads no files."""
    href = case["href"]
    sha256 = case.get("sha256")
    if sha256 is None:
        text = case["expect"].get("text", "")
        sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    kwargs = {"max_bytes": case["max_bytes"]} if "max_bytes" in case else {}
    if not href.startswith("data:") and core._relative_path(href):
        expected = {"status": "UNSUPPORTED"}
    else:
        expected = case["expect"]
    if "text" in expected:
        assert core.read_model(href, sha256, **kwargs) == expected["text"].encode("utf-8")
    else:
        with pytest.raises(core.PredictError) as e:
            core.read_model(href, sha256, **kwargs)
        assert e.value.status == expected["status"]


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
                        {"horizon": 10.0, "output_interval": 0.5})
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
def test_r1_window_start_includes_the_fitted_window():
    """output_from='window_start' adds the trajectory over the observation window, from its start,
    without moving issued_at (the window's end). The fitted members track the data there."""
    import math as _math

    root, candidates, observations = load("r1")
    ids = [c["id"] for c in candidates["candidates"][:3]]
    data = core.predict(subset(candidates, set(ids)), observations,
                        {"horizon": 10.0, "output_interval": 0.5, "output_from": "window_start"})
    assert data["issued_at"] == 20.0 and data["time_unit"] == "min"  # unchanged
    times = sorted({r["time"] for r in data["predictions"]})
    assert times[0] == 0.0 and times[-1] == 30.0 and len(times) == 61  # 0 .. 30 step 0.5
    assert len(data["predictions"]) == 3 * 3 * 61  # members x variables x times
    # Rows split into the fitted window (time < issued_at) and the forecast (time >= issued_at).
    assert any(r["time"] < data["issued_at"] for r in data["predictions"])
    assert any(r["time"] >= data["issued_at"] for r in data["predictions"])
    # Over the window the fitted members track the data (EnsGen fitted them to RMS <= 0.1).
    obs = {(r["variable_id"], r["time"]): r["value"] for r in observations["observations"]}
    errs = [r["value"] - obs[(r["variable_id"], r["time"])]
            for r in data["predictions"] if (r["variable_id"], r["time"]) in obs]
    assert len(errs) == 3 * 3 * 21  # matched at the integer observation times
    assert _math.sqrt(sum(e * e for e in errs) / len(errs)) < 0.2
    json.dumps(data, allow_nan=False)


@pytest.mark.slow
def test_failed_member_is_listed_not_predicted():
    root, candidates, observations = load("r3")
    failing, good = "r3-r3_b-02", "r3-r3_a-00"  # r3_b-02 fails at t ~ 21.6 (see the README)
    data = core.predict(subset(candidates, {failing, good}), observations,
                        {"horizon": 20.0, "output_interval": 1.0})
    by_id = {m["id"]: m for m in data["x-members"]}
    assert by_id[good]["used"] and not by_id[failing]["used"]
    assert by_id[failing]["error"]
    assert {r["x-candidate"] for r in data["predictions"]} == {good}
    assert {r["variable_id"] for r in data["predictions"]} == {"Drug_blood", "Cyt_tissue"}


@pytest.mark.slow
def test_no_files_are_written(tmp_path, monkeypatch):
    """The step touches no disk: the working directory and the temporary directory stay empty."""
    import tempfile

    _, candidates, observations = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    work, tmp = tmp_path / "work", tmp_path / "tmp"
    work.mkdir()
    tmp.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp))
    data = core.predict(one, observations, {"horizon": 2.0})
    assert len(data["predictions"]) == 3 * 3
    assert list(work.iterdir()) == [] and list(tmp.iterdir()) == []


def test_no_module_level_mutable_state():
    """The runtime forbids global mutable state: the module's own globals are constants (numbers,
    strings, compiled patterns, frozen sets, the defaults dict it only copies) or code."""
    import types

    allowed = (int, float, str, bytes, bool, type(None), frozenset, tuple, type(core._SHA256),
               types.ModuleType, types.FunctionType, type)
    for name, value in vars(core).items():
        if name.startswith("__") or name == "DEFAULTS":
            continue
        assert isinstance(value, allowed), "core.%s is %s" % (name, type(value).__name__)
    before = dict(core.DEFAULTS)
    core.parameters({"horizon": 3.0})
    assert core.DEFAULTS == before


@pytest.mark.slow
def test_module_class_through_the_sdk_test_kit():
    testing = pytest.importorskip("praenora.sdk.testing")
    from simcore_predict.module import Predict

    root, candidates, observations = load("r1")
    one = subset(candidates, {candidates["candidates"][0]["id"]})
    driver = testing.ModuleDriver(Predict, {"horizon": 2.0, "output_interval": 1.0},
                                  step="predict", capability={"id": "pmp.predict", "version": "0.1.0"},
                                  time={"unit": "min", "start": 0.0, "period": 20.0})
    driver.create()
    driver.initialize()
    result = driver.invoke({"candidates": one, "observations": observations}, tick=0)
    rows = result["outputs"]["predictions"]["data"]["predictions"]
    assert len(rows) == 3 * 3  # one member x three variables x times 20, 21, 22
    assert driver.adapter is not None
    driver.finalize()
