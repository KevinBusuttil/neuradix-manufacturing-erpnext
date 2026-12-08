#!/usr/bin/env bash
# Run one probe command on a disposable site. Run as the bench user. The probe refuses a site
# whose configuration does not set adr0010_probe_disposable.
# Usage: BENCH=/path/to/bench run.sh <site> <command> [args...]
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
cd "${BENCH:?set BENCH to the bench directory}/sites"
exec ../env/bin/python "$HERE/probe.py" "$@"
