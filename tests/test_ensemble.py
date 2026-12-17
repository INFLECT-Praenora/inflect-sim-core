import numpy as np, xarray as xr, pytest
from viva_simulation_core import simulate_ensemble, EnsembleMember, EnsembleRequest

ANT = "S1 -> S2; k*S1\nk=0.1\nS1=10\nS2=0\n"   # simple decay, antimony

def test_serial_ensemble_writes_uq_zarr(tmp_path):
    out = str(tmp_path / "ens.zarr")
    members = [
        EnsembleMember(model=ANT, parameters={"k": 0.1}, metadata={"sample_id": "a"}),
        EnsembleMember(model=ANT, parameters={"k": 0.3}, metadata={"sample_id": "b"}),
        EnsembleMember(model=ANT, parameters={"k": 0.5}, metadata={"sample_id": "c"}),
    ]
    res = simulate_ensemble(members, EnsembleRequest(duration=10, interval=1, observables=["S1"]), out_uri=out)
    assert res.n_members == 3 and res.out_uri == out
    ds = xr.open_zarr(out)
    assert ds["S1"].dims == ("member", "time")
    assert ds.sizes["member"] == 3 and ds.sizes["time"] == 11
    np.testing.assert_allclose(ds["param_k"].values, [0.1, 0.3, 0.5])
    assert list(ds["sample_id"].values) == ["a", "b", "c"]
    assert bool(ds["ran"].values.all())
    # faster decay -> lower S1 at the end
    assert ds["S1"].isel(member=2, time=-1) < ds["S1"].isel(member=0, time=-1)

def test_failing_member_is_nan_not_fatal(tmp_path):
    out = str(tmp_path / "ens.zarr")
    members = [EnsembleMember(model=ANT), EnsembleMember(model="this is not a model")]
    res = simulate_ensemble(members, EnsembleRequest(duration=10, interval=1, observables=["S1"]), out_uri=out)
    ds = xr.open_zarr(out)
    assert bool(ds["ran"].isel(member=0)) and not bool(ds["ran"].isel(member=1))
    assert np.isnan(ds["S1"].isel(member=1).values).all()
    assert res.members[1]["error"]

def test_union_of_param_keys(tmp_path):
    out = str(tmp_path / "ens.zarr")
    members = [EnsembleMember(model=ANT, parameters={"k": 0.1}),
               EnsembleMember(model=ANT, parameters={"S1": 5.0})]
    simulate_ensemble(members, EnsembleRequest(duration=5, interval=1, observables=["S1"]), out_uri=out)
    ds = xr.open_zarr(out)
    assert "param_k" in ds.coords and "param_S1" in ds.coords
    assert np.isnan(ds["param_k"].isel(member=1))  # member 1 didn't set k

def test_empty_members_is_value_error(tmp_path):
    with pytest.raises(ValueError, match="at least one member"):
        simulate_ensemble([], EnsembleRequest(), out_uri=str(tmp_path / "e.zarr"))


def test_in_memory_mode_returns_dataset_and_writes_nothing(tmp_path, monkeypatch):
    # out_uri=None: no zarr written anywhere, the assembled (member x time) dataset
    # comes back on the result instead (the runtime allows a module no file I/O).
    monkeypatch.chdir(tmp_path)
    members = [
        EnsembleMember(model=ANT, parameters={"k": 0.1}, metadata={"sample_id": "a"}),
        EnsembleMember(model=ANT, parameters={"k": 0.5}, metadata={"sample_id": "b"}),
    ]
    res = simulate_ensemble(members, EnsembleRequest(duration=10, interval=1, observables=["S1"]),
                            out_uri=None)
    assert res.out_uri is None
    assert list(tmp_path.iterdir()) == []          # nothing written to disk
    ds = res.dataset
    assert isinstance(ds, xr.Dataset)
    assert ds["S1"].dims == ("member", "time")
    assert ds.sizes["member"] == 2 and ds.sizes["time"] == 11
    assert bool(ds["ran"].values.all())
    assert ds["S1"].isel(member=1, time=-1) < ds["S1"].isel(member=0, time=-1)
    assert res.n_members == 2 and len(res.members) == 2


def test_in_memory_matches_zarr(tmp_path):
    # the in-memory dataset is identical to what the zarr path would have written.
    members = [EnsembleMember(model=ANT, parameters={"k": 0.2}),
               EnsembleMember(model=ANT, parameters={"k": 0.4})]
    req = EnsembleRequest(duration=5, interval=1, observables=["S1"], max_workers=1)
    out = str(tmp_path / "ens.zarr")
    disk = simulate_ensemble(members, req, out_uri=out)
    mem = simulate_ensemble(members, req, out_uri=None)
    assert disk.dataset is None                    # zarr path does not hold the cube in memory
    np.testing.assert_allclose(xr.open_zarr(out)["S1"].values, mem.dataset["S1"].values)


# ---- constraint locks -------------------------------------------------------
import json, pickle, types
import viva_simulation_core.contract as _contract
from viva_simulation_core.ensemble import _run_member, EnsembleResult


def _fake_out(results):
    ver = types.SimpleNamespace(as_dict=lambda: {"ran": True, "finite": True, "admissible": None})
    return types.SimpleNamespace(results=results, wall_s=0.01, verification=ver)


def test_non_value_error_does_not_abort_ensemble(tmp_path, monkeypatch):
    real = _contract.simulate
    def flaky(model, request=None, **kw):
        if model == "BOOM":
            raise KeyError("boom")
        return real(model, request, **kw)
    monkeypatch.setattr(_contract, "simulate", flaky)
    out = str(tmp_path / "e.zarr")
    res = simulate_ensemble([EnsembleMember(model=ANT), EnsembleMember(model="BOOM")],
                            EnsembleRequest(duration=5, interval=1, observables=["S1"], max_workers=1), out_uri=out)
    ds = xr.open_zarr(out)
    assert bool(ds["ran"].isel(member=0)) and not bool(ds["ran"].isel(member=1))
    assert np.isnan(ds["S1"].isel(member=1).values).all()
    assert res.members[1]["error"] and "KeyError" in res.members[1]["error"]


def test_observables_none_derived_from_first_success(tmp_path, monkeypatch):
    outs = iter([_fake_out({"time": [0.0, 1.0], "A": [1.0, 2.0], "B": [3.0, 4.0]}),
                 _fake_out({"time": [0.0, 1.0], "A": [5.0, 6.0]})])
    monkeypatch.setattr(_contract, "simulate", lambda *a, **k: next(outs))
    out = str(tmp_path / "e.zarr")
    res = simulate_ensemble([EnsembleMember(model="x"), EnsembleMember(model="y")],
                            EnsembleRequest(duration=1, interval=1, observables=None, max_workers=1), out_uri=out)
    assert res.observables == ["A", "B"]
    ds = xr.open_zarr(out)
    assert "time" not in ds.data_vars
    assert np.isnan(ds["B"].isel(member=1).values).all()
    np.testing.assert_allclose(ds["A"].isel(member=1).values, [5.0, 6.0])


def test_non_finite_written_as_nan_and_flagged(tmp_path, monkeypatch):
    outs = iter([_fake_out({"time": [0.0, 1.0, 2.0], "A": [1.0, float("inf"), float("nan")]}),
                 _fake_out({"time": [0.0, 1.0, 2.0], "A": [1.0, 2.0, 3.0]})])
    monkeypatch.setattr(_contract, "simulate", lambda *a, **k: next(outs))
    out = str(tmp_path / "e.zarr")
    simulate_ensemble([EnsembleMember(model="x"), EnsembleMember(model="y")],
                      EnsembleRequest(duration=2, interval=1, observables=["A"], max_workers=1), out_uri=out)
    ds = xr.open_zarr(out)
    a0 = ds["A"].isel(member=0).values
    assert a0[0] == 1.0 and np.isnan(a0[1:]).all()
    assert not bool(ds["finite"].isel(member=0)) and bool(ds["finite"].isel(member=1))


def test_as_dict_is_json_serializable():
    r = EnsembleResult(out_uri="/x.zarr", n_members=np.int64(2), observables=["A"],
                       dims={"member": np.int64(2), "time": 3},
                       members=[{"wall_s": np.float64(0.5), "ran": np.bool_(True),
                                 "x": float("nan"), "y": float("inf"), "err": None}],
                       wall_s=np.float64(1.5), provenance={"p": (1, 2)})
    d = r.as_dict()
    json.dumps(d, allow_nan=False)
    assert d["members"][0]["x"] is None and d["members"][0]["y"] is None


def test_dataclasses_and_run_member_pickle():
    m = EnsembleMember(model=ANT, parameters={"k": 0.2}, metadata={"id": "a"})
    req = EnsembleRequest(duration=3, interval=1, observables=["S1"])
    assert pickle.loads(pickle.dumps(m)) == m and pickle.loads(pickle.dumps(req)) == req
    r = EnsembleResult("/x", 1, ["S1"], {"member": 1, "time": 4}, [], 0.1)
    assert pickle.loads(pickle.dumps(r)) == r
    assert pickle.loads(pickle.dumps(_run_member)) is _run_member
    row = _run_member(m, req)
    assert pickle.loads(pickle.dumps(row)) == row


@pytest.mark.parametrize("key", ["time", "member", "ran", "finite", "admissible", "S1"])
def test_reserved_metadata_key_rejected(tmp_path, key):
    with pytest.raises(ValueError, match=key):
        simulate_ensemble([EnsembleMember(model=ANT, metadata={key: "z"})],
                          EnsembleRequest(duration=3, interval=1, observables=["S1"]),
                          out_uri=str(tmp_path / "e.zarr"))


def test_parallel_matches_serial(tmp_path):
    members = [EnsembleMember(model=ANT, parameters={"k": k}) for k in (0.1, 0.2, 0.3, 0.4)]
    req = EnsembleRequest(duration=10, interval=1, observables=["S1"])
    a = tmp_path / "s.zarr"; b = tmp_path / "p.zarr"
    simulate_ensemble(members, EnsembleRequest(**{**req.__dict__, "max_workers": 1}), out_uri=str(a))
    simulate_ensemble(members, EnsembleRequest(**{**req.__dict__, "max_workers": 4}), out_uri=str(b))
    np.testing.assert_allclose(xr.open_zarr(a)["S1"].values, xr.open_zarr(b)["S1"].values)


# ---- final-review fixes -----------------------------------------------------
def test_missing_observable_clears_finite_flag(tmp_path, monkeypatch):
    outs = iter([_fake_out({"time": [0.0, 1.0], "A": [1.0, 2.0], "B": [3.0, 4.0]}),
                 _fake_out({"time": [0.0, 1.0], "A": [5.0, 6.0]})])
    monkeypatch.setattr(_contract, "simulate", lambda *a, **k: next(outs))
    out = str(tmp_path / "e.zarr")
    simulate_ensemble([EnsembleMember(model="x"), EnsembleMember(model="y")],
                      EnsembleRequest(duration=1, interval=1, observables=None, max_workers=1),
                      out_uri=out)
    ds = xr.open_zarr(out)
    assert np.isnan(ds["B"].isel(member=1).values).all()
    assert bool(ds["finite"].isel(member=0)) and not bool(ds["finite"].isel(member=1))


def test_uncoercible_result_is_contained(tmp_path, monkeypatch):
    outs = iter([_fake_out({"time": [0.0, 1.0], "A": [1.0, None]}),
                 _fake_out({"time": [0.0, 1.0], "A": [1.0, 2.0]})])
    monkeypatch.setattr(_contract, "simulate", lambda *a, **k: next(outs))
    out = str(tmp_path / "e.zarr")
    res = simulate_ensemble([EnsembleMember(model="x"), EnsembleMember(model="y")],
                            EnsembleRequest(duration=1, interval=1, observables=["A"], max_workers=1),
                            out_uri=out)
    ds = xr.open_zarr(out)
    assert not bool(ds["ran"].isel(member=0)) and bool(ds["ran"].isel(member=1))
    assert np.isnan(ds["A"].isel(member=0).values).all()
    assert res.members[0]["error"]


@pytest.mark.parametrize("kw", [{"interval": 0}, {"interval": -1}, {"duration": 0}])
def test_request_time_window_validated(kw):
    with pytest.raises(ValueError):
        EnsembleRequest(**kw)
