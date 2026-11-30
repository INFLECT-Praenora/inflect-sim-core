"""Every ecosystem git dependency is pinned to one explicit commit, everywhere.

Reads the real pyproject.toml, uv.lock and workspace.yaml (no mocks). Guards:

* uv.lock: no git source on a moving ref (``?branch=main#…`` / ``?rev=main#…``).
  A branch drifts and crashes the publish runner's ``uv sync`` (AmbiguousAuthority).
* pyproject.toml: every git pin is a full commit, a package pinned twice uses one
  commit, and uv.lock resolves that package from exactly that pin (``?rev=<pin>#<pin>``),
  so a pin uv ignores — e.g. a ``[tool.uv.sources]`` entry for a transitive-only
  package — fails here.
* workspace.yaml: each ``imports.<name>`` declares the same repo and commit pyproject installs.
"""
import pathlib
import re
from urllib.parse import parse_qs, urlsplit

try:
    import tomllib  # py3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
SHA = re.compile(r"[0-9a-f]{40}")
# "name[extra] @ git+https://host/org/repo(.git)@<ref> ; <optional marker>"
PEP508_GIT = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*@\s*git\+(\S+?)\s*(?:;.*)?$"
)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _repo(url: str) -> str:
    """Comparable repo identity: no git+ prefix, ref, query, fragment, .git or case."""
    parts = urlsplit(url.removeprefix("git+"))
    path = parts.path.split("@", 1)[0].removesuffix("/").removesuffix(".git")
    return f"{parts.netloc}{path}".lower()


def _pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _pyproject_git_pins() -> list[tuple[str, str, str, str]]:
    """(package, ref, repo, where) for every git pin declared in pyproject.toml."""
    data = _pyproject()
    project = data.get("project", {})
    uv = data.get("tool", {}).get("uv", {})
    specs = [(d, "dependencies") for d in project.get("dependencies", [])]
    for extra, deps in (project.get("optional-dependencies") or {}).items():
        specs += [(d, f"optional-dependencies.{extra}") for d in deps]
    specs += [(d, "tool.uv.override-dependencies") for d in uv.get("override-dependencies", [])]
    pins = []
    for spec, where in specs:
        m = PEP508_GIT.match(spec)
        if m:
            url = m.group(2)
            _, at, ref = urlsplit(url).path.rpartition("@")
            ref = ref if at else "<none>"
            pins.append((_norm(m.group(1)), ref, _repo(url), where))
    for name, src in (uv.get("sources") or {}).items():
        if isinstance(src, dict) and "git" in src:
            ref = src.get("rev") or src.get("branch") or src.get("tag") or "<none>"
            pins.append((_norm(name), ref, _repo(src["git"]), "tool.uv.sources"))
    return pins


def _lock_git_sources() -> dict[str, str]:
    """package -> git source URL for every git package in uv.lock."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    return {
        _norm(pkg["name"]): pkg["source"]["git"]
        for pkg in lock.get("package", [])
        if "git" in pkg.get("source", {})
    }


def test_every_lock_git_source_is_pinned_to_a_commit():
    sources = _lock_git_sources()
    assert sources, "no git sources found in uv.lock"
    bad = []
    for name, url in sources.items():
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        rev = query.get("rev", [""])[0]
        if set(query) != {"rev"} or not SHA.fullmatch(rev) or parts.fragment != rev:
            bad.append(f"{name}: {url}")
    assert not bad, (
        "uv.lock git sources not pinned to a full commit (`?rev=<sha>#<sha>`); pin each in "
        "pyproject [tool.uv] override-dependencies (transitive) or as an @<sha> direct "
        "reference (direct), then `uv lock`:\n  " + "\n  ".join(bad)
    )


def test_pyproject_git_pins_are_commits_and_match_the_lock():
    pins = _pyproject_git_pins()
    assert pins, "no git pins found in pyproject.toml"
    locked = _lock_git_sources()
    problems, seen = [], {}
    for name, ref, _, where in pins:
        if not SHA.fullmatch(ref):
            problems.append(f"{name} ({where}): ref {ref!r} is not a full commit sha")
            continue
        if seen.setdefault(name, ref) != ref:
            problems.append(f"{name} ({where}): pinned to {ref} here but {seen[name]} elsewhere")
        lock_url = urlsplit(locked.get(name, ""))
        lock_rev = parse_qs(lock_url.query).get("rev", [""])[0]
        if (lock_rev, lock_url.fragment) != (ref, ref):
            problems.append(
                f"{name} ({where}): pinned to {ref} but uv.lock has "
                f"{locked.get(name) or 'no git source'}"
            )
    assert not problems, "pyproject git pins disagree with uv.lock:\n  " + "\n  ".join(problems)


def test_workspace_import_refs_match_pyproject_pins():
    pinned = {name: (ref, repo) for name, ref, repo, _ in _pyproject_git_pins()}
    ws = yaml.safe_load((ROOT / "workspace.yaml").read_text(encoding="utf-8")) or {}
    imports = ws.get("imports") or {}
    assert imports, "no imports declared in workspace.yaml"
    problems = []
    for key, spec in imports.items():
        spec = spec if isinstance(spec, dict) else {}
        ref, source = str(spec.get("ref") or ""), str(spec.get("source") or "")
        name = _norm(str(spec.get("package") or key))
        if name not in pinned:
            problems.append(f"{key}: pyproject.toml pins no git commit for {name}")
            continue
        pin_ref, pin_repo = pinned[name]
        if ref != pin_ref:
            problems.append(f"{key}: workspace.yaml ref {ref or '<missing>'} != pyproject.toml pin {pin_ref}")
        if _repo(source) != pin_repo:
            problems.append(f"{key}: workspace.yaml source {source or '<missing>'} != pyproject.toml repo {pin_repo}")
    assert not problems, "workspace.yaml imports disagree with pyproject.toml:\n  " + "\n  ".join(problems)
