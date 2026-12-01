# Prebuilt compose-api image for simulation-core (design)

Status: **proposal, for review. No image is built by this PR.** The full design (contract, base image, tests,
registration) is in viva-biogears:
[`docs/design/prebuilt-image.md`](https://github.com/vivarium-collective/viva-biogears/blob/main/docs/design/prebuilt-image.md).
That base image is built, released and registered (below). This note covers only this repository's layer.

## Goal

Run a simulation-core composite on compose-api (`compose-api run doc.pbg --simulator <env>`), as the first proof that
the ARPA-H deliverable runs there. BioGears itself now runs on compose-api: its prebuilt environment `viva-biogears`
was added in compose-api 0.7.105 and given a compliance case from cluster runs in 0.7.106, and its version 2 (the
viva-biogears 0.1.1 image) is the default. viva-biogears 0.1.2 is released (1 Dec 2026) and its image is built, but
it is not registered on compose-api yet. A simulation-core composite still cannot run: `viva_simulation_core` is in
no environment, a document cannot mix one entry's classes with another's (0.7.105's note), and this repo's
`Dockerfile`/`Singularity.def` serve the workbench rather than compose-api's runner command line
(`run <doc> -o <dir> -n <t>`). So this repo needs its own image.

## This repo's layer

Image: `ghcr.io/inflect-praenora/inflect-sim-core-compose` (linux/amd64).

```
FROM ghcr.io/vivarium-collective/viva-biogears-compose@sha256:<digest>   # BioGears 8.2.0, pybiogears, viva-biogears, runner
# + inflect-sim-core (viva_simulation_core) and the engines its pinned extras need
```

The base is viva-biogears 0.1.2 (commit `f114631`), digest
`sha256:f7049f65149be47422e8dc1a7530f11673da197bf04be984af07412039672cf4` (tag `sha-f114631`). It is not yet
registered on compose-api, whose `viva-biogears` default is still version 2 (0.1.1, `c1e88cda…`). 0.1.2 changes
only the simulator code and tests (saved states and timed actions compare BioGears' time in steps); its image
build, core pins and pybiogears pin are the same as 0.1.1's.

- **Pin coupling.** `pyproject.toml` pins `viva-biogears` at `8d02019...` in the `biogears` extra, and the README
  warns that a `viva-biogears` that does not match `pybiogears` returns silent all-NaN physiology. So the base image
  digest must be the one built from the viva-biogears commit this repo pins. The base image records its commits as
  labels: `org.opencontainers.image.revision` (viva-biogears) and `io.github.vivarium-collective.pybiogears`
  (pybiogears, the `engine` extra's pin in viva-biogears 0.1.2, `01db2efc`; pybiogears is not in this repo's
  `uv.lock`). This repo now records the pair in `pyproject.toml`'s `[tool.simulation-core.biogears]`
  (`viva_biogears_commit`, which CI holds equal to the `biogears` extra pin, and `pybiogears_commit`; #40). The image
  CI asserts that the base image's revision label equals that `viva_biogears_commit`, and fails otherwise.
  The current pin `8d02019` is 29 commits behind 0.1.2 and matches no published base image, so the layer starts by
  bumping it to `f114631` (a change of its own, with this repo's tests; prepared, not yet opened). That bump is
  more than a rev change: 0.1.2 requires `bigraph-schema>=1.8.3,<1.8.4`, while this repo's `uv.lock` resolves
  1.8.4, so the relock downgrades it.
- **Install** this package into the base image's venv with `uv pip install` at the pinned commit; do not `uv sync`
  the `dev`/`serve` extras. `vivarium-workbench` is a base dependency of this repo, so it is still installed; the
  image must not import `vivarium_workbench`, as in viva-pde-particle's image. The base
  venv holds `process-bigraph==1.11.1` and `bigraph-schema==1.8.3` (viva-biogears' `docker/compose-constraints.txt`,
  the core compose-api's runner was written for), while this repo requires `process-bigraph>=1.11.2`: the install
  would replace the base's core, so the image test must run the runner on the result (open question 5).
- **Entrypoint**: inherited from the base. It `exec`s compose-api's runner (vendored at compose-api 0.7.110) with its
  arguments, and the runner answers `run <doc> -o <dir> -n <t>`. Because the runner is PID 1, a job stopped with
  SIGTERM keeps its rows so far when `COMPOSE_CHECKPOINT_SECONDS` is above 0 (with 0 nothing is kept); this layer
  must not wrap it in another shell. The base sets no `COMPOSE_RUNNER_TYPES`. Set it only if the runner needs this package's type tables, to
  `viva_simulation_core...:<table>` (to be determined by reading `viva_simulation_core/core.py::build_core`).
- **Not in scope for the trial image:** the neural-surrogate (torch) tier and tellurium/copasi extras unless the
  first composite needs them; the trial composite is the BioGears sepsis one (`biogears_sepsis`/the
  `biogears-sbml-sepsis` comparison), which this repo's README says needs the real engine.

## Tests (real engine, no mocks)

`.github/workflows/compose-image.yml` (new; the existing template-generated `build-and-push.yml` stays as is and keeps
building the workbench image):

1. Build the image; run a short real sepsis composite through the entrypoint in docker and check finite, sensible
   vitals in `results_*.pber`.
2. Run the exact compose-api job contract with `apptainer run --compat --bind exp:/experiment`, same assertion, and
   stop a run with SIGTERM to check it keeps its rows (as viva-biogears' `compose-image.yml` does).
3. Pin-coupling check above.
4. Push `:sha-<short>` after 1 to 3 pass on main; print the digest in the job summary.

Proves: the image answers the contract and the real engine runs in a read-only container. Leaves unproven: behaviour
on compose-api's cluster, which only a real submission shows.

## Handoff to compose-api

The digest goes to compose-api's maintainers (compose-api-supervisor), who own the `prebuilt` environment entry, its
compliance case and the release. Nothing in this repo changes compose-api. viva-biogears went that way: environment
and manifest entry in compose-api 0.7.105, compliance case from cluster runs in 0.7.106, then each image registered by
digest as a version (`compose-api environments create`, then `environments default`).

## Relation to praenora-runtime-pyenv

[praenora-runtime-pyenv](https://github.com/INFLECT-Praenora/praenora-runtime-pyenv) does not use this image, and
this image does not use it. They are two independent ways to ship this repository:

- pyenv takes this repo as a git submodule (`external/inflect-sim-core`, pinned at `9a10a27`, 9 commits behind
  `main`) and builds, with CMake, a relocatable CPython 3.12 bundle (a directory or archive, not a container) for
  the Praenora runtime. It published v0.1.0 (Linux x86-64, macOS arm64 and Windows x86-64 bundles) on
  2026-11-25; its README says the Praenora runtime does not consume the bundles yet.
- This image layers this repo on viva-biogears' compose-api base image, for compose-api's runner.

What they share is the BioGears pin coupling: viva-biogears and pybiogears must match, or the engine returns NaN
(pyenv's [`docs/upstreams.md`](https://github.com/INFLECT-Praenora/praenora-runtime-pyenv/blob/main/docs/upstreams.md#biogears)
says the same). pyenv has no viva-biogears pin of its own: its `uv.lock` takes viva-biogears from this repo's
`biogears` extra (today `8d02019`, 0.1.0), and it builds pybiogears from its own submodule at `01db2ef`, the commit
viva-biogears 0.1.2 (`f114631`), like 0.1.1, pins in its `engine` extra. So the bump this layer starts with (`8d02019`
to `f114631`) also moves pyenv's viva-biogears and keeps its pair matched, as long as this repo pins plain
`viva-biogears` (not `viva-biogears[engine]`, which would add a second pybiogears source). When pyenv moves its
submodule to a commit that includes the bump, its build stops (first `uv lock --check` at configuration, then the
bundle step's `PRAENORA_PYENV_EXPECTED_VERSIONS`, which lists `viva-biogears=0.1.0`, in
[`cmake/PraenoraPyenvVersions.cmake`](https://github.com/INFLECT-Praenora/praenora-runtime-pyenv/blob/main/cmake/PraenoraPyenvVersions.cmake))
until its maintainers re-lock and record 0.1.2, as those checks are meant to.

Whether this image should instead be built from the pyenv bundle is not decided here.

## Open questions

1. Which composite is the trial: the BioGears sepsis one, or a smaller one (a fast first proof before any 48 h run)?
2. Does `build_core()` register everything the trial document needs, or does the runner need
   `COMPOSE_RUNNER_TYPES`? (Answered by the contract test.)
3. Ghcr push rights for this repo's Actions under `inflect-praenora` (package Actions access).
4. The existing `build-and-push.yml` is generated from viva-template and must not be edited by hand; the new
   workflow carries no template stamp, as viva-pde-particle's does.
5. Does the runner work on the `process-bigraph` this repo requires (>= 1.11.2) after it replaces the base's 1.11.1,
   and on the `bigraph-schema` the image ends up with (base 1.8.3; viva-biogears 0.1.2 caps it below 1.8.4), or
   must this repo accept the base's versions in the image? (Answered by the contract test.) Partial evidence:
   praenora-runtime-pyenv's v0.1.0 bundles hold `process-bigraph` 1.11.2 with `bigraph-schema` 1.8.3 (with
   simulation-core `9a10a27` and viva-biogears 0.1.0), and its release build passed its checks, including a
   simulation with each default engine, on Linux x86-64 and macOS arm64; that does not exercise compose-api's
   runner.
