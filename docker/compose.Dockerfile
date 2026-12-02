# simulation-core's image for compose-api (a prebuilt environment): viva-biogears' compose image (BioGears 8.2.0,
# pybiogears, viva-biogears, compose-api's runner and entrypoint) plus this package and the engines its trial needs,
# answering the job command
#   run /experiment/<doc> -o <out> -n <t>
# Design: docs/design/prebuilt-image.md. Build (from the repo root; linux/amd64 is the cluster's architecture):
#   docker build -f docker/compose.Dockerfile --build-arg SIM_CORE_SHA=<commit> \
#     --build-arg IMAGE_VERSION=sha-<short commit> \
#     --build-arg VIVA_BIOGEARS_SHA=<pyproject's viva_biogears_commit> -t inflect-sim-core-compose .
#
# BASE is pinned by digest. It must be the image built from the viva-biogears commit this repo pins
# (pyproject.toml [tool.simulation-core.biogears].viva_biogears_commit), or BioGears returns silent all-NaN physiology;
# compose-image.yml checks the base's org.opencontainers.image.revision label against that commit before building.
ARG BASE=ghcr.io/vivarium-collective/viva-biogears-compose@sha256:f7049f65149be47422e8dc1a7530f11673da197bf04be984af07412039672cf4

FROM ghcr.io/astral-sh/uv:0.11.26@sha256:3d868e555f8f1dbc324afa005066cd11e1053fc4743b9808ca8025283e65efa5 AS uv

FROM ${BASE}
ARG SIM_CORE_SHA=unknown
ARG IMAGE_VERSION=unknown
ARG VIVA_BIOGEARS_SHA
ARG DEBIAN_FRONTEND=noninteractive
RUN test -n "$VIVA_BIOGEARS_SHA" || { echo "VIVA_BIOGEARS_SHA build arg is required (pyproject's viva_biogears_commit)"; exit 1; }
# One layer, installed in place into the base's /opt/venv, so the base's venv is not shipped a second time and uv
# replaces every base package the lock resolves differently, up or down (with the current base: 24 packages,
# process-bigraph 1.11.1 to the lock's 1.11.2 and viva-superpowers up, 22 others down; the BioGears trial runs on
# the result):
#  - exactly what uv.lock resolves for the extras the image runs (the lock carries [tool.uv] override-dependencies,
#    which pip would ignore), kept at /opt/simulation-core/requirements.txt for compose-image.yml's venv check;
#    pybiogears is not in the lock, so the base's native build stays;
#  - uv and the source are mounted for this step only, with no uv cache and a throwaway /tmp; git and
#    ca-certificates (the lock installs several packages from git) are removed after it (installing them updates
#    the base's libssl3t64 to Ubuntu's current patch);
#  - libroadrunner's wheel links libpython3.12.so.1.0, which the base's python3 does not install. Pinned to the base's
#    python3.12 version (both require libpython3.12-stdlib at one exact version, so unpinned apt would upgrade the
#    base's interpreter); Ubuntu's update pockets keep only the newest version, so once Ubuntu updates python3.12 this
#    step fails until the base is rebuilt. viva-biogears#28 moves it into the base (docs/design/prebuilt-image.md).
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,target=/src,rw \
    --mount=type=tmpfs,target=/tmp \
    export UV_NO_CACHE=1 \
    && apt-get update \
    && py="$(dpkg-query -W -f='${Version}' python3.12)" \
    && { apt-get install -y --no-install-recommends ca-certificates git "libpython3.12t64=$py" \
         || { echo "cannot install libpython3.12t64 $py, the base's python3.12: if Ubuntu no longer has that" \
                   "version, the base image must be rebuilt"; exit 1; }; } \
    && mkdir -p /opt/simulation-core \
    && cd /src \
    && uv export --frozen --no-dev --extra tellurium --extra biogears --no-emit-project \
       -o /opt/simulation-core/requirements.txt \
    && uv pip install --python /opt/venv/bin/python -r /opt/simulation-core/requirements.txt \
    && uv pip install --python /opt/venv/bin/python --no-deps /src \
    && apt-get purge -y --auto-remove git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# The base's labels describe viva-biogears; these describe this image. The base's pybiogears label is inherited, and
# its version label (the Ubuntu release) is replaced by this image's tag (pyproject's version is a fixed 0.0.0).
LABEL org.opencontainers.image.source="https://github.com/INFLECT-Praenora/inflect-sim-core" \
      org.opencontainers.image.revision="${SIM_CORE_SHA}" \
      org.opencontainers.image.version="${IMAGE_VERSION}" \
      io.github.vivarium-collective.viva-biogears="${VIVA_BIOGEARS_SHA}"
