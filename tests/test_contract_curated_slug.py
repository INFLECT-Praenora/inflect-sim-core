"""Live curated-slug path: simulate("<slug>") through inflect-models-db.

Engine runs go out-of-process (roadrunner is a native extension; see test_contract).
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from viva_simulation_core import models_db

ROOT = Path(__file__).resolve().parents[1]


def _run(code: str) -> dict:
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True,
                       text=True, env=env, timeout=600)
    assert p.returncode == 0, f"subprocess failed: {p.stderr[-800:]}"
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_simulate_curated_slug_runs():
    r = _run("""
        import json
        from viva_simulation_core import simulate
        out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death")
        v = out.verification
        print("RESULT" + json.dumps({"D": out.results["D"][-1], "ran": v.ran, "finite": v.finite}))
    """)
    assert r["D"] > 10  # aseptic-death damaged steady state
    assert r["ran"] and r["finite"]


def test_import_without_models_db_ok():
    # Non-slug path is self-contained: inline Antimony, no database involved.
    r = _run("""
        import json
        from viva_simulation_core import simulate
        ant = "model m\\n  P' = -k*P\\n  P = 1\\n  k = 0.5\\nend"
        out = simulate(ant, model_format="antimony", observables=["P"])
        print("RESULT" + json.dumps({"has_P": "P" in out.results, "ran": out.verification.ran}))
    """)
    assert r["has_P"] and r["ran"]


def test_slug_with_models_db_absent_reports_not_found(monkeypatch):
    # Simulate the database being absent: no registry -> no slugs -> the name
    # falls through to ordinary model resolution and fails gracefully (no crash
    # other than a clean not-found style error), and plain paths still work.
    monkeypatch.setattr(models_db, "_registry", lambda: None)
    assert models_db.list_models() == []
    assert not models_db.is_slug("some-slug")
    from viva_simulation_core import simulate
    with pytest.raises((ValueError, FileNotFoundError, KeyError, RuntimeError)) as ei:
        simulate("some-slug")
    assert "some-slug" in str(ei.value) or "not found" in str(ei.value).lower()


@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_curated_bounds_are_species_nonnegativity_by_default():
    r = _run("""
        import json
        from viva_simulation_core import simulate
        out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death")
        print("RESULT" + json.dumps(out.verification.admissible))
    """)
    assert set(r) >= {"P", "Nstar", "D", "C_A"}
    assert all(r.values())
