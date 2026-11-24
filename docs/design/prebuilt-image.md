# Prebuilt compose-api image for simulation-core (design)

Status: **proposal, for review. No image is built by this PR.** The full design (contract, base image, tests,
registration) is in viva-biogears: `docs/design/prebuilt-image.md` (vivarium-collective/viva-biogears, PR #15). This
note covers only this repository's layer.

## Goal

Run a simulation-core composite on compose-api (`compose-api run doc.pbg --simulator <env>`), as the first proof that
the ARPA-H deliverable runs there. compose-api cannot run it today: nothing from this repo is registered, its composed
environments cannot build BioGears, and this repo's `Dockerfile`/`Singularity.def` serve the workbench rather than
compose-api's runner command line (`run <doc> -o <dir> -n <t>`).

## This repo's layer

Image: `ghcr.io/inflect-praenora/inflect-sim-core-compose` (linux/amd64).

```
FROM ghcr.io/vivarium-collective/viva-biogears-compose@sha256:<digest>   # BioGears 8.2.0, pybiogears, viva-biogears, runner
# + inflect-sim-core (viva_simulation_core) and the engines its pinned extras need
```

- **Pin coupling.** `pyproject.toml` pins `viva-biogears` at `8d02019...` in the `biogears` extra, and the README
  warns that a `viva-biogears` that does not match `pybiogears` returns silent all-NaN physiology. So the base image
  digest must be the one built from the viva-biogears and pybiogears commits this repo pins. CI asserts that the
  base image's recorded `VIVA_BIOGEARS_SHA`/`PYBIOGEARS_SHA` labels equal the pins resolved from `uv.lock`, and
  fails otherwise.
- **Install** this package into the base image's venv with `uv pip install` at the pinned commit; do not `uv sync`
  the workbench extras (the image should not import `vivarium_workbench`, as in viva-pde-particle's image).
- **Entrypoint**: inherited from the base (`run <doc> -o <dir> -n <t>`). Nothing to add unless the generic runner
  needs this package's type tables, in which case set `COMPOSE_RUNNER_TYPES` to `viva_simulation_core...:<table>`
  (to be determined by reading `viva_simulation_core/core.py::build_core`).
- **Not in scope for the trial image:** the neural-surrogate (torch) tier and tellurium/copasi extras unless the
  first composite needs them; the trial composite is the BioGears sepsis one (`biogears_sepsis`/the
  `biogears-sbml-sepsis` comparison), which this repo's README says needs the real engine.

## Tests (real engine, no mocks)

`.github/workflows/compose-image.yml` (new; the existing template-generated `build-and-push.yml` stays as is and keeps
building the workbench image):

1. Build the image; run a short real sepsis composite through the entrypoint in docker and check finite, sensible
   vitals in `results_*.pber`.
2. Run the exact compose-api job contract with `apptainer run --compat --bind exp:/experiment`, same assertion.
3. Pin-coupling check above.
4. Push `:sha-<short>` after 1 to 3 pass on main; print the digest in the job summary.

Proves: the image answers the contract and the real engine runs in a read-only container. Leaves unproven: behaviour
on compose-api's cluster, which only a real submission shows.

## Handoff to compose-api

The digest goes to compose-api's maintainers (compose-api-supervisor), who own the `prebuilt` environment entry, its
compliance case and the release. Nothing in this repo changes compose-api.

## Open questions

1. Which composite is the trial: the BioGears sepsis one, or a smaller one (a fast first proof before any 48 h run)?
2. Does `build_core()` register everything the trial document needs, or does the runner need
   `COMPOSE_RUNNER_TYPES`? (Answered by the contract test.)
3. Ghcr push rights for this repo's Actions under `inflect-praenora` (package Actions access).
4. The existing `build-and-push.yml` is generated from viva-template and must not be edited by hand; the new
   workflow carries no template stamp, as viva-pde-particle's does.
