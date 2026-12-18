#!/usr/bin/env bash
# Run all automated tests: ./test.sh
set -euo pipefail
cd "$(dirname "$0")"
exec .venv/bin/python -m pytest -q "$@"
