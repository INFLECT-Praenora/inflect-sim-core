"""Study 01-curated-models: every curated model through the full contract check.

Runs out-of-process (roadrunner is a native extension; see test_contract).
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
STUDY = ROOT / "workspace/investigations/simulation-core-contract/studies/01-curated-models"


@pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")
def test_study_runs_every_curated_model_through_full_contract():
    code = f"""
        import importlib.util, json
        spec = importlib.util.spec_from_file_location("run_curated", {str(STUDY / "run_curated.py")!r})
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        print("RESULT" + json.dumps(m.run_curated_models(), default=str))
    """
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True,
                       text=True, env=env, timeout=900)
    assert p.returncode == 0, p.stderr[-800:]
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))
    rows = json.loads(line[len("RESULT"):])
    assert rows and all(r["verification"]["ran"] for r in rows)
    assert all("reproduces_card" in r["verification"] for r in rows)
    assert all(r["engines_applicable"] for r in rows)
