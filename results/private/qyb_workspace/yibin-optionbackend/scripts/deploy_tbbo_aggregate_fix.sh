#!/usr/bin/env bash
# Overwrite tbbo_aggregate.py with fixed version (fixes KeyError: ts_minute).
set -euo pipefail
PROJ="${PROJ:-$(cd "$(dirname "$0")/.." && pwd)}"
TARGET="$PROJ/OptionBackend/layer1/data_cleaning/tbbo_aggregate.py"
BRANCH="${TBBO_FIX_BRANCH:-cursor/pipeline-runthrough-3bd0}"
RAW_URL="https://raw.githubusercontent.com/qinyi-bin/quant-coding/${BRANCH}/yibin-optionbackend/OptionBackend/layer1/data_cleaning/tbbo_aggregate.py"

echo "Target: $TARGET"
if curl -fsSL "$RAW_URL" -o "${TARGET}.new"; then
  mv "${TARGET}.new" "$TARGET"
  echo "Downloaded fixed file from GitHub."
else
  echo "curl failed (private repo or no network). Options:"
  echo "  1) Windows scp one file (see docs/RUNBOOK_REMOTE.md)"
  echo "  2) python3 scripts/patch_tbbo_aggregate.py  (legacy patch only)"
  exit 1
fi

if grep -q "df.assign(side=df" "$TARGET"; then
  echo "ERROR: file still contains old bug"
  exit 1
fi
if ! grep -q "_side_aggressor_counts" "$TARGET"; then
  echo "ERROR: fixed markers missing"
  exit 1
fi
echo "OK: tbbo_aggregate.py is fixed."
sed -n '125,135p' "$TARGET"
