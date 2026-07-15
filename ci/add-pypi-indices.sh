#!/bin/bash
# Configure uv to resolve private packages (ducat) from a GitLab group PyPI
# index. Adapted from TUW-GEO/cookiecutter-tuw-package's add-pypi-indices.sh.
#
# Writes ~/.config/uv/uv.toml (extra index) and ~/.netrc (basic-auth creds) so
# a plain `uv sync` / `uv pip install` finds `ducat` by name from the registry.
#
# Usage: ci/add-pypi-indices.sh <token>
#   <token>            auth token (e.g. $CI_JOB_TOKEN, or a group access token
#                      with read_package_registry scope)
# Env:
#   PYPI_HOST          GitLab host (default: git.geo.tuwien.ac.at)
#   PYPI_GROUP_ID      numeric id (or URL-encoded path) of the group whose
#                      package registry hosts ducat  (REQUIRED)
set -euo pipefail

TOKEN="${1:?usage: add-pypi-indices.sh <token>}"
PYPI_HOST="${PYPI_HOST:-git.geo.tuwien.ac.at}"
: "${PYPI_GROUP_ID:?set PYPI_GROUP_ID to the GitLab group id hosting the ducat package registry}"

INDEX_URL="https://gitlab-ci-token:${TOKEN}@${PYPI_HOST}/api/v4/groups/${PYPI_GROUP_ID}/-/packages/pypi/simple/"

if [ -f ~/.config/uv/uv.toml ]; then
	echo "uv.toml already exists — add the index manually if needed."
else
	echo "creating ~/.config/uv/uv.toml ..."
	mkdir -p ~/.config/uv
	cat <<- EOF > ~/.config/uv/uv.toml
	[[index]]
	url = "${INDEX_URL}"
	EOF
fi

if [ -f ~/.netrc ]; then
	echo ".netrc already exists — add login credentials manually if needed."
else
	echo "creating ~/.netrc ..."
	cat <<- EOF > ~/.netrc
	machine ${PYPI_HOST} login gitlab-ci-token password ${TOKEN}
	EOF
	chmod 600 ~/.netrc
fi
