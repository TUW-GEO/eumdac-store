# syntax=docker/dockerfile:1.6
#
# Lightweight image for the EUMDAC download stage. No Fortran / GDAL — this is
# download + validate + ducat catalog only, so it stays far smaller than the
# ascat-zarr-nrt pipeline image.
#
# ducat is a private package on the geo GitLab PyPI registry (not vendored, not
# git). The build reads the index config + credentials from BuildKit *secrets*
# so no token is ever baked into an image layer:
#
#   ci/add-pypi-indices.sh "$TOKEN"        # writes ~/.config/uv/uv.toml + ~/.netrc
#   DOCKER_BUILDKIT=1 docker build \
#     --secret id=pypi,src=$HOME/.config/uv/uv.toml \
#     --secret id=netrc,src=$HOME/.netrc -t eumdac-store .
#
# --no-sources makes uv ignore the local ../ducat path source (dev-only) so
# ducat resolves from the registry index mounted above.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_SYSTEM_PYTHON=1

RUN pip install --no-cache-dir uv==0.11.6

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

# Install eumdac-store + deps (ducat from the private index via mounted secrets).
RUN --mount=type=secret,id=pypi,target=/root/.config/uv/uv.toml \
    --mount=type=secret,id=netrc,target=/root/.netrc \
    NETRC=/root/.netrc uv pip install --system --no-sources .

# Non-root runtime user. The download dir + catalog are bind-mounted at run
# time (see ascat-zarr-nrt docker-compose.yml) and owned by the host UID.
RUN useradd -m -u 1000 esm
USER esm

# Config/creds come from env / .env / mounted config at run time.
ENTRYPOINT ["eumdac-store"]
CMD ["download", "--days", "1"]
