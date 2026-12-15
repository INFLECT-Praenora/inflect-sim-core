"""Host-side tests for docker/check_venv.py's pip-check tolerance.

check_venv.py runs inside the compose image, but its pip-check parsing is a pure
function we can exercise on the host. The image forces bigraph-schema past
viva-biogears' own `<1.8.4` cap via `[tool.uv] override-dependencies` (the
workbench needs `>=1.9.1`); `pip check` reads each package's metadata and ignores
uv overrides, so it reports that one deliberate conflict. The engine is verified
on the forced version by the BioGears trial, so that single conflict is expected
and every other conflict must still fail the build.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

_CHECK_VENV = Path(__file__).resolve().parent.parent / "docker" / "check_venv.py"


def _load():
    spec = importlib.util.spec_from_file_location("compose_check_venv", _CHECK_VENV)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BIOGEARS_LINE = (
    "viva-biogears 0.1.3 has requirement bigraph-schema<1.8.4, "
    "but you have bigraph-schema 1.9.1."
)


def test_overridden_bigraph_schema_conflict_is_tolerated():
    mod = _load()
    assert mod.unexpected_pip_conflicts(BIOGEARS_LINE) == []


def test_tolerates_the_conflict_regardless_of_the_capping_package():
    # process-bigraph also caps bigraph-schema on some refs; the override forces
    # bigraph-schema graph-wide, so a cap on it from any dependant is expected.
    mod = _load()
    line = "process-bigraph 1.11.2 has requirement bigraph-schema<1.8.4, but you have bigraph-schema 1.9.1."
    assert mod.unexpected_pip_conflicts(line) == []


def test_no_broken_requirements_is_clean():
    mod = _load()
    assert mod.unexpected_pip_conflicts("No broken requirements found.") == []
    assert mod.unexpected_pip_conflicts("") == []


def test_other_version_conflict_is_reported():
    mod = _load()
    line = "foo 1.0 has requirement bar<2.0, but you have bar 3.0."
    assert mod.unexpected_pip_conflicts(line) == [line]


def test_missing_dependency_is_reported():
    mod = _load()
    line = "baz 1.0 requires qux, which is not installed."
    assert mod.unexpected_pip_conflicts(line) == [line]


def test_mixed_output_keeps_only_the_unexpected_lines():
    mod = _load()
    other = "foo 1.0 has requirement bar<2.0, but you have bar 3.0."
    output = "\n".join([BIOGEARS_LINE, other])
    assert mod.unexpected_pip_conflicts(output) == [other]
