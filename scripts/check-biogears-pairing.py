#!/usr/bin/env python3
"""Enforce the BioGears pairing manifest stays consistent with the pins.

BioGears has two halves that must be built at matching commits or the engine
returns silent all-NaN physiology: the process-bigraph wrapper ``viva-biogears``
(pinned as the ``biogears`` optional-dependency) and the native Python bindings
``pybiogears`` (built natively, so recorded only in ``[tool.simulation-core.biogears]``).

This check is the drift guard: it fails if

  * ``[tool.simulation-core.biogears].viva_biogears_commit`` does not equal the
    commit in the ``biogears`` extra's git URL (so the manifest can never silently
    fall out of step with the pin a ``uv sync`` actually installs), or
  * ``pybiogears_commit`` is not a full 40-char commit sha (so downstream builders
    get an unambiguous, reproducible pin — never a branch or short sha).

It does NOT verify the pair is *correct* (that needs a build + the README smoke
test); it guarantees the recorded pair is internally consistent and complete, so
praenora-runtime-pyenv and the compose-api image read one authoritative source.

Usage: ``python scripts/check-biogears-pairing.py`` (exit 0 ok, 1 on drift).
"""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def main() -> int:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))

    manifest = data.get("tool", {}).get("simulation-core", {}).get("biogears")
    if not manifest:
        print("FAIL: [tool.simulation-core.biogears] manifest is missing from pyproject.toml")
        return 1

    extras = data.get("project", {}).get("optional-dependencies", {})
    biogears_reqs = extras.get("biogears") or []
    pinned = None
    for req in biogears_reqs:
        m = re.search(r"viva-biogears\s*@\s*git\+\S+@([0-9a-f]{7,40})", req)
        if m:
            pinned = m.group(1)
            break
    if pinned is None:
        print("FAIL: could not find the viva-biogears git pin in the `biogears` extra")
        return 1

    errors = []
    declared = str(manifest.get("viva_biogears_commit", ""))
    if declared != pinned:
        errors.append(
            "viva_biogears_commit drift: manifest says "
            f"{declared!r} but the `biogears` extra pins {pinned!r}. "
            "Set [tool.simulation-core.biogears].viva_biogears_commit to the extra's sha."
        )

    pyb = str(manifest.get("pybiogears_commit", ""))
    if not _FULL_SHA.match(pyb):
        errors.append(
            f"pybiogears_commit must be a full 40-char commit sha, got {pyb!r}. "
            "Record the exact paired pybiogears commit (never a branch or short sha)."
        )

    if errors:
        for e in errors:
            print("FAIL: " + e)
        return 1

    print(
        "BioGears pairing OK: viva-biogears "
        f"{declared[:12]} <-> pybiogears {pyb[:12]} (manifest consistent with pins)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
