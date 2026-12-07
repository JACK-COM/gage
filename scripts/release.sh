#!/usr/bin/env bash
# Release gage:  scripts/release.sh X.Y.Z  (panoply-lib/release.sh owns every step)
exec "$(cd "$(dirname "$0")/../.." && pwd)/panoply-lib/release.sh" gage "$@"
