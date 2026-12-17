"""simcore-predict: the Praenora predict step (capability pmp.predict@0.1.0) on inflect-sim-core.

The thin class the runtime calls. Each tick it takes the step's inputs `candidates`
(pmp.candidate-set) and `observations` (pmp.observation-batch), runs every candidate model forward
from the window's end with inflect-sim-core, and returns the output `predictions`
(pmp.prediction-set). Each candidate's model travels inline, as a data: URI; the module reads and
writes no files. The members run through sim-core's simulate_ensemble where the runtime's Python
environment has it, else through simulate() one by one (diagnostics() says which). All the work is in core.py; this file only translates between the runtime's
documents and core.predict, and keeps counts for diagnostics().

Parameters (defaults in brackets):
  horizon [10]          how far past the window's end to forecast, in the data's time unit
  output_interval [1]   spacing of the output times, in the data's time unit
  engine ["tellurium"]  sim-core engine
  variables [identity]  {variable_id: model species id}; default: each observed variable_id is a species id
  time_scale [1]        model time units per data time unit
"""

from praenora import sdk

from . import core

_NAME = "simcore-predict"


def _invalid(message, status="INVALID_ARGUMENT"):
    raise sdk.Error(getattr(sdk.Status, status, sdk.Status.INVALID_ARGUMENT), _NAME + ": " + message)


def _input(document, port):
    """The `data` of the input `port` of an invocation document."""
    inputs = document.get("inputs")
    envelope = inputs.get(port) if isinstance(inputs, dict) else None
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if not isinstance(data, dict):
        _invalid("the required input %s is missing" % port)
    return data


class Predict(sdk.Module):
    def __init__(self, context):
        super().__init__(context)
        raw = context.document.get("parameters")
        try:
            self.parameters = core.parameters(raw if isinstance(raw, dict) else None)
        except core.PredictError as e:
            _invalid(str(e))
        self.ticks = 0
        self.members = 0
        self.failed_members = 0
        self.rows = 0
        self.simulation = None

    def invoke(self, document):
        candidates = _input(document, "candidates")
        observations = _input(document, "observations")
        try:
            info = {}
            data = core.predict(candidates, observations, self.parameters, info)
        except core.PredictError as e:
            _invalid(str(e), e.status)
        members = data["x-members"]
        self.ticks += 1
        self.members += len(members)
        self.failed_members += sum(1 for m in members if not m["used"])
        self.rows += len(data["predictions"])
        self.simulation = info.get("simulation")
        host = self.context.host
        if host.log_enabled(sdk.LogLevel.INFO):
            host.log(sdk.LogLevel.INFO, "%d of %d members used, %d prediction rows"
                     % (sum(1 for m in members if m["used"]), len(members), len(data["predictions"])))
        return {"outputs": {"predictions": {"data": data}}}

    def diagnostics(self):
        return {"ticks": self.ticks, "members": self.members,
                "failed_members": self.failed_members, "predictions": self.rows,
                "simulation": self.simulation}
