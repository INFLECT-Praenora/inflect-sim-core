"""Run one engine on one model in an isolated subprocess.

Tellurium (roadrunner) and COPASI (basico) each statically link their own libSBML,
so loading both in one process can segfault. The contract's cross-engine verification
therefore runs the second engine here, in its own process, and reads the results back
as JSON. Invoked as ``python -m viva_simulation_core._engine_subproc`` with a JSON
spec {kind, payload, request} on stdin. Stdout carries exactly one JSON document:
{results, wall}, or {"error": "<Type>: <message>"} with exit status 1 (traceback on
stderr). Everything else written to stdout during the run goes to stderr.
"""
from __future__ import annotations

import json
import os
import sys
import traceback


def main() -> None:
    # Engines and their native libraries may write to fd 1 at any time (C stdio on a
    # pipe can flush as late as process exit), which would corrupt the reply. Keep the
    # real stdout for the reply alone and point fd 1 at stderr for everything else.
    reply = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    status = 0
    try:
        from .contract import SimulationRequest, _run

        spec = json.load(sys.stdin)
        req = SimulationRequest(**spec["request"])
        results, wall, _profile = _run(spec["kind"], spec["payload"], req.engine, req)
        doc = json.dumps({"results": results, "wall": wall})
    except Exception as e:  # noqa: BLE001 — every failure is reported to the parent
        traceback.print_exc()
        doc = json.dumps({"error": " ".join(f"{type(e).__name__}: {e}".split())})
        status = 1
    with reply:
        reply.write(doc)
    if status:
        raise SystemExit(status)


if __name__ == "__main__":
    main()
