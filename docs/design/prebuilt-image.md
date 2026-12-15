# Prebuilt compose-api image for simulation-core (design)

Status: **implemented; CI passes on #51.** `docker/compose.Dockerfile` and `.github/workflows/compose-image.yml`
implement this layer, and a local linux/amd64 build passes its checks in docker (the decisions it settles are marked
below). The full design (contract, base image, tests,
registration) is in viva-biogears:
[`docs/design/prebuilt-image.md`](https://github.com/vivarium-collective/viva-biogears/blob/main/docs/design/prebuilt-image.md).
That base image is built and released; the 0.1.3 build this layer uses is not registered on compose-api (below).
This note covers only this repository's layer.

## Goal

Run a simulation-core composite on compose-api (`compose-api run doc.pbg --simulator <env>`), as the first proof that
the ARPA-H deliverable runs there. BioGears itself now runs on compose-api: its prebuilt environment `viva-biogears`
was added in compose-api 0.7.105 and given a compliance case from cluster runs in 0.7.106, and its version 2 (the
viva-biogears 0.1.1 image) is the default. viva-biogears 0.1.2 (1 Dec 2026) and 0.1.3 (2 Dec) are released and
their images built; neither is registered on compose-api. A simulation-core composite still cannot run:
`viva_simulation_core` is in no environment, a document cannot mix one entry's classes with another's (0.7.105's
note), and this repo's `Dockerfile`/`Singularity.def` serve the workbench rather than compose-api's runner command
line (`run <doc> -o <dir> -n <t>`). So this repo needs its own image.

## This repo's layer

Image: `ghcr.io/inflect-praenora/inflect-sim-core-compose` (linux/amd64).

```
FROM ghcr.io/vivarium-collective/viva-biogears-compose@sha256:<digest>   # BioGears 8.2.0, pybiogears, viva-biogears, runner
# + inflect-sim-core (viva_simulation_core) and the engines its pinned extras need
```

The base is viva-biogears 0.1.3 (commit `62fc86f`), digest
`sha256:f74935954a68aa9e882fd5e3f97296a7b90c53d7a786b10db58abe09e926e713` (tag `sha-62fc86f`). It is not registered on
compose-api, whose `viva-biogears` default is still version 2 (0.1.1, digest `c1e88cda…`), and this layer does not need
it to be. 0.1.2 changed only the simulator code and tests (saved states and timed actions compare BioGears' time in
steps); 0.1.3 changes only the image and docs (two docstring lines in code): the image now installs python3's shared
library with python3 (#28 there, for this layer). Core pins and the pybiogears pin are the same as 0.1.1's.

- **Pin coupling.** `pyproject.toml` pins `viva-biogears` in the `biogears` extra (`62fc86f`, 0.1.3), and the README
  warns that a `viva-biogears` that does not match `pybiogears` returns silent all-NaN physiology. So the base image
  digest must be the one built from the viva-biogears commit this repo pins. The base image records its commits as
  labels: `org.opencontainers.image.revision` (viva-biogears) and `io.github.vivarium-collective.pybiogears`
  (pybiogears, the `engine` extra's pin in viva-biogears 0.1.2 and 0.1.3, `01db2efc`; pybiogears is not in this repo's
  `uv.lock`). This repo now records the pair in `pyproject.toml`'s `[tool.simulation-core.biogears]`
  (`viva_biogears_commit`, which CI holds equal to the `biogears` extra pin, and `pybiogears_commit`; #40). The image
  CI asserts that the base image's revision label equals that `viva_biogears_commit`, and fails otherwise.
  The pin was `8d02019`, which matched no published base image; #43 moved it to `f114631` (0.1.2), relocking
  `bigraph-schema` from 1.8.4 to 1.8.3 (0.1.2 requires `<1.8.4`), and #51 moved it to `62fc86f` (0.1.3; the lock
  changes only viva-biogears). The workflow also checks the base's pybiogears label against `pybiogears_commit`.
- **Install** exactly what `uv.lock` resolves for the `tellurium` and `biogears` extras (`uv export --frozen`, then
  `uv pip install`, then this package `--no-deps`): the lock carries `[tool.uv] override-dependencies`, which pip
  would ignore. One layer installs into the base's `/opt/venv` in place, so the base's venv is not shipped twice and
  uv replaces every base package the lock resolves differently, up or down: with the current base, 24 packages, of
  which process-bigraph (1.11.1 to 1.11.2) and viva-superpowers go up and 22 go down (for example certifi, pandas,
  pydantic, viva-emitters), so viva-biogears runs on the lock's versions rather than those its image was tested with
  (the BioGears trial checks it). uv and the source are mounted for that step only; the base has no git, so
  the step installs git and ca-certificates and removes them afterwards (installing them updates the base's
  `libssl3t64` to its current Ubuntu patch). The export stays in the image at `/opt/simulation-core/requirements.txt`
  for the venv check. pybiogears is not in the lock, so the base's native build is kept. libroadrunner's wheel needs
  `libpython3.12.so.1.0`, which the base installs with its python3 since 0.1.3 (open question 6). The
  layer adds 0.85 GB to the base's 1.38 GB (uncompressed layer sizes, `docker history`).
- **vivarium-workbench** is a base dependency of this repo, so it is in the image, and the runner's `allocate_core()`
  imports it while discovering installed packages. It stays (Alex, 2 Dec 2026): it is a declared dependency, nothing
  in the image breaks, and the trial documents are made with its own compose-api export
  (`vivarium_workbench.lib.remote_run_compose`), the path a workbench submission takes. viva-biogears' image, which
  has no such dependency, checks that the workbench is absent; this one does not.
- **Entrypoint**: inherited from the base. It `exec`s compose-api's runner (vendored at compose-api 0.7.110) with its
  arguments, and the runner answers `run <doc> -o <dir> -n <t>`. Because the runner is PID 1, a job stopped with
  SIGTERM keeps its rows so far when `COMPOSE_CHECKPOINT_SECONDS` is above 0 (with 0 nothing is kept); this layer
  must not wrap it in another shell. The base sets no `COMPOSE_RUNNER_TYPES`, and this layer needs none: the
  runner's plain `allocate_core()` resolves this package's classes from the installed package (open question 2).
- **Trial documents** (Alex, 2 Dec 2026; open question 1): no composite of this package runs BioGears itself
  (`sepsis_sbml`, `sepsis_cosim` and `sepsis_hybrid` run on Tellurium; `sepsis_engine` only wraps viva-biogears'
  `biogears_sepsis`), so a BioGears-only trial would contain no class of this package. The trials are `sepsis_cosim`
  (the Tellurium sepsis physiology in closed loop with this package's `AntibioticControllerProcess`, so the image has
  the `tellurium` extra) and a short `biogears_sepsis` run, which checks the base still works on this image's
  process-bigraph. Each is an `.omex` made by the workbench's export: the document plus the SBML model it names, under
  its bare name, which the runner points at the unpacked file. The neural-surrogate (torch) tier and copasi are not in
  the image.

## Tests (real engine, no mocks)

`.github/workflows/compose-image.yml` (new; the existing template-generated `build-and-push.yml` stays as is and keeps
building the workbench image):

1. Pin coupling: the base's revision and pybiogears labels equal `[tool.simulation-core.biogears]`.
2. Build the image; `docker/check_venv.py` checks, inside it, that every package the lock resolves for the image is
   installed at its locked version (git packages at their locked commit), each only once, and that this package is a
   regular install whose sepsis model files (#50) are in site-packages; then `pip check`. `pip check` ignores
   `[tool.uv] override-dependencies`, so it reports the one conflict the override deliberately creates — `bigraph-schema`
   forced to 1.9.x past viva-biogears' `<1.8.4` cap (below); `check_venv.unexpected_pip_conflicts` tolerates exactly
   that (`OVERRIDDEN_DEPENDENCIES`, kept in step with the override block) and still fails on any other conflict.
3. As a non-root user in docker, make both trial archives (`docker/make_document.py`) and run them through the
   entrypoint; `docker/check_results.py` checks the physiology: the run advanced, values are finite, MAP is a living
   pressure, in `sepsis_cosim` the controller acted, and a full run reached the requested end time. The documents
   are built, as in the workbench, from the checkout's package, so the checkout's SBML travels in the archive.
4. The exact compose-api job contract with `apptainer run --compat --workdir --bind exp:/experiment`, same checks, and
   a BioGears run stopped with SIGTERM keeps its rows (as viva-biogears' `compose-image.yml` does).
5. On main, push `:sha-<short>` and `:latest` after 1 to 4 pass; print the digest in the job summary.

Proves: the image answers the contract, as a non-root user in docker and under apptainer `--compat` (a read-only
image with a writable tmpfs), and the real engines run in it. Leaves unproven: behaviour
on compose-api's cluster, which only a real submission shows.

## Handoff to compose-api

The digest goes to compose-api's maintainers (compose-api-supervisor), who own the `prebuilt` environment entry, its
compliance case and the release. Nothing in this repo changes compose-api. viva-biogears went that way: environment
and manifest entry in compose-api 0.7.105, compliance case from cluster runs in 0.7.106, then each image registered by
digest as a version (`compose-api environments create`, then `environments default`).

## Relation to praenora-runtime-pyenv

[praenora-runtime-pyenv](https://github.com/INFLECT-Praenora/praenora-runtime-pyenv) does not use this image, and
this image does not use it. They are two independent ways to ship this repository:

- pyenv takes this repo as a git submodule (`external/inflect-sim-core`, pinned at `9a10a27`, from before #43) and
  builds, with CMake, a relocatable CPython 3.12 bundle (a directory or archive, not a container) for the Praenora
  runtime. It published v0.1.0 (Linux x86-64, macOS arm64 and Windows x86-64 bundles) on 2026-11-25; its README says
  the Praenora runtime does not consume the bundles yet.
- This image layers this repo on viva-biogears' compose-api base image, for compose-api's runner.

What they share is the BioGears pin coupling: viva-biogears and pybiogears must match, or the engine returns NaN
(pyenv's [`docs/upstreams.md`](https://github.com/INFLECT-Praenora/praenora-runtime-pyenv/blob/main/docs/upstreams.md#biogears)
says the same). pyenv has no viva-biogears pin of its own: its `uv.lock` takes viva-biogears from this repo's
`biogears` extra (`8d02019`, 0.1.0, at its submodule commit; `f114631`, 0.1.2, on `main` since #43; `62fc86f`, 0.1.3,
from #51), and it builds pybiogears from its own submodule at `01db2ef`, the commit viva-biogears 0.1.1 to 0.1.3 pin
in their `engine` extra.
So #43's bump (`8d02019` to `f114631`) also moves pyenv's viva-biogears when it takes it, and keeps its pair
matched, as long as this repo pins plain `viva-biogears` (not `viva-biogears[engine]`, which would add a second
pybiogears source). When pyenv moves its
submodule to a commit that includes #43, its build stops (first `uv lock --check` at configuration, then the
bundle step's `PRAENORA_PYENV_EXPECTED_VERSIONS`, which lists `viva-biogears=0.1.0`, in
[`cmake/PraenoraPyenvVersions.cmake`](https://github.com/INFLECT-Praenora/praenora-runtime-pyenv/blob/main/cmake/PraenoraPyenvVersions.cmake))
until its maintainers re-lock and record the new version, as those checks are meant to.

Whether this image should instead be built from the pyenv bundle is not decided here.

## Open questions

1. Which composite is the trial? **Answered:** `sepsis_cosim` plus a short `biogears_sepsis` run (above).
2. Does the runner need `COMPOSE_RUNNER_TYPES` to find this package's classes? **No.** Both trial documents name
   their classes `local:<module>.<Class>`, and the runner's plain `allocate_core()` resolves them from the installed
   package (local linux/amd64 build, docker, non-root; the workflow repeats it in docker and apptainer on each build).
3. Ghcr push rights for this repo's Actions under `inflect-praenora` (package Actions access), not yet shown: the
   org has no container package and `build-and-push.yml` has never pushed. The first push creates the package
   private, and compose-api's cluster must be able to pull it, so on that push the package needs public visibility
   (or a pull credential on the cluster).
4. The existing `build-and-push.yml` is generated from viva-template and must not be edited by hand. **Settled:** the
   new workflow is separate and carries no template stamp, as viva-pde-particle's does.
5. Does the runner work on the `process-bigraph` this repo requires (>= 1.11.2) after it replaces the base's 1.11.1,
   and on the `bigraph-schema` the lock resolves (viva-biogears 0.1.2 and later cap it below 1.8.4)? **Yes.** Earlier,
   both trials ran on process-bigraph 1.11.2 and bigraph-schema 1.8.3 (local linux/amd64 build, docker). The lock now
   forces `bigraph-schema` to 1.9.1 — the current workbench (a base dependency) requires `>=1.9.1`, so
   `[tool.uv] override-dependencies` lifts it past viva-biogears' `<1.8.4` cap rather than re-pinning biogears (which
   would disturb the native pybiogears pairing). The engine is verified on the forced version by the trials themselves:
   the compose-image workflow checks the venv against the lock (tolerating that one metadata conflict, open question
   above) and repeats both trials in docker and apptainer on each build. Earlier, partial evidence:
   praenora-runtime-pyenv's v0.1.0 bundles hold the same pair, and its release build ran a simulation with each
   default engine, without compose-api's runner.
6. `libpython3.12t64` belongs in viva-biogears' base image, installed with its `python3`; this layer then needs no
   apt version pin, does not break when Ubuntu updates python3.12, and does not change the base's interpreter.
   **Done:** [viva-biogears#28](https://github.com/vivarium-collective/viva-biogears/pull/28), released as 0.1.3; this
   layer is built on 0.1.3's image and no longer installs the library itself.
