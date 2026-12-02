"""Task 7 — the on-disk study set matches investigation.yaml; no orphans, no stragglers."""
import importlib.util
import pathlib
import subprocess

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
INV_DIR = ROOT / "workspace/investigations/biogears-sbml-sepsis"
INV = INV_DIR / "investigation.yaml"
OLD_STUDY_SLUGS = {"01-baseline-parity", "02-mild-infection", "03-severe-infection",
                   "04-engine-runtime", "05-divergence-mechanism", "06-ode-integrator-runtime"}


def _d():
    return yaml.safe_load(INV.read_text(encoding="utf-8"))


def test_disk_matches_declared_studies():
    declared = set(_d()["studies"])
    on_disk = {p.parent.name for p in (INV_DIR / "studies").glob("*/study.yaml")}
    assert on_disk == declared, f"on_disk={sorted(on_disk)} declared={sorted(declared)}"


def test_no_old_validation_slugs_remain():
    on_disk = {p.name for p in (INV_DIR / "studies").iterdir() if p.is_dir()}
    stale = sorted(on_disk & OLD_STUDY_SLUGS)
    assert not stale, f"old study dirs still present: {stale}"


def test_run_arms_default_output_stays_out_of_retired_studies(monkeypatch):
    """README's BioGears smoke test runs run_arms.py without --out. Its default output dir
    must not recreate a retired study folder, which test_no_old_validation_slugs_remain forbids."""
    spec = importlib.util.spec_from_file_location("run_arms", INV_DIR / "run_arms.py")
    ra = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ra)
    seen = []
    # Replace only the engine run and the analysis; main()'s --out resolution runs for real.
    monkeypatch.setattr(ra, "run_arm", lambda engine, sev, hours, interval, out, *a: seen.append(out))
    monkeypatch.setattr(ra, "analyze", lambda sev, out: seen.append(out))
    for sev in ("1", "3"):
        for engine in ("engine", "sbml"):
            ra.main(["--engine", engine, "--severity", sev, "--horizon-hours", "0.2"])
        ra.main(["analyze", "--severity", sev])
    assert len(seen) == 6
    studies, declared = (INV_DIR / "studies").resolve(), set(_d()["studies"])
    for out in seen:
        out = pathlib.Path(out).resolve()
        # The default must be scratch output, never a committed folder (e.g. a study's data/).
        ignored = subprocess.run(["git", "check-ignore", "-q", str(out / "probe.json")], cwd=INV_DIR)
        assert ignored.returncode == 0, f"default output {out} is not gitignored, so a run could overwrite committed files"
        if out.is_relative_to(studies):
            slug = out.relative_to(studies).parts[0]
            assert slug not in OLD_STUDY_SLUGS, f"default output {out} is in retired study {slug}"
            assert slug in declared, f"default output {out} is in undeclared study {slug}"


def test_cross_refs_resolve():
    d = _d()
    dirs = {p.parent.name for p in (INV_DIR / "studies").glob("*/study.yaml")}
    for a in d["at_a_glance"]:
        assert a["study"] in dirs, f"at_a_glance references missing study {a['study']}"
    for ac in d["acceptance_criteria"]:
        assert ac["study"] in dirs, f"acceptance_criteria references missing study {ac['study']}"
