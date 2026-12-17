"""Rebuild one problem folder of the EnsGen placeholder from EnsGen's own exports.

Placeholder only: delete this folder once EnsGen's propose module emits pmp.candidate-set.

1. Build EnsGen's experiment tool (EnsGen repo, branch m6):
       cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build --target evolve_trial
2. Run it with --export, keeping its log (one or more batches, each with its own seed):
       build/bin/evolve_trial tests/data r3_two_compartments.ant 6 --seed 5000 --export r3_c > r3_c.log
3. Package the exports (needs the `antimony` and `libroadrunner` packages):
       python regenerate.py OUT_DIR r3 ENSGEN/tests/data/models/r3_two_compartments.ant r3_c.log:r3_c ...

To only redo the inlining of an existing folder (members/*.ant into candidates.json):
       python regenerate.py --inline OUT_DIR/r3

For each problem this writes OUT_DIR/<problem>/:
  members/<id>.ant     every exported winner, with each observed species' initial value set to
                       the data's first point (EnsGen fits with those values, but its export, as of
                       the m6 commit of 2026-12-10, writes a placeholder instead); a readable copy,
                       not read at run time
  candidates.json      shaped like pmp.candidate-set@0.1.0; each model travels inline: model.href is
                       a base64 data: URI of the member's text and model.sha256 that text's digest,
                       so the file is self-contained (the module reads no files)
  observations.json    shaped like pmp.observation-batch@0.1.0: noise-free data of the true
                       model at t = 0..20; variable_id is the model's species id
  truth.ant            the true model
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sys

import antimony
import roadrunner

# "species <id> in <compartment> = <value>  // @species <entity> <observed|hidden> ..."
SPECIES = re.compile(r"^(\s*species (\w+) in \w+ = )([^\s/]+)(\s*// @species (\w+) (observed|hidden).*)$",
                     re.M)
# One line of evolve_trial's log per converged run.
RUN = re.compile(r"run\s+(\d+): converged F=([\d.e+-]+)\s+generations=(\d+).*?reactions=(\d+)")


DATA_URI = "data:text/plain;charset=utf-8;base64,"
NOTE = ("placeholder for EnsGen's propose output; each model travels inline (model.href is a data: "
        "URI); members/<id>.ant are readable copies")


def inline(root):
    """Rewrite root/candidates.json so that each member's model travels inline: model.href becomes a
    base64 data: URI of members/<id>.ant (checked against model.sha256 first)."""
    path = os.path.join(root, "candidates.json")
    with open(path) as f:
        data = json.load(f)
    for c in data["candidates"]:
        with open(os.path.join(root, "members", c["id"] + ".ant"), "rb") as f:
            text = f.read()
        if hashlib.sha256(text).hexdigest() != c["model"]["sha256"]:
            raise RuntimeError("%s: members/%s.ant does not match its sha256" % (path, c["id"]))
        c["model"]["href"] = DATA_URI + base64.b64encode(text).decode()
    data["x-note"] = NOTE
    with open(path, "w") as f:
        json.dump(data, f, indent=1)
        f.write("\n")
    print("%s: %d members inline" % (path, len(data["candidates"])))


def sbml_of(text):
    antimony.clearPreviousLoads()
    if antimony.loadAntimonyString(text) < 0:
        raise RuntimeError(antimony.getLastError())
    return antimony.getSBMLString(antimony.getMainModuleName())


def main(out, problem, true_path, batches):
    root = os.path.join(out, problem)
    os.makedirs(os.path.join(root, "members"), exist_ok=True)
    truth = open(true_path).read()
    shutil.copy(true_path, os.path.join(root, "truth.ant"))

    observed = [m.group(2) for m in SPECIES.finditer(truth) if m.group(6) == "observed"]
    rr = roadrunner.RoadRunner(sbml_of(truth))
    rr.timeCourseSelections = ["time"] + ["[%s]" % s for s in observed]
    data = rr.simulate(0, 20, 21)
    first = {s: float(data[0, 1 + i]) for i, s in enumerate(observed)}
    rows = [{"series_id": problem, "variable_id": s, "time": float(r[0]), "value": float(r[1 + i])}
            for r in data for i, s in enumerate(observed)]
    with open(os.path.join(root, "observations.json"), "w") as f:
        json.dump({"window": {"start": 0.0, "end": 20.0}, "time_unit": "min",
                   "x-note": "placeholder: noise-free data simulated from truth.ant",
                   "observations": rows}, f, indent=1)

    candidates = []
    for log, directory in batches:
        runs = {int(m.group(1)): m for m in RUN.finditer(open(log).read())}
        batch = os.path.basename(os.path.normpath(directory))
        for name in sorted(os.listdir(directory)):
            run = int(re.search(r"(\d+)", name).group(1))
            text = SPECIES.sub(lambda m: m.group(1) + (repr(first[m.group(2)]) if m.group(2) in first
                                                      else m.group(3)) + m.group(4),
                               open(os.path.join(directory, name)).read())
            cid = "%s-%s-%02d" % (problem, batch, run)
            path = os.path.join(root, "members", cid + ".ant")
            with open(path, "w") as f:
                f.write(text)
            m = runs.get(run)
            candidates.append({
                "id": cid,
                "model": {"href": os.path.relpath(path, root),
                          "sha256": hashlib.sha256(text.encode()).hexdigest()},
                "parameters": {},
                "status": "converged",
                "origin": "ensgen-evolve_trial",
                "x-problem": problem, "x-batch": batch, "x-run": run,
                "x-fitness": float(m.group(2)) if m else None,
                "x-generations": int(m.group(3)) if m else None,
                "x-reactions": int(m.group(4)) if m else None,
                "x-hidden-species": sum(1 for s in SPECIES.finditer(text) if s.group(6) == "hidden"),
            })
    with open(os.path.join(root, "candidates.json"), "w") as f:
        json.dump({"x-note": NOTE, "x-observed": observed, "candidates": candidates}, f, indent=1)
    print("%s: %d members, observed %s" % (problem, len(candidates), observed))
    inline(root)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--inline":
        inline(sys.argv[2])
        sys.exit()
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2], sys.argv[3], [a.split(":", 1) for a in sys.argv[4:]])
