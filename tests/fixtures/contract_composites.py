"""Composites shaped to exercise simulate()'s composite path (tests/test_contract_composite.py).

Put this directory on PYTHONPATH and run the composite id
``contract_composites.<name>``: ``_run_composite`` imports this module for an
unregistered id, and ``@composite_generator`` registers each generator below as
``contract_composites.<name>``.

The step counters make a composite's step observable: an ``UpdateCounter`` process
adds 1 to the emitted ``updates`` store each time it updates, so ``updates`` at time
``t`` is ``t / step``.
"""
from __future__ import annotations

from process_bigraph import Process
from process_bigraph.composite_generator import composite_generator

from viva_simulation_core.composites.lotka_volterra import make_lotka_volterra_composite
from viva_simulation_core.core import build_core


class UpdateCounter(Process):
    """Adds 1 to ``updates`` on every update."""
    config_schema = {}

    def inputs(self):
        return {}

    def outputs(self):
        return {"updates": "float"}

    def update(self, state, interval):
        return {"updates": 1.0}


def _counter_document(core, step: float) -> dict:
    core.register_link("UpdateCounter", UpdateCounter)
    return {
        "counter": {"_type": "process", "address": "local:UpdateCounter", "config": {},
                    "interval": float(step), "inputs": {}, "outputs": {"updates": ["updates"]}},
        "updates": 0.0,
        "emitter": {"_type": "step", "address": "local:RAMEmitter",
                    "config": {"emit": {"updates": "float", "global_time": "float"}},
                    "inputs": {"updates": ["updates"], "global_time": ["global_time"]}},
    }


@composite_generator(
    name="step_counter",
    parameters={"interval_s": {"type": "float", "default": 10.0, "description": "step"}},
    core_extensions=[build_core])
def step_counter(core=None, *, interval_s: float = 10.0) -> dict:
    """An update counter whose step is the declared ``interval_s`` (default 10)."""
    return _counter_document(core, interval_s)


@composite_generator(name="fixed_step_counter", core_extensions=[build_core])
def fixed_step_counter(core=None) -> dict:
    """An update counter at a fixed step of 10, declaring no step parameter."""
    return _counter_document(core, 10.0)


@composite_generator(name="ambiguous_a", core_extensions=[build_core])
def ambiguous_a(core=None) -> dict:
    """Lotka-Volterra plus an emitted top-level store ``a``, a name the model's
    parameters store also carries (its prey birth rate)."""
    doc = make_lotka_volterra_composite(core, interval_s=0.1)
    doc["a"] = 1.0
    doc["emitter"]["config"]["emit"]["a"] = "float"
    doc["emitter"]["inputs"]["a"] = ["a"]
    return doc
