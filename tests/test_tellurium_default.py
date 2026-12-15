"""Tellurium is the default engine AND the only one a bare install brings.

Intent: tellurium is the default simulator, and the only engine
``pip install simulation-core`` installs when nothing else is specified. Every other
engine stays an optional extra. So ``viva-tellurium`` must be declared in
``project.dependencies`` (not only in the ``[tellurium]`` extra), no other engine
wrapper may be a base dependency, and ``SimulationRequest``'s default engine must be
``"tellurium"``.
"""
from __future__ import annotations

import pathlib
import re

try:
    import tomllib  # py3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Every optional engine wrapper — the ones that must stay out of base deps.
_OPTIONAL_ENGINE_WRAPPERS = (
    "viva-copasi", "viva-biogears", "viva-torch", "viva-rust-core",
    "viva-julia-diffeqs", "viva-impulse", "viva-pysces", "viva-amici",
)


def _base_deps() -> list[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data.get("project", {}).get("dependencies", []) or []


def test_viva_tellurium_is_a_base_dependency():
    """A bare ``pip install simulation-core`` brings tellurium — the default engine."""
    base = _base_deps()
    assert any(re.match(r"\s*viva-tellurium\s*@", d) for d in base), (
        "viva-tellurium must be a base dependency (the default engine, installed by "
        f"default), not only the [tellurium] extra. Base deps: {base}"
    )


def test_no_other_engine_wrapper_is_a_base_dependency():
    """Only tellurium ships by default; every other engine wrapper stays optional."""
    base = _base_deps()
    others = [
        d for d in base
        if any(re.match(rf"\s*{re.escape(w)}\s*@", d) for w in _OPTIONAL_ENGINE_WRAPPERS)
    ]
    assert not others, f"these engine wrappers must stay optional extras, not base deps: {others}"


def test_default_engine_is_tellurium():
    from viva_simulation_core.contract import SimulationRequest
    assert SimulationRequest().engine == "tellurium"
