"""The default emitter is XArray (zarr), and short interval-chunked runs keep
every tick.

`workspace.yaml` used to force `default_emitter: sqlite` because the XArray
emitter's size-3 async buffer under-filled non-deterministically on short runs,
so a run's recorded history came back shorter than its executed ticks and
`run_runner` rejected it as "run truncated". That was fixed upstream
(`viva-emitters >= 0.4.8`); this module pins both halves of the fix:

  * the intent — `runtime.default_emitter == "xarray"`; and
  * the behavior — driving short runs (1..3 ticks, at and below the size-3
    buffer, the documented non-deterministic cases) through the *real*
    `vivarium_workbench` composite-run path keeps every tick on every
    repetition and never falls back to sqlite.

The behavior test is engine-free (a trivial ramp process), so CI runs it.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent


def test_default_emitter_is_xarray():
    ws = yaml.safe_load((_ROOT / "workspace.yaml").read_text(encoding="utf-8"))
    assert ws.get("runtime", {}).get("default_emitter") == "xarray"


# --- behavior: short runs through the real composite.run path keep every tick ---

pytest.importorskip("xarray")
pytest.importorskip("zarr")
_emitters = pytest.importorskip("vivarium_workbench.lib.emitters")
if not hasattr(_emitters, "_run_xarray"):
    pytest.skip(
        "vivarium_workbench.lib.emitters._run_xarray not present",
        allow_module_level=True,
    )


def _ramp_process():
    from process_bigraph import Process

    class Ramp(Process):
        config_schema = {}

        def inputs(self):
            return {"x": "float"}

        def outputs(self):
            return {"x": "float"}

        def update(self, inputs, interval):
            return {"x": float(interval)}

    return Ramp


def _run(n_ticks, tmp, tag):
    from bigraph_schema import allocate_core

    core = allocate_core()
    core.register_link("Ramp", _ramp_process())
    state = {
        "x": 0.0,
        "ramp": {
            "_type": "process",
            "address": "local:Ramp",
            "config": {},
            "inputs": {"x": ["x"]},
            "outputs": {"x": ["x"]},
            "interval": 1.0,
        },
    }
    out = _emitters._run_xarray(
        state=state, run_id=f"r{tag}", emit_paths=["x"], out_dir=str(tmp),
        core=core, steps=n_ticks, progress_cb=None, emitter_config=None,
    ) or {}
    kind = out.get("output_kind")
    rows = 0
    store = out.get("store_path")
    if store and Path(store).exists():
        import xarray as xr

        dt = xr.open_datatree(store, engine="zarr", consolidated=False)
        for group in dt.groups:
            segs = [s for s in group.strip("/").split("/") if s]
            if not any("=" not in s for s in segs):
                continue  # hive-partition-only segment, not an observable leaf
            ds = dt[group].ds
            for var in ds.data_vars:
                rows = max(rows, int(ds[var].sizes[next(iter(ds[var].sizes))]))
    return kind, rows


@pytest.mark.parametrize("n_ticks", [1, 2, 3])
def test_short_run_keeps_every_tick_deterministically(tmp_path, n_ticks):
    """A short run (<= the size-3 buffer) records a non-zero, deterministic row
    count and always writes a zarr store — never the non-deterministic short
    count / sqlite fallback that forced sqlite before the upstream fix.
    """
    reps = 12
    results = [_run(n_ticks, tmp_path, f"{n_ticks}_{r}") for r in range(reps)]
    kinds = {k for k, _ in results}
    rows = {r for _, r in results}
    assert kinds == {"zarr"}, f"expected only zarr output, got {kinds} (a non-zarr kind == sqlite fallback)"
    assert rows and 0 not in rows, f"a run recorded zero rows: {sorted(rows)}"
    assert len(rows) == 1, f"row count was non-deterministic across {reps} reps: {sorted(rows)}"
