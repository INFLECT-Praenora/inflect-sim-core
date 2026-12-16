# simcore-predict: the Praenora predict step on inflect-sim-core

A Praenora module implementing the capability `pmp.predict@0.1.0`, the predict step of the
runtime's forecast workflow (`pmp.continuous-forecast`: propose → curate → predict). Each tick it:

1. takes the ensemble of candidate models (`candidates`, a `pmp.candidate-set`) and the latest
   data (`observations`, a `pmp.observation-batch`);
2. checks each model file against its sha256 and runs every model with inflect-sim-core
   (`simulate_ensemble`, in one process) from t = 0 to the window's end plus the horizon;
3. keeps the whole ensemble as a zarr zip store (by default in `simcore-forecast-out/`) and
   returns a `pmp.prediction-set` whose `x-ensemble` field references it (`href` + `sha256`).
   That store is the raw input for uncertainty quantification. With `rows: "all"` the message
   also carries the forecasts as JSON rows, from the window's end onward.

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
| `CMakeLists.txt` | Builds the module with the runtime's `praenora_add_python_module()`, test vectors included |
| `vectors.json` | Test vectors for `praenora modules check`: one R1 member, inputs and expected output |
| `make_vectors.py` | Regenerates `vectors.json` from the placeholder |
| `tests/` | Tests on the placeholder ensembles |
| `examples/ensgen-placeholder/` | **Placeholder** EnsGen ensembles (R1: 12 members, R3: 20); delete once EnsGen's propose module exists |

## Parameters

| Name | Default | Meaning |
|---|---|---|
| `horizon` | 10 | How far past the window's end to forecast, in the data's time unit |
| `output_interval` | 1 | Spacing of output times, in the data's time unit. The window's end must be a multiple of it, because the simulation grid starts at 0 |
| `engine` | `"tellurium"` | sim-core engine |
| `variables` | identity | `{variable_id: model species id}`. By default each observed `variable_id` is taken as a species id |
| `model_root` | `"."` | Directory that relative model `href`s are resolved against. Also accepted: absolute paths, `file://` URIs, and `data:` URIs carrying the model inside the message (base64 or percent-encoded). Other URL schemes are refused |
| `time_scale` | 1 | Model time units per data time unit |
| `output_dir` | `"simcore-forecast-out"` | Keep the ensemble as `<output_dir>/<series>-issued-<time>.zarr.zip` and reference it in `x-ensemble`. A relative path is relative to the process's working directory (where the runtime was started), and so is the `href` in the message. `null` keeps no store (needs `rows: "all"`) |
| `rows` | `"none"` | `"none"`: no JSON rows; the store is the hand-off to UQ. `"all"`: also one JSON row per member, variable and time |

## Message layout (provisional)

**Inputs**
- `candidates`: `candidates[] {id, model {href, sha256}, parameters, status, origin, x-…}`.
  `parameters` are passed to sim-core as overrides.
- `observations`: needs `window.end`, `time_unit`, and rows of exactly one `series_id`.

**Output: `predictions`**
- `issued_at`: the window's end. `time_unit`: the observations'.
- `predictions[]` (empty unless `rows: "all"`): one row per used member, variable and output time:
  `{series_id, variable_id, time, prediction_kind: "state", value, draw, x-candidate}`.
  `draw` is the member's position in `candidates`.
- `x-members[]`: every member, used or not, with `draw`, `id`, `ran`, `finite`, `admissible`,
  `error`, `used`, and the candidate's `x-` fields (e.g. `x-fitness`). A member that fails
  sim-core's checks (a solver failure, non-finite or inadmissible values) gives no rows, but is
  listed here, so UQ can see what was left out.
- `x-engine`.
- `x-ensemble` (unless `output_dir` is null): `{href, sha256, format: "zarr-zip", variables, time_scale,
  members}`. `variables` maps each `variable_id` to the species name used in the store.

There are no quantiles: computing those is UQ's job.

## The ensemble store (the hand-off to UQ)

- **What it holds:** sim-core's ensemble dataset: one variable per species, dimensions
  (`member`, `time`), for every member, failed ones as NaN. It covers the whole run, from model
  time 0 to the horizon's end, so it also includes the fitted period. Alongside are each member's
  parameters, metadata and `ran` / `finite` / `admissible` flags.
- **One file per tick:** `<series>-issued-<window end>.zarr.zip`. It's written under a temporary
  name and renamed when complete.
- **Repeatable:** identical runs give a byte-identical file, so the `sha256` in the message is
  stable and the runtime's determinism check holds. The module drops sim-core's `created_at`
  attribute (the clock time of the run) and zips with fixed metadata: entries sorted, stored
  uncompressed (zarr's chunks are compressed already), fixed timestamps.
- **Reading it, without unzipping:**
  ```python
  import xarray as xr, zarr
  ds = xr.open_zarr(zarr.storage.ZipStore(href, mode="r"))
  ```
- **What it saves:** for the full R3 placeholder (20 members, forecast to t = 40), the store is
  24 KB, against 130 KB of JSON rows. With `rows: none`, the message is about 5 KB. JSON rows grow
  by about 170 bytes per member, variable and time, and a module's output is capped at 256 MiB.
- **Not managed by the runtime:** the runtime records and replays messages, not the store. Keep
  the files for as long as runs may be replayed or checked, and keep `output_dir` outside the run's
  managed `outputs/` folder.

## Running the tests

From the repository root, with the library installed (`uv sync --extra tellurium --extra dev`):

```
uv run pytest praenora_module/tests -m "slow or not slow"
```

- The fast tests (parameters, hrefs, sha256 checks, store names) also run in the repo's default
  `pytest`.
- The slow ones run tellurium.
- The module-class test also needs `praenora.sdk`. Put praenora-runtime's `python/` directory on
  `PYTHONPATH`; without it, that test is skipped.

## Test vectors

`vectors.json` is the input to the runtime's contract checks (`praenora modules check`). It holds
one case: one R1 member, forecast to t = 20, 21, 22, with the expected prediction set and a
tolerance (relative 1e-6, absolute 1e-9). The case sets `rows: "all"` and `output_dir: null`, so it
writes no files into the checker's working directory and its expected output shows the values. The checks run the case through the built module, check
the result against `pmp.prediction-set`, compare it with the expected output, and run it again on a
fresh instance to check that it's byte-identical.

- The member's model travels in the message as a `data:` URI. The checks run in a working directory
  the module can't know, so a relative path wouldn't resolve.
- The file was generated by `make_vectors.py`; don't edit it by hand.
- The inputs and the expected output have been validated against the runtime's message schemas and
  the vectors schema.
- After an intended change to the layout, the placeholder, sim-core or RoadRunner, run
  `python praenora_module/make_vectors.py`. Check the printed values by eye (the first row of each
  variable should sit near the data at t = 20), then commit the new file.
- `test_vectors_match_the_current_output` fails when the output drifts beyond the tolerance.

## Building and running in the runtime

```
cmake -S praenora_module -B build/praenora_module -DCMAKE_PREFIX_PATH=<praenora-runtime prefix>
cmake --build build/praenora_module
```

This needs a runtime built with its Python environment (`PRAENORA_WITH_PYTHON_ENVIRONMENT`),
holding an inflect-sim-core that has `simulate_ensemble` (#58 or later), installed with `uv sync`
so the viva-tellurium pin applies. Add the build directory to the runtime's module path. On macOS
and Linux, run the step with `isolation: { mode: process }`. Then check the built module:

```
praenora modules check build/praenora_module/simcore-predict/simcore-predict.pmm.json
```

The exact path depends on the helper's output directory (by default `<binary dir>/<name>`).

## Still to do

- [x] Test vectors (`vectors.json`, wired in with `TEST_VECTORS`).
- [ ] Agree the message layout (the contract); regenerate the vectors if it changes.
- [x] Zarr hand-off, the default: the ensemble is kept as a repeatable zarr zip store in
      `simcore-forecast-out/`, referenced in `x-ensemble` (`href` + `sha256`), with no JSON rows
      unless `rows: "all"`.
- [ ] Agree the hand-off with TJ and the UQ owner:
  - zarr by reference as the default output (as implemented);
  - where the stores live, and for how long;
  - whether `x-ensemble` stays an `x-` field or becomes a message type in the runtime's catalog.
- [ ] sim-core: an option to leave out `created_at`, and to keep numeric member metadata (e.g.
      `x-fitness`) as numbers. For now the module drops `created_at` itself, and metadata arrives
      in the store as text.
- [ ] A workflow definition and config for the harness: the placeholder's `candidates.json` as a
      `json-document` input → predict, later Ron's propose step.
- [ ] Build and run in TJ's harness; check the manifest against the runtime's validator.
