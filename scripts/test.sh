#!/usr/bin/env bash
# Run ReichOS unit/integration tests (no root required).
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/build-system.sh >/dev/null
python3 -m unittest discover -s tests -p 'test_*.py' -v "$@"
