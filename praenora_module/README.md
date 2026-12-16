# simcore-predict: the Praenora predict step on inflect-sim-core

A Praenora module implementing the capability `pmp.predict@0.1.0`, the predict step of the
runtime's forecast workflow (`pmp.continuous-forecast`: propose → curate → predict). Each tick it:

1. takes the ensemble of candidate models (`candidates`, a `pmp.candidate-set`) and the latest
   data (`observations`, a `pmp.observation-batch`);
2. checks each model file against its sha256 and runs every model with inflect-sim-core
   (`simulate_ensemble`, in one process) from t = 0 to the window's end plus the horizon;
3. returns the forecasts (`predictions`, a `pmp.prediction-set`) from the window's end onward.
   These are the raw input for uncertainty quantification.

It's a thin wrapper: everything that simulates is in the library. The runtime can't load a Python
library as a workflow step; it loads modules, i.e. a manifest plus a class it calls.

> **Status: skeleton, 2026-12-16.** It works on the placeholder ensembles and passes its tests,
> but the message layout below is **provisional** until the team agrees the contract.

## Layout

| Path | What |
|---|---|
| `simcore_predict/core.py` | The work, as plain functions over the messages' data; no runtime needed |
| `simcore_predict/module.py` | The class the runtime calls (`praenora.sdk.Module`): documents in → `core.predict` → document out |
| `simcore-predict.pmm.json.in` | Manifest template: capability, parameter schema, features |
| `CMakeLists.txt` | Builds the module with the runtime's `praenora_add_python_module()` |
| `tests/` | Tests on the placeholder ensembles |
| `examples/ensgen-placeholder/` | **Placeholder** EnsGen ensembles (R1: 12 members, R3: 20); delete once EnsGen's propose module exists |

## Parameters

| Name | Default | Meaning |
|---|---|---|
| `horizon` | 10 | How far past the window's end to forecast, in the data's time unit |
| `output_interval` | 1 | Spacing of output times, in the data's time unit. The window's end must be a multiple of it, because the simulation grid starts at 0 |
| `engine` | `"tellurium"` | sim-core engine |
| `variables` | identity | `{variable_id: model species id}`. By default each observed `variable_id` is taken as a species id |
| `model_root` | `"."` | Directory that relative model `href`s are resolved against. Also accepted: absolute paths and `file://` URIs. Other URL schemes are refused |
| `time_scale` | 1 | Model time units per data time unit |

## Message layout (provisional)

**Inputs**
- `candidates`: `candidates[] {id, model {href, sha256}, parameters, status, origin, x-…}`.
  `parameters` are passed to sim-core as overrides.
- `observations`: needs `window.end`, `time_unit`, and rows of exactly one `series_id`.

**Output: `predictions`**
- `issued_at`: the window's end. `time_unit`: the observations'.
- `predictions[]`: one row per used member, variable and output time:
  `{series_id, variable_id, time, prediction_kind: "state", value, draw, x-candidate}`.
  `draw` is the member's position in `candidates`.
- `x-members[]`: every member, used or not, with `draw`, `id`, `ran`, `finite`, `admissible`,
  `error`, `used`, and the candidate's `x-` fields (e.g. `x-fitness`). A member that fails
  sim-core's checks (a solver failure, non-finite or inadmissible values) gives no rows, but is
  listed here, so UQ can see what was left out.
- `x-engine`.

There are no quantiles: computing those is UQ's job.

## Running the tests

From the repository root, with the library installed (`uv sync --extra tellurium --extra dev`):

```
uv run pytest praenora_module/tests -m "slow or not slow"
```

- The fast tests (parameters, hrefs, sha256 checks) also run in the repo's default `pytest`.
- The slow ones run tellurium.
- The module-class test also needs `praenora.sdk`. Put praenora-runtime's `python/` directory on
  `PYTHONPATH`; without it, that test is skipped.

## Building and running in the runtime

```
cmake -S praenora_module -B build/praenora_module -DCMAKE_PREFIX_PATH=<praenora-runtime prefix>
cmake --build build/praenora_module
```

This needs a runtime built with its Python environment (`PRAENORA_WITH_PYTHON_ENVIRONMENT`),
holding an inflect-sim-core that has `simulate_ensemble` (#58 or later), installed with `uv sync`
so the viva-tellurium pin applies. Add the build directory to the runtime's module path. On macOS
and Linux, run the step with `isolation: { mode: process }`.

## Still to do

- [ ] Agree the message layout (the contract); then add test vectors (`TEST_VECTORS vectors.json`).
- [ ] Switch to sim-core's in-memory ensemble result once it exists. For now the result goes
      through a temporary zarr store.
- [ ] A workflow definition and config for the harness: the placeholder's `candidates.json` as a
      `json-document` input → predict, later Ron's propose step.
- [ ] Build and run in TJ's harness; check the manifest against the runtime's validator.
