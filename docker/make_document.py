"""Write a trial archive for compose-api's runner, as the workbench sends one: ``make_document.py WORKSPACE OUT.omex NAME``.

``cosim``: ``sepsis_cosim``, the Tellurium sepsis physiology in closed loop with this package's
``AntibioticControllerProcess`` (severity 3, treated, 60 s ticks). ``biogears``: viva-biogears' ``biogears_sepsis``
(severe, 60 s ticks), the base image's own engine, to check it still runs on this image's process-bigraph.

The document is made by the workbench's own export for compose-api (``vivarium_workbench.lib.remote_run_compose``):
``export_document`` builds the composite with ``local:<module>.<Class>`` addresses and JSON values, and
``workspace_files`` replaces each workspace file the document names (the SBML model) by its bare name. The archive
holds the document and those files; compose-api's runner unpacks it and points each name at the unpacked file.
As in the workbench, the export puts WORKSPACE first on ``sys.path``, so the composite is built from the checkout's
package and its SBML is the checkout's file, sent in the archive; the image's own packaged copy of the model files is
checked by ``check_venv.py``.
"""
from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path

from vivarium_workbench.lib.remote_run_compose import export_document, workspace_files

TRIALS = {
    "cosim": ("viva_simulation_core.composites.sepsis_cosim.sepsis_cosim",
              {"severity": 3, "treat": True, "interval_s": 60.0}),
    "biogears": ("viva_biogears.composites.sepsis.biogears_sepsis", {"severity": "severe", "interval": 60.0}),
}


def write_archive(workspace: Path, out: Path, trial: str) -> dict[str, Path]:
    composite_id, params = TRIALS[trial]
    document, files = workspace_files(export_document(workspace, composite_id, params, []), workspace)
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(f"{trial}.pbg", json.dumps(document))
        for name, path in files.items():
            archive.write(path, name)
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path, help="this repository's root (it holds workspace.yaml)")
    parser.add_argument("output", type=Path)
    parser.add_argument("trial", choices=sorted(TRIALS))
    args = parser.parse_args()
    files = write_archive(args.workspace.resolve(), args.output, args.trial)
    print(f"wrote {args.output} ({args.trial}; files: {sorted(files) or 'none'})")


if __name__ == "__main__":
    main()
