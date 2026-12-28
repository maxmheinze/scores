#!/usr/bin/env bash
# Run all automated tests: ./test.sh
set -euo pipefail
cd "$(dirname "$0")"
export DJANGO_DEBUG="${DJANGO_DEBUG:-1}"
exec .venv/bin/python -m pytest -q "$@"
