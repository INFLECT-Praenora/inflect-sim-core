"""simulate() on a registered composite: step, output grid, and observables (#39).

Real composite runs, out-of-process for the same reason as test_contract (roadrunner
is a native extension that can crash the interpreter when churned in one pytest process).
tests/fixtures/contract_composites.py supplies small test composites (a step counter
with and without a step parameter, and a composite with an ambiguous observable).
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
SEPSIS = "viva_simulation_core.composites.sepsis_sbml.sepsis_sbml"
VALVE = "viva_simulation_core.composites.sepsis_sbml_eventfree_valve.sepsis_sbml_eventfree_valve"
HYBRID = "viva_simulation_core.composites.sepsis_hybrid.sepsis_hybrid"
COSIM = "viva_simulation_core.composites.sepsis_cosim.sepsis_cosim"
LV = "viva_simulation_core.composites.lotka_volterra.lotka_volterra"
COUNTER = "contract_composites.step_counter"              # declares interval_s (default 10)
FIXED_COUNTER = "contract_composites.fixed_step_counter"  # fixed step 10, no step parameter

needs_tellurium = pytest.mark.skipif(
    __import__("importlib").util.find_spec("viva_tellurium") is None,
    reason="viva_tellurium not installed")


def _run(snippet: str) -> dict:
    """Run `snippet` in a fresh interpreter; it must set `out` to a JSON-serializable value.
    An exception raised by the snippet comes back as {"error": [type name, message]}."""
    code = textwrap.dedent("""
        import json
        from viva_simulation_core import simulate, SimulationRequest
        try:
        {body}
        except Exception as e:
            out = {{"error": [type(e).__name__, str(e)]}}
        print("RESULT" + json.dumps(out))
    """).format(body=textwrap.indent(textwrap.dedent(snippet), "    "))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(FIXTURES)])}
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=600)
    assert p.returncode == 0, f"subprocess failed: {p.stderr[-800:]}"
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


def _distinct(times):
    # For the oracles only: their chunked run() loops repeat a row at each run() boundary
    # (vivarium-collective/process-bigraph#296, present in the pinned process-bigraph).
    # simulate() makes one run() call, so its own times are compared exactly, which holds
    # whether or not that upstream bug is fixed.
    return sorted(set(times))


def _at_distinct(res, key):
    """{time: value} over the distinct time points (a repeated row repeats its value)."""
    return dict(zip(res["time"], res[key]))


def _main_run(cid, duration, observables):
    """Snippet: the composite run the way origin/main ran a default request (no step
    passed in, run() in 60 s chunks, every emitted row), as an oracle."""
    return f"""
        import importlib
        from process_bigraph import Composite, gather_emitter_results
        from process_bigraph.emitter import RAMEmitter
        from process_bigraph.composite_spec import get as get_spec
        from viva_simulation_core.core import build_core
        importlib.import_module("{cid}".rsplit(".", 1)[0])
        core = build_core(); core.register_link("ram-emitter", RAMEmitter)
        doc = get_spec("{cid}").to_document({{}}, core=core)
        sim = Composite({{"state": doc.get("state", doc)}}, core=core)
        for _ in range(int({duration} / 60)):
            sim.run(60.0)
        rows = gather_emitter_results(sim)[("emitter",)]
        ref = {{"time": [r["global_time"] for r in rows],
               **{{k: [r["parameters"][k] for r in rows] for k in {observables!r}}}}}
    """


# --- the step and the output grid (step counter: `updates` at time t is t / step) ---

@pytest.mark.parametrize("interval, step, duration", [
    (None, 10.0, 60.0),    # no interval: the composite's own step, every emitted row
    (5.0, 5.0, 60.0),      # finer than the default: the step follows the interval
    (20.0, 10.0, 60.0),    # coarser: the default step, output thinned to the grid
    (60.0, 10.0, 60.0),    # never coarsened past the default
    (25.0, 6.25, 75.0),    # uneven: the largest decimal step <= 10 that divides 25
])
def test_composite_step_and_grid(interval, step, duration):
    r = _run(f'out = simulate("{COUNTER}", duration={duration}, interval={interval}, '
             f'observables=["updates"]).results')
    grid = step if interval is None else interval
    assert r["time"] == [i * grid for i in range(int(duration / grid) + 1)]
    assert all(u == t / step for t, u in zip(r["time"], r["updates"]))


def test_composite_step_set_by_caller_wins_and_grid_follows_interval():
    # Regression (review): the earlier version of this test used the default step, so it
    # could not fail. A caller's interval_s=5 is the step; the grid still follows interval=20.
    r = _run(f'out = simulate("{COUNTER}", SimulationRequest(duration=60, interval=20, '
             f'observables=["updates"], parameters={{"interval_s": 5.0}})).results')
    assert r["time"] == [0.0, 20.0, 40.0, 60.0]
    assert all(u == t / 5.0 for t, u in zip(r["time"], r["updates"]))


@pytest.mark.parametrize("interval, times", [
    (20.0, [0.0, 20.0, 40.0, 60.0]),
    (5.0, [0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0]),   # only grid times on its updates
    (15.0, [0.0, 30.0, 60.0]),
])
def test_composite_without_step_parameter_is_only_thinned(interval, times):
    # No step parameter: the step stays 10, and only grid times that land on one of its
    # updates are returned (never a row from a run() boundary, which exists only
    # because of process-bigraph#296).
    r = _run(f'out = simulate("{FIXED_COUNTER}", duration=60, interval={interval}, '
             f'observables=["updates"]).results')
    assert r["time"] == times
    assert all(u == t / 10.0 for t, u in zip(r["time"], r["updates"]))


def test_composite_grid_stops_at_duration_when_not_a_multiple():
    # Review: n = round(duration / interval) chunks used to stop at 90 (or overrun to 100).
    r = _run(f'out = simulate("{COUNTER}", duration=100, interval=30, observables=["updates"]).results')
    assert r["time"] == [0.0, 30.0, 60.0, 90.0]
    assert r["updates"] == [0.0, 3.0, 6.0, 9.0]


def test_composite_duration_shorter_than_interval_returns_the_start():
    r = _run(f'out = simulate("{COUNTER}", duration=20, interval=25, observables=["updates"]).results')
    assert r == {"time": [0.0], "updates": [0.0]}


@pytest.mark.parametrize("step, interval", [
    (7.0, 20.0),        # does not divide the interval
    (0.0, 20.0),        # not positive
    (2.5e-5, 1e-4),     # process-bigraph's time rounding would run it as 3e-05
])
def test_composite_caller_step_must_land_on_the_grid(step, interval):
    r = _run(f'out = simulate("{COUNTER}", SimulationRequest(duration={4 * interval}, interval={interval}, '
             f'observables=["updates"], parameters={{"interval_s": {step}}})).results')
    kind, msg = r["error"]
    assert kind == "ValueError" and "is not a positive step that divides" in msg


def test_composite_step_off_the_time_grid_raises():
    # process-bigraph reads a step's precision off str(step): 2.5e-05 would run as 3e-05.
    r = _run(f'out = simulate("{COUNTER}", duration=1e-4, interval=2.5e-5, observables=["updates"]).results')
    kind, msg = r["error"]
    assert kind == "ValueError" and "decimal time grid" in msg


@needs_tellurium
@pytest.mark.parametrize("interval", [5.0, 20.0])
def test_sepsis_interval_sets_output_grid(interval):
    # Regression: sepsis_sbml emitted on its own 10 s grid whatever interval was asked for.
    r = _run(f'out = simulate("{SEPSIS}", duration=60, interval={interval}, observables=["MAP"]).results')
    assert r["time"] == [i * interval for i in range(int(60 / interval) + 1)]
    assert len(r["MAP"]) == len(r["time"])


@needs_tellurium
@pytest.mark.parametrize("cid", [VALVE, HYBRID])
def test_default_request_keeps_the_composite_step(cid):
    # Regression (review): passing the request's default interval (60) in as interval_s
    # made these composites fail with CVODE CV_TOO_MUCH_WORK. A request with no interval
    # runs the composite at its own step and matches origin/main's run point for point.
    if cid == HYBRID:
        pytest.importorskip("viva_impulse")
    r = _run(f'res = simulate("{cid}", duration=120, observables=["MAP", "PB"]).results\n'
             + textwrap.dedent(_main_run(cid, 120, ["MAP", "PB"]))
             + 'out = {"res": res, "ref": ref}\n')
    res, ref = r["res"], r["ref"]
    assert res["time"] == _distinct(ref["time"]) == [0.0, 10.0, 20.0, 30.0, 40.0, 50.0,
                                                                60.0, 70.0, 80.0, 90.0, 100.0,
                                                                110.0, 120.0]
    for k in ("MAP", "PB"):
        got, want = _at_distinct(res, k), _at_distinct(ref, k)
        assert [got[t] for t in sorted(got)] == pytest.approx([want[t] for t in sorted(want)], rel=1e-9)


@needs_tellurium
def test_explicit_coarse_interval_does_not_coarsen_the_step():
    # Regression (review): interval=60 was passed in as the valve's step and CVODE failed.
    r = _run(f'out = simulate("{VALVE}", duration=60, interval=60, observables=["MAP"]).results')
    assert "error" not in r, r
    assert r["time"] == [0.0, 60.0]


@pytest.mark.slow
@needs_tellurium
def test_explicit_hour_interval_does_not_coarsen_the_step():
    r = _run(f'out = simulate("{VALVE}", duration=3600, interval=3600, observables=["MAP"]).results')
    assert "error" not in r, r
    assert r["time"] == [0.0, 3600.0]


@needs_tellurium
def test_coupled_composite_result_does_not_depend_on_output_interval():
    # Regression (review): in sepsis_cosim interval_s is the engine<->controller coupling
    # step; passing interval=600 in as that step changed PB(3600) from 0.357 to 0.729 (with
    # verification still passing). The step stays at the 60 s default, so a 120 s grid
    # is the 60 s run read at its shared points.
    r = _run(f"""
        fine = simulate("{COSIM}", duration=240, interval=60, observables=["PB", "drug"]).results
        coarse = simulate("{COSIM}", duration=240, interval=120, observables=["PB", "drug"]).results
        out = {{"fine": fine, "coarse": coarse}}
    """)
    fine, coarse = r["fine"], r["coarse"]
    assert coarse["time"] == [0.0, 120.0, 240.0]
    for k in ("PB", "drug"):
        f, c = _at_distinct(fine, k), _at_distinct(coarse, k)
        assert [c[t] for t in sorted(c)] == pytest.approx([f[t] for t in sorted(c)], rel=1e-7)
    assert coarse["drug"][-1] > 0.0          # the controller dosed: the loop is live


@needs_tellurium
def test_sbml_default_interval_is_unchanged():
    # interval=None (the request default) keeps the SBML output every 60 time units.
    sbml = ROOT / "workspace/investigations/biogears-sbml-sepsis/sources/biogears_sepsis.xml"
    r = _run(f'o = simulate({str(sbml)!r}, duration=120, observables=["MAP"])\n'
             'out = {"time": o.results["time"], "interval": o.provenance["interval"]}\n')
    assert r == {"time": [0.0, 60.0, 120.0], "interval": 60.0}


@needs_tellurium
def test_cli_simulate_default_interval_is_unchanged():
    sbml = ROOT / "workspace/investigations/biogears-sbml-sepsis/sources/biogears_sepsis.xml"
    p = subprocess.run([sys.executable, "-m", "viva_simulation_core.cli", "simulate", str(sbml),
                        "--duration", "120", "--observables", "MAP"],
                       capture_output=True, text=True, timeout=600,
                       env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert p.returncode == 0, p.stderr[-800:]
    assert "points: 3" in p.stdout


# --- observables from any store ---

@needs_tellurium
def test_composite_species_observables_resolve():
    # Regression: X/Y live in the species array, not the parameters store, so they came
    # back as empty lists. The oracle is an independent roadrunner run of the same model.
    r = _run(f"""
        from viva_simulation_core.composites.lotka_volterra import LV_ANTIMONY
        import tellurium as te
        res = simulate("{LV}", duration=0.3, interval=0.1, observables=["X", "Y"]).results
        rr = te.loada(LV_ANTIMONY)
        # the composite's TelluriumProcess tolerances (make_tellurium_document defaults)
        rr.integrator.relative_tolerance = 1e-8
        rr.integrator.absolute_tolerance = 1e-10
        ref = rr.simulate(0, 0.3, 4, ["time", "X", "Y"])
        out = {{"res": res, "ref": {{k: [float(x) for x in ref[:, i]] for i, k in enumerate(["time", "X", "Y"])}}}}
    """)
    res, ref = r["res"], r["ref"]
    assert len(res["X"]) == len(res["Y"]) == len(res["time"])
    assert res["time"] == pytest.approx(ref["time"])
    assert res["X"][0] == 10.0 and res["Y"][0] == 5.0           # the model's initial state
    assert res["X"][-1] < 6.0 and res["Y"][-1] > 11.0            # prey falls, predator rises
    for k in ("X", "Y"):   # every time point matches the independent run
        assert res[k] == pytest.approx(ref[k], rel=1e-6)


@needs_tellurium
def test_composite_default_observables_include_species():
    # Regression: the default returned only the parameters store (LV's rate constants).
    r = _run(f'out = simulate("{LV}", duration=0.3).results')
    assert [k for k in r if k != "time"] == ["X", "Y", "a", "b", "d"]
    assert r["time"] == pytest.approx([0.0, 0.1, 0.2, 0.3])
    assert all(len(r[k]) == len(r["time"]) for k in r)


@needs_tellurium
def test_composite_top_level_store_observable_resolves():
    # The controller's `drug` / `treating` telemetry are top-level stores. The oracle is
    # the composite's own extractor (extract_cosim) over an identical direct run.
    r = _run(f"""
        from process_bigraph import Composite, gather_emitter_results
        from process_bigraph.emitter import RAMEmitter
        from viva_simulation_core.core import build_core
        from viva_simulation_core.composites.sepsis_cosim import make_sepsis_cosim_composite, extract_cosim
        res = simulate("{COSIM}", duration=180, interval=60, observables=["drug", "treating", "PB"]).results
        core = build_core(); core.register_link("ram-emitter", RAMEmitter)
        sim = Composite({{"state": make_sepsis_cosim_composite(interval_s=60.0)}}, core=core)
        for _ in range(3):
            sim.run(60.0)
        ref = extract_cosim(gather_emitter_results(sim)[("emitter",)])
        out = {{"res": res, "ref": {{k: ref[k] for k in ("time", "drug", "treating", "blood_pathogen")}}}}
    """)
    res, ref = r["res"], r["ref"]
    assert res["time"] == _distinct(ref["time"]) == [0.0, 60.0, 120.0, 180.0]
    for k, ref_k in (("drug", "drug"), ("treating", "treating"), ("PB", "blood_pathogen")):
        got, want = _at_distinct(res, k), _at_distinct(ref, ref_k)
        assert [got[t] for t in sorted(got)] == pytest.approx([want[t] for t in sorted(want)], rel=1e-6)
    assert res["drug"][-1] > 0.0


@needs_tellurium
def test_composite_unknown_observable_raises_with_suggestions():
    # Regression: an observable found nowhere came back as an empty series. Sepsis has ~700
    # names, so the message carries close matches and the count, not the whole list.
    r = _run(f'out = simulate("{SEPSIS}", duration=20, interval=10, observables=["MAP", "MAPP"]).results')
    kind, msg = r["error"]
    assert kind == "ValueError"
    assert "'MAPP'" in msg and "'MAP'" in msg and " names; closest: " in msg
    assert len(msg) < 400


def test_composite_unknown_observable_lists_all_names_when_few():
    r = _run(f'out = simulate("{COUNTER}", duration=20, observables=["update"]).results')
    kind, msg = r["error"]
    assert kind == "ValueError" and msg.endswith("(1 names; closest: ['updates']): ['updates']")


@pytest.mark.parametrize("name", ["time", "global_time"])
def test_composite_time_axis_is_not_an_observable(name):
    # Regression (review): requesting "time" silently replaced the time axis.
    r = _run(f'out = simulate("{COUNTER}", duration=20, observables=["{name}"]).results')
    kind, msg = r["error"]
    assert kind == "ValueError" and "time axis" in msg


@needs_tellurium
def test_composite_ambiguous_observable_raises():
    # `a` is both a top-level store and a key of the parameters store.
    r = _run('out = simulate("contract_composites.ambiguous_a", duration=0.2, interval=0.1, '
             'observables=["a"]).results')
    kind, msg = r["error"]
    assert kind == "ValueError" and "ambiguous" in msg and "['a', 'parameters']" in msg
