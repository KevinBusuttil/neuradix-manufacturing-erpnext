#!/usr/bin/env bash
# Fresh Production Plan and orders, then one concurrent scenario and the resulting quantities.
# Usage: scen.sh <site> <tag> <same_row|diff_rows|same_order> <mode> <iso> [qtyA qtyB [modeB isoB]]
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SITE=$1 TAG=$2 PAIR=$3 MODE=$4 ISO=$5 QA=${6:-1} QB=${7:-1} MODEB=${8:-$4} ISOB=${9:-$5}
N=$("$HERE/run.sh" "$SITE" conc-setup 2>/dev/null | grep '^{')
get() { python3 -c "import json,sys; print(json.loads(sys.argv[1])['conc_setup'][sys.argv[2]])" "$N" "$1"; }
case $PAIR in
  same_row) A=$(get same_a); B=$(get same_b);;
  diff_rows) A=$(get same_a); B=$(get diff_c);;
  same_order) A=$(get solo_1); B=$A;;
  *) echo "unknown pair $PAIR" >&2; exit 2;;
esac
"$HERE/conc.sh" "$SITE" "$TAG" "$A" "$QA" "$B" "$QB" "$MODE" "$ISO" "$MODEB" "$ISOB"
NAMES=$(python3 -c "import json,sys; print(json.dumps(json.loads(sys.argv[1])['conc_setup']))" "$N")
"$HERE/run.sh" "$SITE" state "$NAMES" 2>/dev/null | grep '^{' | sed "s/^{/{\"tag\": \"$TAG\", /"
