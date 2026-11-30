"""The BioGears pairing manifest stays consistent with the pins (CI drift guard).

Runs scripts/check-biogears-pairing.py so the `[tool.simulation-core.biogears]`
manifest (the single source of truth downstream builders read for the
viva-biogears <-> pybiogears pair) can never silently drift from the `biogears`
extra pin. No engine required.
"""
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_biogears_pairing_check_passes():
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check-biogears-pairing.py")],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"pairing check failed:\n{r.stdout}\n{r.stderr}"


def test_manifest_matches_biogears_extra_pin():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    manifest = data["tool"]["simulation-core"]["biogears"]
    import re
    reqs = data["project"]["optional-dependencies"]["biogears"]
    pin = next(re.search(r"viva-biogears\s*@\s*git\+\S+@([0-9a-f]{40})", q).group(1)
               for q in reqs if "viva-biogears" in q)
    assert manifest["viva_biogears_commit"] == pin
    assert re.fullmatch(r"[0-9a-f]{40}", manifest["pybiogears_commit"])
