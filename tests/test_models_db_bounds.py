"""DB-free unit tests for card-derived admissibility bounds."""
from types import SimpleNamespace

from viva_simulation_core import models_db


def _card(species, raw=None):
    return SimpleNamespace(species=species, raw=raw or {},
                           scenario=lambda name: SimpleNamespace(expect={}))


def _patch_resolve(monkeypatch, card):
    fake_bg = SimpleNamespace(scenario_request=lambda c, s: {
        "antimony": "model m\nend", "initials": {}, "observables": list(c.species),
        "duration": 1.0, "interval": 0.1})
    fake_reg = SimpleNamespace(get_model=lambda slug: card)
    monkeypatch.setattr(models_db, "_bigraph", lambda: fake_bg)
    monkeypatch.setattr(models_db, "_registry", lambda: fake_reg)


def test_fallback_nonnegativity_when_no_caller_bounds(monkeypatch):
    _patch_resolve(monkeypatch, _card(["P", "Nstar", "D", "C_A"]))
    _, out = models_db.apply_to_request_kwargs("x", None, {})
    assert out["bounds"] == {s: (0.0, None) for s in ["P", "Nstar", "D", "C_A"]}


def test_caller_bounds_win_per_key(monkeypatch):
    _patch_resolve(monkeypatch, _card(["P", "Nstar", "D", "C_A"]))
    _, out = models_db.apply_to_request_kwargs("x", None, {"bounds": {"P": (0, 5)}})
    assert out["bounds"]["P"] == (0, 5)
    for sp in ("Nstar", "D", "C_A"):
        assert out["bounds"][sp] == (0.0, None)


def test_explicit_card_bounds_used_verbatim():
    c = _card(["A", "B"], {"model": {"bounds": {"A": [1, 2]}}})
    assert models_db._card_bounds(c) == {"A": (1, 2)}
    c = _card(["A", "B"], {"validation": {"bounds": {"B": [0, 9]}}})
    assert models_db._card_bounds(c) == {"B": (0, 9)}


def test_no_species_card_gives_empty():
    assert models_db._card_bounds(_card([])) == {}
    assert models_db._card_bounds(SimpleNamespace(raw={})) == {}


def test_card_without_expect_is_not_applicable(monkeypatch):
    _patch_resolve(monkeypatch, _card(["P"]))
    _, kw = models_db.apply_to_request_kwargs("x", None, {})
    assert "card_validation" not in kw


def test_card_validation_read_failure_is_loud(monkeypatch):
    import pytest

    def boom(name):
        raise ValueError("card schema regression")

    card = SimpleNamespace(species=["P"], raw={}, scenario=boom)
    _patch_resolve(monkeypatch, card)
    with pytest.raises(ValueError, match="schema regression"):
        models_db.apply_to_request_kwargs("x", None, {})


def test_malformed_expect_is_loud(monkeypatch):
    import pytest
    card = SimpleNamespace(species=["P"], raw={},
                           scenario=lambda n: SimpleNamespace(expect={"P": {"target": 1.0}}))
    _patch_resolve(monkeypatch, card)
    with pytest.raises(KeyError):
        models_db.apply_to_request_kwargs("x", None, {})
