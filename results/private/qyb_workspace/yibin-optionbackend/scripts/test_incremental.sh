#!/usr/bin/env bash
# Incremental update verification script.
# Verifies that re-running the pipeline without new data does NOT modify existing outputs.
#
# Usage:
#   bash scripts/test_incremental.sh
#
# Prerequisites:
#   - Pipeline has been run at least once (cleaned/merged dirs populated)
#   - Environment variables OPTION_* are set
set -euo pipefail

PROJ="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJ"
source .venv/bin/activate 2>/dev/null || true

CLEANED="${OPTION_CLEANED_ROOT:-/srv/quant/shared_data/options/cleaned_data}"
MERGED="${OPTION_MERGED_ROOT:-/srv/quant/shared_data/options/merged}"

echo "=== Incremental Update Test ==="
echo "CLEANED=$CLEANED"
echo "MERGED=$MERGED"
echo ""

SNAPSHOT_FILE="/tmp/incremental_test_mtime_snapshot.txt"

snapshot_mtimes() {
    local label="$1"
    echo "[$label] Snapshotting mtimes..."
    find "$CLEANED" "$MERGED" -name "*.parquet" -printf "%T@ %p\n" 2>/dev/null | sort -k2 > "$SNAPSHOT_FILE.$label"
    echo "  Files captured: $(wc -l < "$SNAPSHOT_FILE.$label")"
}

compare_mtimes() {
    local before="$1"
    local after="$2"
    echo ""
    echo "Comparing mtimes: $before vs $after"
    local changed
    changed=$(diff "$SNAPSHOT_FILE.$before" "$SNAPSHOT_FILE.$after" 2>/dev/null | grep "^[<>]" | wc -l || true)
    if [ "$changed" -eq 0 ]; then
        echo "  PASS: No files modified (pure incremental)"
        return 0
    else
        echo "  FAIL: $changed line(s) differ — files were modified!"
        diff "$SNAPSHOT_FILE.$before" "$SNAPSHOT_FILE.$after" | head -20
        return 1
    fi
}

echo "--- Step 1: Snapshot current state ---"
snapshot_mtimes "before"

echo ""
echo "--- Step 2: Re-run Stage 2 (should skip all) ---"
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log 2>&1 | tail -5

echo ""
echo "--- Step 3: Re-run Stage 3 (should skip all) ---"
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log 2>&1 | tail -5

echo ""
echo "--- Step 4: Snapshot after re-run ---"
snapshot_mtimes "after"

echo ""
echo "--- Step 5: Compare ---"
if compare_mtimes "before" "after"; then
    echo ""
    echo "=== TEST PASSED: Incremental mode confirmed ==="
    echo "Re-running pipeline without new data does not modify outputs."
else
    echo ""
    echo "=== TEST FAILED: Some files were modified ==="
    echo "The pipeline is NOT purely incremental — outputs were rewritten."
    exit 1
fi

rm -f "$SNAPSHOT_FILE.before" "$SNAPSHOT_FILE.after"
