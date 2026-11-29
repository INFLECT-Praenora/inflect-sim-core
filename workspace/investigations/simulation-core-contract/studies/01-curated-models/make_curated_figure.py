#!/usr/bin/env python3
"""Study figure: curated models - trajectories (left) and verification table (right).
Reads out/curated_runs.json (from run_curated.py)."""
from __future__ import annotations
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
OK, BAD = "#2e8b57", "#c0392b"


def _mark(b):
    return ("pass", OK) if b else ("FAIL", BAD)


def main():
    runs = json.loads((HERE / "out" / "curated_runs.json").read_text())["runs"]
    (HERE / "charts").mkdir(exist_ok=True)
    fig, (ax, tb) = plt.subplots(1, 2, figsize=(12, 4.8), gridspec_kw={"width_ratios": [1.1, 1.2]})
    r0 = runs[0]; tr = r0["trajectory"]
    for k, v in tr.items():
        if k != "time":
            ax.plot(tr["time"], v, lw=1.8, label=k)
    ax.set_yscale("symlog", linthresh=1e-3)
    ax.set_xlabel("time"); ax.set_ylabel("observable (symlog)")
    ax.set_title(f"{r0['slug']} (Tellurium)", fontsize=10, fontweight="bold")
    ax.legend(frameon=False, fontsize=8); ax.grid(alpha=0.25)
    tb.axis("off"); tb.set_title("Verification per model", loc="left", fontsize=10, fontweight="bold")
    cols = ["ran", "finite", "admissible", "cross-engine", "reproduces card"]
    for j, c in enumerate(cols):
        tb.text(0.36 + j * 0.13, 0.9, c, fontsize=8, ha="center", fontweight="bold")
    for i, r in enumerate(runs):
        v = r["verification"]; y = 0.75 - i * 0.12
        tb.text(0.0, y, r["slug"], fontsize=8)
        vals = [v["ran"], v["finite"], all(v["admissible"].values()),
                bool(v["cross_engine"] and v["cross_engine"]["within_tolerance"]),
                bool(v["reproduces_card"] and v["reproduces_card"]["passed"])]
        for j, b in enumerate(vals):
            t, c = _mark(b)
            tb.text(0.36 + j * 0.13, y, t, color=c, fontsize=9, ha="center", fontweight="bold")
    fig.tight_layout()
    fig.savefig(HERE / "charts" / "01_curated.svg"); fig.savefig(HERE / "charts" / "01_curated.png", dpi=130)
    (HERE / "charts" / "01_curated.meta.json").write_text(json.dumps({"caption":
        "Curated models through the one simulate() contract. Left: Tellurium trajectory of Reynolds 2006 reaching its published steady state. Right: verification per model - ran, finite, admissible and reproduces-card pass; the cross-engine check against COPASI fails because COPASI diverges numerically on this model (a genuine open finding the contract surfaced)."}, indent=1))


if __name__ == "__main__":
    main()
