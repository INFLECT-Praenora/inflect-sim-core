# simcore-predict: the Praenora predict step on inflect-sim-core

A Praenora module implementing the capability `pmp.predict@0.1.0`, the predict step of the
runtime's forecast workflow (`pmp.continuous-forecast`: propose → curate → predict). Each tick it:

1. takes the ensemble of candidate models (`candidates`, a `pmp.candidate-set`) and the latest
   data (`observations`, a `pmp.observation-batch`);
2. decodes each member's model from the message and checks it against its sha256;
3. runs every member with inflect-sim-core, from t = 0 to the window's end plus the horizon;
4. returns a `pmp.prediction-set` with one row per used member, variable and output time, from the
   window's end onward, plus every member's run flags. Those rows are the raw input for
   uncertainty quantification.

It's a thin wrapper: everything that simulates is in the library. The runtime can't load a Python
library as a workflow step; it loads modules, i.e. a manifest plus a class it calls.

> **Status, 2026-12-17:** works on the placeholder ensembles and passes its tests, in the current
> sim-core environment and in a copy of the v0.3.0 runtime's (praenora-runtime-pyenv 0.1.0).
> The message layout below is **provisional** until the team agrees the contract.

## The runtime's rules this module follows

The runtime's module developer guide (`main`, "Determinism and portability") allows a module no
file I/O: everything it computes from comes through its documents, and every workflow output is a
recorded message. So:

- **Members travel inline.** Each `model.href` is a `data:` URI carrying the Antimony text, one of
  the two forms of runtime ADR-0052 (PR #73, on the way to `develop`). The other form, a path
  relative to the work root, is refused with `UNSUPPORTED`, even when the file exists; anything else
  (absolute paths, `file:` and remote URIs) is invalid.
- **The output is the message.** Forecasts are JSON rows in `predictions`; the module writes no
  files.
- **No global mutable state.** All state is in the module instance; the module's own globals are
  constants (a test checks this).

A test runs the step in an empty working directory and an empty temporary directory, and checks
that both stay empty.

The earlier design, which handed UQ a zarr store by reference (`x-ensemble`), is kept on the branch
`praenora-predict-module-zarr`. It needs the step directories of runtime ADR-0050 (on the runtime's
`develop` branch) and a runtime Python environment with xarray and zarr; it should come back,
adapted to those directories, once both are available.

## How the members are simulated

The members run one by one through sim-core's `simulate()`, in the module's process (the runtime's
restricted sandbox doesn't allow starting processes). Each member's flags and values are assembled
the way sim-core's `simulate_ensemble` assembles them, so switching to it later gives the same
output.

`simulate_ensemble` itself isn't used for now:
- it always writes its (member × time) dataset to a zarr store: a file, or fsspec's `memory://`,
  which is a process-wide dictionary, i.e. global mutable state. The runtime's current rules forbid
  both (TJ on PR #72);
- it's newer than the sim-core in the runtime's Python environment (praenora-runtime-pyenv 0.1.0,
  sim-core of 2026-11-24, in the v0.3.0 runtime), and updating that is blocked by #52
  (engine-core's missing license).

It can come back when the runtime allows file I/O (staged for its next release, PR #73) and its
Python environment has a current sim-core.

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
| `examples/workflow/` | A predict-only workflow definition (`catalog/`) and run configurations for the placeholder (`workflow-r3.yaml`, `workflow-r1.yaml`) |

## Parameters

| Name | Default | Meaning |
|---|---|---|
| `horizon` | 10 | How far past the window's end to forecast, in the data's time unit |
| `output_interval` | 1 | Spacing of output times, in the data's time unit. The window's end must be a multiple of it, because the simulation grid starts at 0 |
| `engine` | `"tellurium"` | sim-core engine |
| `variables` | identity | `{variable_id: model species id}`. By default each observed `variable_id` is taken as a species id |
| `time_scale` | 1 | Model time units per data time unit |
| `output_from` | `"window_end"` | Where the output times begin. `"window_end"` reports only the forecast, from the window's end. `"window_start"` also reports each member's trajectory over the observation window, from its start, so fitted members can be compared with the data they were fitted to; the window's start must then also be a multiple of `output_interval`, and the batch must carry `window.start` |

## Message layout (provisional)

**Inputs**
- `candidates`: `candidates[] {id, model {href, sha256}, parameters, status, origin, x-…}`.
  - `model.href`: a `data:` URI carrying the member's Antimony text, base64
    (`data:text/plain;charset=utf-8;base64,…`) or percent-encoded (`data:,…`), decoded as
    ADR-0052 and `praenora.sdk.read_href` define it. `tests/href_cases.json`, the runtime's shared
    cases for `read_href`, checks that the module gives the same bytes and errors.
  - `model.sha256`: the lower-case hex SHA-256 of that text (UTF-8 bytes).
  - Errors use the runtime's statuses: `INVALID_ARGUMENT` for a bad `href` or `sha256` form,
    `DATA_INVALID` for data that doesn't decode, isn't UTF-8 or doesn't match its digest,
    `RESOURCE_EXHAUSTED` beyond 64 MiB, `UNSUPPORTED` for a file path.
  - `parameters` are passed to sim-core as overrides.
- `observations`: needs `window.end`, `time_unit`, and rows of exactly one `series_id`.

**Output: `predictions`**
- `issued_at`: the window's end. `time_unit`: the observations'.
- `predictions[]`: one row per used member, variable and output time:
  `{series_id, variable_id, time, prediction_kind: "state", value, draw, x-candidate}`.
  `draw` is the member's position in `candidates`. With `output_from="window_start"` some rows
  have `time < issued_at`: those are the fitted trajectory over the observation window, the rest
  (`time >= issued_at`) the forecast.
- `x-members[]`: every member, used or not, with `draw`, `id`, `ran`, `finite`, `admissible`,
  `error`, `used`, and the candidate's `x-` fields (e.g. `x-fitness`). A member that fails
  sim-core's checks (a solver failure, non-finite or inadmissible values) gives no rows, but is
  listed here, so UQ can see what was left out.
- `x-engine`.

There are no quantiles: computing those is UQ's job.

**Sizes.** A placeholder member is about 3–4 KB of Antimony, about 5 KB inline (base64), so the
R3 candidate set (20 members) is 86 KB, against the runtime's 16 MiB limit for an input document.
Rows are about 170 bytes per member, variable and time: 130 KB for R3 forecast to t = 40, against
the 256 MiB limit for a module's output.

## Running the tests

From the repository root, with the library installed (`uv sync --extra tellurium --extra dev`):

```
uv run pytest praenora_module/tests -m "slow or not slow"
```

- The fast tests (parameters, inline models, sha256 checks, the runtime's href cases, the
  placeholder) also run in the repo's default `pytest`.
- The slow ones run tellurium.
- The module-class test also needs `praenora.sdk`. Put praenora-runtime's `python/` directory on
  `PYTHONPATH`; without it, that test is skipped.

Checked on 2026-12-17, with the Python SDK of the v0.3.0 runtime: all 80 pass with current sim-core
(RoadRunner 2.12), and in a copy of praenora-runtime-pyenv 0.1.0's environment, the one the v0.3.0
runtime ships (sim-core `9a10a27`, RoadRunner 2.11, made with `uv sync --frozen --extra tellurium`
from its lock file). There the vectors' values differ from the expected ones by at most 3e-9
(relative).

## Test vectors

`vectors.json` is the input to the runtime's contract checks (`praenora modules check`). It holds
one case: one R1 member, forecast to t = 20, 21, 22, with the expected prediction set and a
tolerance (relative 1e-6, absolute 1e-9). The checks run the case through the built module, check
the result against `pmp.prediction-set`, compare it with the expected output, and run it again on a
fresh instance to check that it's byte-identical.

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

The target for Dec 21 is the **v0.3.0 runtime release** (its macOS arm64, Linux x86-64 and Windows
archives hold the Python environment, praenora-runtime-pyenv 0.1.0, in
`lib/praenora/python-environment/`); point `CMAKE_PREFIX_PATH` at the unpacked archive. Add the build directory to the runtime's module path. On macOS and Linux, run
the step with `isolation: { mode: process }`. Then check the built module:

```
praenora modules check build/praenora_module/simcore-predict/simcore-predict.pmm.json
```

The exact path depends on the helper's output directory (by default `<binary dir>/<name>`).

### Running the placeholder as a workflow

The catalog's forecast workflow, `pmp.continuous-forecast`, has three steps (propose → curate →
predict) and takes a model set, so it can't run before modules exist for the first two.
`examples/workflow/` holds a workflow of its own for the predict step alone:

- `catalog/workflows/circle.ensemble-forecast/0.1.0.json`: inputs `candidates`
  (`pmp.candidate-set`) and `observations`, one step `predict` (`pmp.predict@0.1.0`), output
  `predictions`. When EnsGen's propose module exists, `pmp.continuous-forecast` (or a workflow
  that feeds its candidate set to predict) takes over.
- `workflow-r3.yaml`, `workflow-r1.yaml`: bind the step to `simcore-predict` (horizon 20, so
  t = 20 to 40) and the inputs to the placeholder's `candidates.json` and `observations.json` as
  `json-document` sources; one tick, in a module host (`isolation: { mode: process }`).

From `examples/workflow/`:

```
praenora validate workflow-r3.yaml --catalog-path catalog --module-path <module dir>
praenora run workflow-r3.yaml --catalog-path catalog --module-path <module dir> --output-dir out/r3
```

The forecast is then in `out/r3/outputs/predictions.jsonl`. Checked on 2026-12-17: the definition
and both configurations validate against the runtime's schemas (v0.3.0, which is `main`; `develop`; PR #73), and
the configured step, run through the SDK's test kit with the configured inputs and parameters,
gives R3: 19 of 20 members used (`r3-r3_b-02` fails at t ≈ 21.6), 798 rows, 130 KB; R1: 12 of 12,
756 rows, in the copy of the v0.3.0 runtime's Python environment too. Not yet run by the runtime
itself.

## Still to do

- [x] Test vectors (`vectors.json`, wired in with `TEST_VECTORS`).
- [x] Follow the runtime's current rules: members inline, output as message rows, no files.
- [ ] Agree the message layout (the contract) with Ron (inline members, fields) and the UQ owner;
      regenerate the vectors if it changes.
- [x] A workflow definition and configurations for the placeholder (`examples/workflow/`).
- [ ] Run them with the runtime (`praenora validate`, `praenora run`); later, Ron's propose step
      in front of predict.
- [ ] Build and run in TJ's harness; check the manifest against the runtime's validator.
- [ ] After the runtime allows file I/O (PR #73, next release) and its Python environment has a
      current sim-core (#52): use `simulate_ensemble`, and bring back the zarr hand-off from
      `praenora-predict-module-zarr`, adapted to the step's work directory.
- [ ] sim-core: an option for `simulate_ensemble` to return its dataset without writing a store
      (it builds it in memory anyway), and to keep numeric member metadata as numbers.
