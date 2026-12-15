#!/usr/bin/env bash
# Release gage:  scripts/release.sh X.Y.Z  (panoply-lib/release.sh owns every step after the controls)
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
# panoply-lib checks these too, but only after the controls have spent their minutes
[[ "${1:-}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "usage: $0 X.Y.Z" >&2; exit 2; }
[[ -z "$(git -C "$repo" status --porcelain)" ]] || { echo "$repo has uncommitted changes" >&2; exit 1; }
# the source against real commits of public repositories, which `make test` is too quick to hold
for control in rst-controls django-controls; do
  "$repo/tests/backtest/$control.sh" || { echo "release stopped: $control failed" >&2; exit 1; }
done
exec "$(dirname "$repo")/panoply-lib/release.sh" gage "$@"
