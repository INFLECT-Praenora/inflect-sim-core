"""reproduces_card: grade the contract's OWN run against the card's steady-state targets."""
import pytest

from viva_simulation_core import models_db, simulate

pytestmark = pytest.mark.skipif(not models_db.available(), reason="inflect-models-db not installed")


def test_reproduces_card_passes_for_aseptic_death():
    out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death")
    rc = out.verification.reproduces_card
    assert rc is not None and rc["converged"] and rc["passed"]
    d = next(c for c in rc["checks"] if c["species"] == "D")
    assert abs(d["observed"] - 17.40) <= 0.6
    assert out.verification.passed


def test_reproduces_card_not_converged_when_duration_too_short():
    out = simulate("reynolds-2006-acute-inflammation", scenario="aseptic-death", duration=5.0)
    rc = out.verification.reproduces_card
    assert rc["converged"] is False
    assert rc["passed"] is False
    assert out.verification.passed is False


def test_no_card_validation_leaves_reproduces_card_none():
    from viva_simulation_core.contract import SimulationRequest, verify
    v = verify({"time": [0, 1], "x": [1.0, 1.0]}, SimulationRequest())
    assert v.reproduces_card is None
