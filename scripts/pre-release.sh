#!/usr/bin/env bash
# Gage's slow release gates, run by panoply-lib/release.sh on the tree it is about to stamp: the
# source against real commits of public repositories, which `make test` is too quick to hold.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
# a removal cache named in the caller's shell could answer for another build
unset GAGE_CACHE GAGE_CHECK_READ_ALL
for control in rst-controls django-controls; do
  "$repo/tests/backtest/$control.sh" || { echo "$control failed" >&2; exit 1; }
done
