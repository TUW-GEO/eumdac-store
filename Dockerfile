# syntax=docker/dockerfile:1.6
#
# Lightweight image for the EUMDAC download stage. No Fortran / GDAL — this is
# download + validate + ducat catalog only, so it stays far smaller than the
# ascat-zarr-nrt pipeline image.
#
# ducat is a private package on the geo GitLab PyPI registry (group 117, not
# vendored, not git). A namespace-conflicting package exists on public PyPI, so
# pyproject.toml pins ducat to an `explicit` "tuwgeo" index. That pin is only
# honored by the uv *project* interface (`uv sync`), NOT by `uv pip install`,
# so we install with `uv sync`. Auth (the index basic-auth creds in ~/.netrc)
# is passed as a BuildKit *secret* so no token is ever baked into a layer:
#
#   ci/add-pypi-indices.sh "$TOKEN"        # writes ~/.netrc
#   DOCKER_BUILDKIT=1 docker build \
#     --secret id=netrc,src=$HOME/.netrc -t eumdac-store .

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1

RUN pip install --no-cache-dir uv==0.11.6

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

# Install eumdac-store + deps into /opt/venv (ducat from the private index,
# authenticated via the mounted ~/.netrc secret). Project interface so the
# tuwgeo source pin is honored; `uv pip install` would ignore it.
RUN --mount=type=secret,id=netrc,target=/root/.netrc \
    NETRC=/root/.netrc uv sync --no-dev --no-editable

ENV PATH="/opt/venv/bin:$PATH"

# Non-root runtime user. The download dir + catalog are bind-mounted at run
# time (see ascat-zarr-nrt docker-compose.yml) and owned by the host UID.
RUN useradd -m -u 1000 esm
USER esm

# Config/creds come from env / .env / mounted config at run time.
ENTRYPOINT ["eumdac-store"]
CMD ["download", "--days", "1"]
