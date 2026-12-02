"""An installed wheel carries the model files the sepsis composites load, and builds and runs them.

Regression: the sepsis composites found their SBML at ``<package>/../workspace/investigations/...``, a path only a
checkout has. A wheel (``pip install git+<repo>@<sha>``, a container image) has no ``workspace/``, so every one of
them failed to load its model there. The wheel is built for real with ``uv build`` and installed by unpacking it (it
is pure Python); a fresh interpreter imports the package from that install, not from this checkout.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "workspace" / "investigations" / "biogears-sbml-sepsis" / "sources"
PACKAGED = "viva_simulation_core/composites/_data/biogears-sbml-sepsis"
MODEL_FILES = ("biogears_sepsis.xml", "proto_valve.xml", "proto_valve_eventfree.xml", "sepsis_events.json")


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("uv is required to build the wheel (it is this project's build tool)")
    out = tmp_path_factory.mktemp("dist")
    subprocess.run([uv, "build", "--wheel", "--out-dir", str(out), str(ROOT)], check=True, capture_output=True)
    (built,) = out.glob("*.whl")
    return built


def test_wheel_carries_the_sepsis_model_files(wheel):
    with open(ROOT / "pyproject.toml", "rb") as f:
        table = tomllib.load(f)["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert {(SOURCES / name).relative_to(ROOT).as_posix(): f"{PACKAGED}/{name}" for name in MODEL_FILES} == table
    with zipfile.ZipFile(wheel) as zf:
        for source, target in table.items():
            assert zf.read(target) == (ROOT / source).read_bytes(), target


def test_installed_wheel_builds_and_runs_the_sepsis_composites(wheel, tmp_path):
    site = tmp_path / "site"
    with zipfile.ZipFile(wheel) as zf:
        zf.extractall(site)
    script = textwrap.dedent(f"""
        from pathlib import Path
        site = Path({str(site)!r})

        import viva_simulation_core
        assert Path(viva_simulation_core.__file__).is_relative_to(site), viva_simulation_core.__file__

        from process_bigraph import Composite
        from viva_simulation_core.core import build_core
        from viva_simulation_core.composites import sepsis_hybrid
        from viva_simulation_core.composites.sepsis_cosim import make_sepsis_cosim_composite
        from viva_simulation_core.composites.sepsis_sbml_eventfree_valve import make_sepsis_sbml_eventfree_valve_composite

        # sepsis_hybrid also needs viva-impulse (not in the `all` extra): check the files it reads.
        assert sepsis_hybrid.EVENTFREE_SBML_PATH.is_file() and sepsis_hybrid.EVENTS_SPEC_PATH.is_file()

        core = build_core()
        Composite({{"state": make_sepsis_sbml_eventfree_valve_composite()}}, core=core)
        doc = make_sepsis_cosim_composite(severity=3, interval_s=30.0)
        assert Path(doc["physiology"]["config"]["model_file"]).is_relative_to(site), doc["physiology"]["config"]["model_file"]
        sim = Composite({{"state": doc}}, core=core)
        sim.run(60.0)
        print("ran", sim.state["global_time"])
    """)
    env = {**os.environ, "PYTHONPATH": str(site)}
    proc = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert proc.stdout.strip().endswith("ran 60.0"), proc.stdout
