#!/bin/bash
# Supply basic-auth credentials for the private GitLab PyPI registry that hosts
# ducat. The index URL itself is declared in pyproject.toml ([[tool.uv.index]]
# name = "tuwgeo"); this script only writes ~/.netrc so uv can authenticate to
# that index host. Adapted from TUW-GEO/cookiecutter-tuw-package.
#
# Usage: ci/add-pypi-indices.sh <token>
#   <token>       auth token (e.g. $CI_JOB_TOKEN, or a group access token with
#                 read_package_registry scope)
# Env:
#   PYPI_HOST     GitLab host (default: git.geo.tuwien.ac.at)
set -euo pipefail

TOKEN="${1:?usage: add-pypi-indices.sh <token>}"
PYPI_HOST="${PYPI_HOST:-git.geo.tuwien.ac.at}"

if [ -f ~/.netrc ] && grep -q "machine ${PYPI_HOST}" ~/.netrc; then
	echo "~/.netrc already has an entry for ${PYPI_HOST} — leaving it."
else
	echo "adding ${PYPI_HOST} to ~/.netrc ..."
	cat <<- EOF >> ~/.netrc
	machine ${PYPI_HOST} login gitlab-ci-token password ${TOKEN}
	EOF
	chmod 600 ~/.netrc
fi
