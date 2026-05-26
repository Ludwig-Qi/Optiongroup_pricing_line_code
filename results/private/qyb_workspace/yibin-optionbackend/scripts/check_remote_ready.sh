#!/usr/bin/env bash
# Pre-flight checks before Stage 2/3 on team server.
set -euo pipefail

PROJ="${PROJ:-$(cd "$(dirname "$0")/.." && pwd)}"
cd "$PROJ"

echo "=== yibin-optionbackend remote ready check ==="
echo "PROJ=$PROJ"

fail=0
warn=0

check() {
  if eval "$2" >/dev/null 2>&1; then
    echo "[OK] $1"
  else
    echo "[FAIL] $1"
    fail=$((fail + 1))
  fi
}

warn_if() {
  if eval "$2" >/dev/null 2>&1; then
    echo "[OK] $1"
  else
    echo "[WARN] $1"
    warn=$((warn + 1))
  fi
}

check "pyproject.toml exists" "test -f pyproject.toml"
check "OptionBackend importable" "test -d OptionBackend"
check "quality_checks.py" "test -f OptionBackend/pipeline/quality_checks.py"
check "logging_config.py" "test -f OptionBackend/pipeline/logging_config.py"
check "tbbo_aggregate patched (_side_aggressor_counts)" \
  "grep -q '_side_aggressor_counts' OptionBackend/layer1/data_cleaning/tbbo_aggregate.py"
check "tbbo_aggregate no df.assign side bug" \
  "! grep -q 'df.assign(side=df' OptionBackend/layer1/data_cleaning/tbbo_aggregate.py"
warn_if "minute_align readable" "test -f OptionBackend/layer1/data_cleaning/minute_align.py"

if test -d .venv/bin; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
  check "venv: pandas" "python -c 'import pandas'"
  check "venv: OptionBackend.quality_checks" \
    "python -c 'from OptionBackend.pipeline.quality_checks import DataQualityChecker'"
else
  echo "[WARN] .venv missing — run: python3 -m venv .venv && source .venv/bin/activate && pip install -e ."
  warn=$((warn + 1))
fi

SRC="${OPTION_SOURCE_ROOT:-/srv/quant/research/options/data/tmp/databento}"
if test -d "$SRC"; then
  n=$(find "$SRC" -name "*.dbn.zst" 2>/dev/null | wc -l | tr -d ' ')
  echo "[INFO] DBN files under SOURCE_ROOT: $n"
  for s in definition ohlcv-1m tbbo; do
    if find "$SRC/$s" -name "*.dbn.zst" 2>/dev/null | head -1 | grep -q .; then
      echo "[OK] schema $s has dbn"
    else
      echo "[WARN] schema $s missing or empty"
      warn=$((warn + 1))
    fi
  done
else
  echo "[WARN] OPTION_SOURCE_ROOT not found: $SRC"
  warn=$((warn + 1))
fi

echo "=== done: fail=$fail warn=$warn ==="
if test "$fail" -gt 0; then
  exit 1
fi
exit 0
