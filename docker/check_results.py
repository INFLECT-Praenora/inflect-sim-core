"""Check a compose-api run's results file: ``check_results.py OUTPUT_DIR {cosim|biogears} [END]``.

The oracle is physiology, not a fixture. Both trials: the results file parses into whole rows and the run advanced
(to END seconds, the job's ``-n``, when given; a stopped job gives none).
``cosim`` (``sepsis_cosim``, treated, severity 3): every SBML parameter in the last row is finite, MAP is a living
pressure, and this package's antibiotic controller acted (it is treating and its drug level rose above 0). ``biogears``
(``biogears_sepsis``): the core vitals in the last row are finite and living. (``total_blood_volume_lost_mL`` is NaN
in a run with no hemorrhage, so it is not among them.)
"""
from __future__ import annotations

import glob
import json
import math
import sys
from pathlib import Path

MAP_RANGE = (40.0, 200.0)  # mmHg: a living mean arterial pressure
VITALS = ("mean_arterial_pressure_mmHg", "systolic_pressure_mmHg", "diastolic_pressure_mmHg", "heart_rate_bpm",
          "cardiac_output_L_per_min", "blood_volume_mL")


def _rows(output: Path) -> list[dict]:
    files = sorted(glob.glob(str(output / "results_*.pber")))
    if len(files) != 1:
        raise SystemExit(f"expected one results_*.pber in {output}, found {files}")
    rows = json.loads(Path(files[0]).read_text())["emitter"]
    if not rows:
        raise SystemExit(f"{files[0]} has no rows")
    if not rows[-1]["time"] > rows[0]["time"]:
        raise SystemExit(f"the run did not advance: {rows[0]['time']} -> {rows[-1]['time']}")
    return rows


def _living_map(value: float) -> None:
    if not MAP_RANGE[0] <= value <= MAP_RANGE[1]:
        raise SystemExit(f"MAP {value} mmHg is outside {MAP_RANGE}")


def check(output: Path, trial: str, end: float | None = None) -> dict:
    rows = _rows(output)
    last = rows[-1]
    if end is not None and last["time"] != end:
        raise SystemExit(f"the run ended at {last['time']} s, not at the requested {end} s")
    if trial == "cosim":
        bad = {k: v for k, v in last["parameters"].items() if not math.isfinite(v)}
        if bad:
            raise SystemExit(f"non-finite parameters in the last row: {bad}")
        _living_map(last["parameters"]["MAP"])
        if not (last["treating"] == 1.0 and last["drug"] > 0.0):
            raise SystemExit(f"the antibiotic controller did not act: treating {last['treating']}, drug {last['drug']}")
        return {"rows": len(rows), "t_end": last["time"], "MAP": last["parameters"]["MAP"], "drug": last["drug"]}
    if trial == "biogears":
        vitals = last["readings"]["cardiovascular"]["hemodynamics"]
        bad = {k: vitals[k] for k in VITALS if not math.isfinite(vitals[k])}
        if bad:
            raise SystemExit(f"non-finite vitals in the last row: {bad}")
        _living_map(vitals["mean_arterial_pressure_mmHg"])
        return {"rows": len(rows), "t_end": last["time"], "MAP": vitals["mean_arterial_pressure_mmHg"],
                "HR": vitals["heart_rate_bpm"]}
    raise SystemExit(f"unknown trial {trial!r}")


if __name__ == "__main__":
    end = float(sys.argv[3]) if len(sys.argv) > 3 else None
    print("results OK", check(Path(sys.argv[1]), sys.argv[2], end))
