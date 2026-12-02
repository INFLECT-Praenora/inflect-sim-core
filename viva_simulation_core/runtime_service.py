"""A runtime service for modules: the ``simulate()`` contract over HTTP.

The host runtime (e.g. the Praenora runtime) drives **any** registered module —
a composite id, a curated ``inflect-models-db`` slug, or an SBML/Antimony model —
through the one ``simulate()`` contract over a single HTTP contract, instead of
wiring a bespoke python service per module. One ASGI app:

    GET  /health   -> {"ok", "engines_available", "engines_applicable_sbml"}
    GET  /catalog  -> the registered modules (name, kind, config_schema)
    POST /simulate -> run a module through simulate(); returns the SimulationResult
                      (results + VerificationReport) as JSON

``POST /simulate`` body (all but ``model`` optional; mirrors ``SimulationRequest``)::

    {"model": "<composite-id | models-db slug | SBML/Antimony text>",
     "engine": "tellurium", "cross_engine": "copasi",
     "duration": 7200, "interval": 60, "observables": ["MAP", "SVR"],
     "parameters": {...}, "scenario": "aseptic-death", "model_format": "antimony"}

An engine the model cannot use (``EngineNotApplicable`` / ``EngineNotInstalled``),
a model simulate() cannot read, or a scenario on a non-slug is a 422 with the
actionable message — the host sees ``simulate()``'s own error contract. An engine
failing mid-run (``SimulationFailed``) is a 422 too; any other error is a JSON 500
naming only the exception type (the traceback goes to the server log). NaN/inf in
the results are sent as null. Deliberately minimal: no worker pool, auth,
TTL, or persistence — the capability + contract, for the host runtime to wrap.
"""
from __future__ import annotations

import dataclasses
import logging
import math
from typing import Any

_log = logging.getLogger(__name__)

# Request fields the service forwards to SimulationRequest (model + scenario are
# handled separately; everything else is a SimulationRequest field).
_REQUEST_FIELDS = (
    "duration", "interval", "observables", "engine", "model_format",
    "parameters", "cross_engine", "tolerance", "bounds", "verify",
)


def _to_jsonable(obj: Any) -> Any:
    """Serialize a module card (pydantic model or dataclass) to a plain dict."""
    if hasattr(obj, "model_dump"):      # pydantic
        return obj.model_dump()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    return obj


def _json_safe(obj: Any) -> Any:
    """JSON has no NaN/inf (Starlette's encoder refuses them): send a non-finite float as null.
    The verification's ``finite`` flag still says the run produced one."""
    if hasattr(obj, "tolist") and type(obj).__module__ == "numpy":   # numpy scalar or array
        obj = obj.tolist()
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def runtime_app() -> Any:
    """Build the module-runtime ASGI app. Requires starlette (``[serve]`` extra)."""
    try:
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route
    except ImportError as e:  # pragma: no cover - exercised only without starlette
        raise ImportError(
            "runtime_app needs starlette — install it with: pip install 'simulation-core[serve]'"
        ) from e

    async def _health(request):
        from .engines import available_engines, applicable_engines
        return JSONResponse({
            "ok": True,
            "engines_available": sorted(available_engines()),
            "engines_applicable_sbml": sorted(applicable_engines("sbml")),
        })

    async def _catalog(request):
        from .orchestration import catalog
        return JSONResponse({"modules": [_to_jsonable(m) for m in catalog()]})

    async def _simulate(request):
        from .contract import simulate, SimulationFailed, _looks_like_path
        from .engines import EngineUnavailable
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "request body must be JSON"}, status_code=400)
        if not isinstance(body, dict) or not body.get("model"):
            return JSONResponse({"error": "body needs a 'model' field"}, status_code=400)

        model = body["model"]
        if _looks_like_path(model):
            # simulate() reads a model from a local path; over HTTP that would expose the server's files.
            return JSONResponse({"error": "model must be inline SBML/Antimony text, a registered composite id "
                                          "or a curated-model slug; the service does not read files",
                                 "kind": "ValueError"}, status_code=422)
        scenario = body.get("scenario")
        kwargs = {k: body[k] for k in _REQUEST_FIELDS if k in body}
        try:
            out = simulate(model, scenario=scenario, **kwargs)
            return JSONResponse(_json_safe(dataclasses.asdict(out)))
        except EngineUnavailable as e:   # EngineNotApplicable / EngineNotInstalled
            return JSONResponse({"error": str(e), "kind": type(e).__name__}, status_code=422)
        except (ValueError, FileNotFoundError, KeyError, ModuleNotFoundError) as e:
            # bad model / unresolvable composite id / missing engine module — a
            # client error (422) with the actionable message, never a 500 stack.
            return JSONResponse({"error": str(e), "kind": type(e).__name__}, status_code=422)
        except SimulationFailed as e:   # the engine took the model but failed mid-run
            return JSONResponse({"error": str(e), "kind": "SimulationFailed"}, status_code=422)
        except Exception as e:   # a defect, not the request: log it; don't send internals to the client
            _log.exception("POST /simulate failed")
            return JSONResponse({"error": "internal error while running the model (see the server log)",
                                 "kind": type(e).__name__}, status_code=500)

    return Starlette(routes=[
        Route("/health", _health, methods=["GET"]),
        Route("/catalog", _catalog, methods=["GET"]),
        Route("/simulate", _simulate, methods=["POST"]),
    ])
