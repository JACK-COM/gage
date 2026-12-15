#!/usr/bin/env bash
# Release gage:  scripts/release.sh X.Y.Z  (panoply-lib/release.sh owns every step after the controls)
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
# the source against real commits of public repositories, which `make test` is too quick to hold
for control in rst-controls django-controls; do
  "$repo/tests/backtest/$control.sh" || { echo "release stopped: $control failed" >&2; exit 1; }
done
exec "$(dirname "$repo")/panoply-lib/release.sh" gage "$@"
