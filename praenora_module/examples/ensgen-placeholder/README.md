# EnsGen placeholder ensembles

> **Placeholder.** This folder stands in for the output of EnsGen's propose module, which doesn't
> exist yet. Delete it once that module emits `pmp.candidate-set`. Nothing in the library uses
> it; only the predict module's tests and example workflow do.

Each ensemble member is a real EnsGen result: the winning model of one `evolve_trial` run,
exported as Antimony. The runs used EnsGen's `m6` branch (commit of 2026-12-10, "R4: hand-made
curated library and cascade model…") on two of its reference problems, with the default library
(the 16 generic templates) and random starting models.

| Folder | True model (`truth.ant`) | Members | Seeds | Observed species |
|---|---|---|---|---|
| `r1/` | A → B → C | 12 | 1000–1005, 2000–2005 | `A_cell`, `B_cell`, `C_cell` |
| `r3/` | drug in blood ⇄ tissue, cytokine, receptor | 20 | 3000–3003, 4000–4003, 5000–5005, 6000–6005 | `Drug_blood`, `Cyt_tissue` |

## Files in each folder

- `candidates.json`: the ensemble, shaped like `pmp.candidate-set@0.1.0`. It is self-contained:
  - `model.href` is a base64 `data:` URI carrying the member's Antimony text, because the
    predict module reads no files (the runtime's current rules allow a module no file I/O).
  - `model.sha256` is the hash of that text.
  - `x-` fields come from the `evolve_trial` log: fit score (`x-fitness`), generations,
    reactions, hidden species, batch and run.
- `observations.json`: shaped like `pmp.observation-batch@0.1.0`. It holds noise-free data from
  the true model at t = 0, 1, …, 20 (window end = 20); `variable_id` is the model's species id.
- `members/*.ant`: readable copies of the members, the same text as in `candidates.json`. Nothing
  reads them at run time.
- `truth.ant`: the true model, so forecasts can be checked against it.

## One change from EnsGen's raw export

During fitting, EnsGen starts each observed species at the data's first value, but its export
writes a placeholder value instead. For example, R1 exports A = B = C = 10, where the data start
at 10, 0, 0. The members here carry the data's first values; with them, every member fits the
data (RMS error ≤ 0.1). The fix belongs in EnsGen's `src/export.cpp`, and has been reported to
Ron. EnsGen's export also doesn't yet write the metadata header the spec describes.

## Known behaviour (sim-core a93708f, tellurium)

- **R1:** all 12 members run to t = 40.
- **R3:** 19 of 20 run to t = 40. Member `r3-r3_b-02` fits the data to t = 20, but its solver
  fails at t ≈ 21.6. That's useful for testing how failed members are reported.

## Regenerating

See the docstring of `regenerate.py`: build EnsGen's `evolve_trial`, run it with `--export`,
then package the exports. `python regenerate.py --inline <folder>` only rewrites a folder's
`candidates.json` from its `members/*.ant`.

EnsGen's `m6` branch has since (2026-12-15) changed its R3 model; `r3/` still uses the earlier one.
