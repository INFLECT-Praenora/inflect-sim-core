#!/usr/bin/env python
"""Run every curated model through the one simulate() contract and self-verify.

For each slug in inflect-models-db: simulate(slug, cross_engine="copasi") and record
the final observables plus the verification (ran / finite / admissible / cross-engine /
reproduces-the-paper card). Writes out/curated_runs.json.

    PYTHONPATH=<worktree> python studies/01-curated-models/run_curated.py
"""
from __future__ import annotations

import json
from pathlib import Path

from viva_simulation_core import models_db, simulate
from viva_simulation_core.engines import applicable_engines

HERE = Path(__file__).resolve().parent


def run_curated_models() -> list[dict]:
    rows = []
    for slug in models_db.list_models():
        out = simulate(slug, cross_engine="copasi")
        v = out.verification
        rows.append({
            "slug": slug,
            "results_summary": {k: (s[-1] if s else None)
                                for k, s in out.results.items() if k != "time"},
            "trajectory": {k: list(v_) for k, v_ in out.results.items()},
            "verification": {"passed": v.passed, "ran": v.ran, "finite": v.finite,
                             "admissible": v.admissible, "cross_engine": v.cross_engine, "notes": v.notes,
                             "reproduces_card": v.reproduces_card},
            "engines_applicable": list(applicable_engines("sbml")),
        })
    return rows


def main() -> None:
    rows = run_curated_models()
    (HERE / "out").mkdir(exist_ok=True)
    (HERE / "out" / "curated_runs.json").write_text(json.dumps({"runs": rows}, indent=1, default=str))
    for r in rows:
        print(f"[curated] {r['slug']}: passed={r['verification']['passed']}")


if __name__ == "__main__":
    main()
