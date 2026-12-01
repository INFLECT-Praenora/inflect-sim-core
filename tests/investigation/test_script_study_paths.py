"""The investigation-level scripts read and write only declared studies, and write only
charts those studies list.

The study restructure retired six study folders. Scripts that still named one either
crashed on input that is no longer there or recreated a folder that
test_no_old_validation_slugs_remain forbids. Running a script is too heavy for the fast
suite (engine runs, plotting), so these tests resolve each script's paths statically,
from the string literals in its syntax tree:
- every path component shaped like a study folder (`NN-slug`) must be a study declared in
  investigation.yaml;
- every literal shaped like a chart file stem (`NN_name`, optionally with .svg/.png/
  .meta.json) must be a chart that one of the script's studies lists: named in its
  study.yaml and present in its charts/. The workbench renders every charts/*.svg, so an
  unlisted chart a script writes there would show up in the published study report.
A path or chart name built at runtime (f-string arithmetic, concatenation) is invisible
to these checks.
"""
import ast
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
INV_DIR = ROOT / "workspace/investigations/biogears-sbml-sepsis"
STUDY_DIR = re.compile(r"\d{2}-[a-z][a-z0-9-]*")
CHART = re.compile(r"(\d{2}_[a-z0-9_]+)(?:\.svg|\.png|\.meta\.json)?")
SCRIPTS = sorted(INV_DIR.glob("*.py"))


def _literals(script):
    tree = ast.parse(script.read_text(encoding="utf-8"), filename=str(script))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def _named_studies(script):
    return {part for s in _literals(script) for part in s.split("/") if STUDY_DIR.fullmatch(part)}


def _named_charts(script):
    return {m.group(1) for s in _literals(script) if (m := CHART.fullmatch(s))}


def _declared():
    return set(yaml.safe_load((INV_DIR / "investigation.yaml").read_text(encoding="utf-8"))["studies"])


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_script_names_only_declared_studies(script):
    named = _named_studies(script)
    # Every one of these scripts reads or writes a study folder. Finding none means the
    # paths are built in a way this test cannot see, so it would prove nothing.
    assert named, f"{script.name}: no study folder found among its string literals"
    undeclared = sorted(named - _declared())
    assert not undeclared, f"{script.name} names studies not in investigation.yaml: {undeclared}"


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_script_writes_only_listed_charts(script):
    studies = [INV_DIR / "studies" / s for s in sorted(_named_studies(script) & _declared())]
    unlisted = sorted(
        chart for chart in _named_charts(script)
        if not any(chart in (st / "study.yaml").read_text(encoding="utf-8")
                   and (st / "charts" / f"{chart}.svg").is_file() for st in studies))
    assert not unlisted, (f"{script.name} writes charts no study it names lists "
                          f"(in study.yaml and charts/): {unlisted}")
