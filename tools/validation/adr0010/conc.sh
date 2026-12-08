#!/usr/bin/env bash
# Two workers posting at once, started together through barrier files.
# Usage: conc.sh <site> <tag> <woA> <qtyA> <woB> <qtyB> <mode> <isolation> [<modeB> <isolationB>]
#   mode: bare | wo_first | plan_first | own_first; isolation: rc | rr
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SITE=$1 TAG=$2 A=$3 QA=$4 B=$5 QB=$6 MODE=$7 ISO=$8 MODEB=${9:-$7} ISOB=${10:-$8}
D=$(mktemp -d)
"$HERE/run.sh" "$SITE" worker "$A" "$QA" "$MODE" "$ISO" "$D/a" "$D/b" "$TAG-A" > "$D/A.out" 2>&1 &
"$HERE/run.sh" "$SITE" worker "$B" "$QB" "$MODEB" "$ISOB" "$D/b" "$D/a" "$TAG-B" > "$D/B.out" 2>&1 &
wait
grep -h '^{' "$D/A.out" "$D/B.out"
rm -rf "$D"
