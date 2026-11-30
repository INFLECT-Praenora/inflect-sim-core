"""Run one engine on one model in an isolated subprocess.

Tellurium (roadrunner) and COPASI (basico) each statically link their own libSBML,
so loading both in one process can segfault. The contract's cross-engine verification
therefore runs the second engine here, in its own process, and reads the results back
as JSON. Invoked as ``python -m viva_simulation_core._engine_subproc`` with a JSON
spec {kind, payload, request} on stdin; writes {results, wall} to stdout. On failure it
writes {"error": "<Type>: <message>"} as the last stdout line (traceback to stderr) and
exits 1, so the caller can report a clean reason.
"""
from __future__ import annotations

import json
import sys
import traceback


def main() -> None:
    try:
        from .contract import SimulationRequest, _run

        spec = json.load(sys.stdin)
        req = SimulationRequest(**spec["request"])
        results, wall = _run(spec["kind"], spec["payload"], req.engine, req)
    except Exception as e:  # noqa: BLE001 — every failure is reported to the parent
        traceback.print_exc()
        sys.stdout.write("\n" + json.dumps({"error": " ".join(f"{type(e).__name__}: {e}".split())}) + "\n")
        raise SystemExit(1)
    json.dump({"results": results, "wall": wall}, sys.stdout)


if __name__ == "__main__":
    main()
