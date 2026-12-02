"""Check the image's venv against the lock, inside the image: ``/opt/venv/bin/python check_venv.py``.

``/opt/simulation-core/requirements.txt`` is ``uv export`` of uv.lock, written by the image's install step. Every
requirement whose marker holds here must be installed at its locked version, and each git requirement from its locked
commit (pip-style ``direct_url.json``); nothing else may be installed but ``NOT_IN_LOCK``. No distribution may be
installed twice (two dist-infos for one name: a merge of the base's venv rather than an install into it).
simulation-core must be a regular install whose packaged sepsis model files (``composites._sepsis_sources``) are in
site-packages, not read from a checkout.
"""
from __future__ import annotations

import collections
import importlib.metadata as md
import json
import sys
import sysconfig
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REQUIREMENTS = Path("/opt/simulation-core/requirements.txt")
# pip (the base venv's own), pybiogears (the base's native build; not in the lock), simulation-core (this package,
# exported with --no-emit-project and installed after).
NOT_IN_LOCK = {"pip", "pybiogears", "simulation-core"}
SEPSIS_FILES = ("biogears_sepsis.xml", "proto_valve.xml", "proto_valve_eventfree.xml", "sepsis_events.json")


def _requirements() -> list[Requirement]:
    lines = [line.rstrip("\\").strip() for line in REQUIREMENTS.read_text().splitlines()]
    return [Requirement(line) for line in lines if line and not line.startswith(("#", "--"))]


def _problems() -> list[str]:
    problems = []
    counts = collections.Counter(canonicalize_name(d.metadata["Name"]) for d in md.distributions())
    problems += [f"{name}: installed {n} times" for name, n in sorted(counts.items()) if n > 1]

    applicable = [req for req in _requirements() if req.marker is None or req.marker.evaluate()]
    locked_names = {canonicalize_name(req.name) for req in applicable}
    problems += [f"{name}: installed, but not in the lock" for name in sorted(set(counts) - locked_names - NOT_IN_LOCK)]
    problems += [f"{name}: not installed" for name in sorted(NOT_IN_LOCK - set(counts))]

    for req in applicable:
        try:
            dist = md.distribution(req.name)
        except md.PackageNotFoundError:
            problems.append(f"{req.name}: not installed")
            continue
        if req.url:
            locked = req.url.split("#", 1)[0].rsplit("@", 1)[1]
            direct = json.loads(dist.read_text("direct_url.json") or "{}")
            commit = direct.get("vcs_info", {}).get("commit_id")
            if commit != locked:
                problems.append(f"{req.name}: from {commit or direct or 'an index'}, lock has {locked}")
        elif not req.specifier.contains(dist.version, prereleases=True):
            problems.append(f"{req.name}: {dist.version}, lock has {req.specifier}")
    if len(applicable) < 100:  # the export of the image's extras is about 150 requirements
        problems.append(f"only {len(applicable)} requirements apply: is {REQUIREMENTS} the full export?")

    direct = json.loads(md.distribution("simulation-core").read_text("direct_url.json") or "{}")
    if direct.get("dir_info", {}).get("editable"):
        problems.append("simulation-core is an editable install")
    from viva_simulation_core.composites._sepsis_sources import SEPSIS_SOURCES
    site = Path(sysconfig.get_paths()["purelib"]).resolve()
    if site not in SEPSIS_SOURCES.resolve().parents:
        problems.append(f"sepsis model files are read from {SEPSIS_SOURCES}, not from {site}")
    problems += [f"missing sepsis model file {name}" for name in SEPSIS_FILES if not (SEPSIS_SOURCES / name).is_file()]
    return problems


if __name__ == "__main__":
    found = _problems()
    if found:
        sys.exit("venv does not match the lock:\n  " + "\n  ".join(found))
    print("venv matches the lock;", ", ".join(f"{n} {md.version(n)}" for n in
          ("process-bigraph", "bigraph-schema", "simulation-core", "vivarium-workbench", "viva-biogears")))
