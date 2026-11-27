# Lightweight image for the EUMDAC download stage. No Fortran / GDAL — this is
# download + validate + ducat catalog only, so it stays far smaller than the
# ascat-zarr-nrt pipeline image.
#
# ducat is a private package on the geo GitLab PyPI registry (group 117, not
# vendored, not git). A namespace-conflicting package exists on public PyPI, so
# pyproject.toml pins ducat to an `explicit` "tuwgeo" index. That pin is only
# honored by the uv *project* interface (`uv sync`), NOT by `uv pip install`,
# so we install with `uv sync`. Index auth is passed as build args into uv's
# per-index env vars (UV_INDEX_TUWGEO_USERNAME/_PASSWORD) — no BuildKit secrets,
# so this also builds under kaniko on a non-privileged runner. Build args aren't
# persisted in the image config/history, so no token lands in a layer:
#
#   docker build \
#     --build-arg UV_INDEX_TUWGEO_USERNAME=gitlab-ci-token \
#     --build-arg UV_INDEX_TUWGEO_PASSWORD="$TOKEN" -t eumdac-store .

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

# Install eumdac-store + deps into /opt/venv. ducat comes from the private
# "tuwgeo" index; uv reads the creds from these per-index env vars (set only for
# this RUN via build args, not persisted in the image). Project interface so the
# tuwgeo source pin is honored; `uv pip install` would ignore it.
ARG UV_INDEX_TUWGEO_USERNAME=gitlab-ci-token
ARG UV_INDEX_TUWGEO_PASSWORD
# No .git in the build context: CI passes the release version for hatch-vcs
# (unset, a local build reports 0.0.0).
ARG SETUPTOOLS_SCM_PRETEND_VERSION
RUN uv sync --no-dev --no-editable --extra s3

ENV PATH="/opt/venv/bin:$PATH" \
    XDG_CACHE_HOME=/tmp/eumdac-store-cache

# Non-root runtime user. The download dir (or bucket) is supplied at run time
# (see ascat-zarr-nrt docker-compose.yml). The catalog lives in ~/.cache and is
# rebuilt by the first sync of each run. XDG_CACHE_HOME is under /tmp so any
# --user can write it (compose runs as the host UID with HOME=/app).
RUN useradd -m -u 1000 esm
USER esm

# Config/creds come from env / .env / mounted config at run time.
ENTRYPOINT ["eumdac-store"]
CMD ["download", "--days", "1"]
