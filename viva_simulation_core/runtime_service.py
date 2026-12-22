"""A runtime service for modules: the ``simulate()`` contract over HTTP.

The host runtime (e.g. the Praenora runtime) drives **any** registered module —
a composite id, a curated ``inflect-models-db`` slug, or an SBML/Antimony model —
through the one ``simulate()`` contract over a single HTTP contract, instead of
wiring a bespoke python service per module. One ASGI app:

    GET  /health   -> {"ok", "engines_available", "engines_applicable_sbml"}
    GET  /catalog  -> {"modules": [process/step classes], "models": [runnable models]}
                      ``models`` lists the exact ``model`` strings /simulate accepts
                      (composite ids + curated slugs) — the host's discovery surface;
                      ``modules`` are composition building blocks, not runnable models.
    POST /simulate -> run a module through simulate(); returns the SimulationResult
                      (results + VerificationReport) as JSON

``POST /simulate`` body (all but ``model`` optional; mirrors ``SimulationRequest``)::

    {"model": "<composite-id | models-db slug | SBML/Antimony text>",
     "engine": "tellurium", "cross_engine": "copasi",
     "duration": 7200, "interval": 60, "observables": ["MAP", "SVR"],
     "parameters": {...}, "scenario": "aseptic-death", "model_format": "antimony",
     "rtol": 1e-6, "atol": 1e-10, "max_steps": 50000, "integrator": "cvode"}

Solver settings (``rtol``/``atol``/``max_steps``/``integrator``) tune the tellurium
SBML integrator; every default reproduces the previous fixed configuration, so a
host that omits them runs exactly as before. They let a stiff model that trips the
solver (CVODE ``CV_TOO_MUCH_WORK`` between points) be retuned rather than 422-failed.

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
    # Solver settings (tellurium/CVODE); a host runtime can retune a stiff model.
    "rtol", "atol", "max_steps", "integrator",
)


def _to_jsonable(obj: Any) -> Any:
    """Serialize a module card (pydantic model or dataclass) to a plain dict."""
    if hasattr(obj, "model_dump"):      # pydantic
        return obj.model_dump()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    return obj


def _runnable_models(core: Any = None) -> list:
    """The models ``/simulate`` can actually run, each with the exact ``model``
    string to pass — every registered **composite** id plus every curated
    **inflect-models-db** slug. This is the discovery surface a host runtime (the
    Praenora simulation provider) reads to know what it can simulate; the process /
    step classes under ``/catalog``'s ``modules`` are composition building blocks,
    NOT runnable models. Best-effort: never raises (a missing registry / no
    models-db yields fewer entries, not an error)."""
    models: list = []
    try:
        # Importing the composites package registers every @composite_generator;
        # build_core() also chains the workspace's imports. Either way the registry
        # is populated before we read it.
        import viva_simulation_core.composites  # noqa: F401 — registration side effect
        from process_bigraph.composite_generator import _REGISTRY

        for cid in sorted(_REGISTRY):
            # Curated models are registered as a modelsdb_* composite too; surface
            # them once, under their user-facing slug (below), not this internal id.
            if "modelsdb_" in cid or cid.startswith("inflect_models_db."):
                continue
            models.append({"model": cid, "kind": "composite", "name": cid.rsplit(".", 1)[-1]})
    except Exception:  # noqa: BLE001
        _log.debug("could not enumerate composites for /catalog", exc_info=True)
    try:
        from .models_db import list_models

        for slug in sorted(list_models()):
            models.append({"model": slug, "kind": "curated-model", "source": "inflect-models-db"})
    except Exception:  # noqa: BLE001
        _log.debug("could not enumerate curated slugs for /catalog", exc_info=True)
    return models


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
        # `modules` = process/step classes (composition building blocks).
        # `models`  = what you can actually pass as /simulate's `model` (composite
        #             ids + curated slugs) — the host runtime's discovery surface.
        return JSONResponse({
            "modules": [_to_jsonable(m) for m in catalog()],
            "models": _runnable_models(),
        })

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

    async def _simulate_ensemble(request):
        from .contract import SimulationFailed, _looks_like_path
        from .ensemble import EnsembleMember, EnsembleRequest, simulate_ensemble
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "request body must be JSON"}, status_code=400)
        if not isinstance(body, dict) or "members" not in body:
            return JSONResponse({"error": "body needs a 'members' list"}, status_code=400)
        if not body.get("out_uri") or not isinstance(body["out_uri"], str):
            return JSONResponse({"error": "body needs an 'out_uri' string"}, status_code=400)
        raw = body["members"]
        if not isinstance(raw, list) or not raw:
            return JSONResponse({"error": "'members' must be a non-empty list", "kind": "ValueError"},
                                status_code=422)
        member_fields = {f.name for f in dataclasses.fields(EnsembleMember)}
        members = []
        for m in raw:
            if not isinstance(m, dict) or not isinstance(m.get("model"), str) or not m["model"]:
                return JSONResponse({"error": "each member needs a 'model' string", "kind": "ValueError"},
                                    status_code=422)
            if _looks_like_path(m["model"]):
                return JSONResponse({"error": "member model must be inline SBML/Antimony text, a registered "
                                              "composite id or a curated-model slug; the service does not read files",
                                     "kind": "ValueError"}, status_code=422)
            members.append(EnsembleMember(**{k: v for k, v in m.items() if k in member_fields}))
        req_fields = {f.name for f in dataclasses.fields(EnsembleRequest)}
        try:
            req = EnsembleRequest(**{k: body[k] for k in req_fields if k in body})
            result = simulate_ensemble(members, req, out_uri=body["out_uri"])
            return JSONResponse(result.as_dict())
        except (ValueError, RuntimeError, SimulationFailed) as e:
            return JSONResponse({"error": str(e), "kind": type(e).__name__}, status_code=422)
        except Exception as e:
            _log.exception("POST /simulate_ensemble failed")
            return JSONResponse({"error": "internal error while running the ensemble (see the server log)",
                                 "kind": type(e).__name__}, status_code=500)

    return Starlette(routes=[
        Route("/health", _health, methods=["GET"]),
        Route("/catalog", _catalog, methods=["GET"]),
        Route("/simulate", _simulate, methods=["POST"]),
        Route("/simulate_ensemble", _simulate_ensemble, methods=["POST"]),
    ])
