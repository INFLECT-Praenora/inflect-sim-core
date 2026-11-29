"""reproduces_card: grade the contract's OWN run against the card's steady-state targets.

Slug runs go out-of-process (roadrunner/libSBML co-load; see test_contract_curated_slug)."""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from viva_simulation_core import models_db

pytestmark = pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")

ROOT = Path(__file__).resolve().parents[1]


def _sim(**kw) -> dict:
    code = f"""
        import json
        from viva_simulation_core import simulate
        out = simulate("reynolds-2006-acute-inflammation", **{kw!r})
        v = out.verification
        print("RESULT" + json.dumps({{"rc": v.reproduces_card, "passed": v.passed}}))
    """
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True,
                       text=True, env=env, timeout=600)
    assert p.returncode == 0, p.stderr[-800:]
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


def test_reproduces_card_passes_for_aseptic_death():
    out = _sim(scenario="aseptic-death")
    rc = out["rc"]
    assert rc is not None and rc["converged"] and rc["passed"]
    d = next(c for c in rc["checks"] if c["species"] == "D")
    assert abs(d["observed"] - 17.40) <= 0.6
    assert out["passed"]


def test_reproduces_card_not_converged_when_duration_too_short():
    out = _sim(scenario="aseptic-death", duration=5.0)
    rc = out["rc"]
    assert rc["converged"] is False
    assert rc["passed"] is False
    assert out["passed"] is False


def test_no_card_validation_leaves_reproduces_card_none():
    from viva_simulation_core.contract import SimulationRequest, verify
    v = verify({"time": [0, 1], "x": [1.0, 1.0]}, SimulationRequest())
    assert v.reproduces_card is None
