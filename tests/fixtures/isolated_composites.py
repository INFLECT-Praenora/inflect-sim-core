"""Composites that misbehave the way native engines can, for tests of the real
isolated-engine subprocess (``viva_simulation_core._engine_subproc``).

Put this directory on the child's PYTHONPATH and run the composite id
``isolated_composites.<name>``: ``_run_composite`` imports this module for an
unregistered id, and ``@composite_generator`` registers each generator below as
``isolated_composites.<name>``. Each misbehaviour happens while the composite is
being built, i.e. during the isolated run.
"""
from __future__ import annotations

import atexit
import ctypes
import os
import time

from process_bigraph.composite_generator import composite_generator

from viva_simulation_core.composites.sepsis_sbml import make_sepsis_sbml_composite
from viva_simulation_core.core import build_core


def _chatter() -> None:
    os.write(1, b"engine chatter on fd 1\n")                  # unbuffered write to fd 1
    ctypes.CDLL(None).printf(b"native printf chatter\n")     # C stdio: when it reaches fd 1 depends on buffering
    atexit.register(print, "engine shutdown chatter")         # printed at interpreter exit, after any reply


@composite_generator(name="chatty", core_extensions=[build_core])
def chatty(core=None, **kwargs) -> dict:
    """The sepsis SBML composite, built after writing to stdout at both levels."""
    _chatter()
    return make_sepsis_sbml_composite(core, **kwargs)


@composite_generator(name="chatty_failing", core_extensions=[build_core])
def chatty_failing(core=None, **kwargs) -> dict:
    """Writes to stdout at both levels, then fails with a multi-line message."""
    _chatter()
    raise RuntimeError("engine exploded\nwhile integrating")


@composite_generator(name="hard_crash", core_extensions=[build_core])
def hard_crash(core=None, **kwargs) -> dict:
    """Dies without Python cleanup (as a segfaulting engine would): no JSON reply."""
    _chatter()
    os.write(2, b"fatal: native engine aborted\n")
    os._exit(3)


@composite_generator(name="hang", core_extensions=[build_core])
def hang(core=None, **kwargs) -> dict:
    """Never finishes within a test's timeout."""
    time.sleep(120)
    raise RuntimeError("unreachable")
