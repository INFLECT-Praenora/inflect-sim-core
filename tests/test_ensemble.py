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
