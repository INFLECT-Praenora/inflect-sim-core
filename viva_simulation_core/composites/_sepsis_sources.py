"""Where the sepsis composites find the model files they load.

The canonical files live in the workspace, ``workspace/investigations/biogears-sbml-sepsis/sources/``, next to their
provenance. A checkout (editable install) reads them there. A wheel has no ``workspace/``, so ``pyproject.toml``
(``[tool.hatch.build.targets.wheel.force-include]``) copies the files the composites load into the package, at
``viva_simulation_core/composites/_data/biogears-sbml-sepsis/``, and an install reads that copy. (Hatchling also
writes that copy into site-packages for an editable install; it is never read there, because the package then
resolves to the checkout, which has no ``_data/``. A new file a composite loads must be added to the force-include
table, or an installed wheel will not have it.)
"""
from __future__ import annotations

from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PACKAGED = _HERE / "_data" / "biogears-sbml-sepsis"
_CHECKOUT = _HERE.parents[1] / "workspace" / "investigations" / "biogears-sbml-sepsis" / "sources"

SEPSIS_SOURCES: Path = _PACKAGED if _PACKAGED.is_dir() else _CHECKOUT
