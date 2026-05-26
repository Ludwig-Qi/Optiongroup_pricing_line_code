#!/usr/bin/env bash
# yibin-optionbackend pipeline runner — see docs/RUNBOOK_FULL_PIPELINE.md
set -euo pipefail
PROJ="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJ"
source .venv/bin/activate

export OPTION_SOURCE_ROOT="${OPTION_SOURCE_ROOT:-/srv/quant/research/options/data/tmp/databento}"
export OPTION_RAW_ROOT="${OPTION_RAW_ROOT:-/srv/quant/shared_data/options/raw_data}"
export OPTION_DECODED_ROOT="${OPTION_DECODED_ROOT:-/srv/quant/shared_data/options/decoded_data}"
export OPTION_CLEANED_ROOT="${OPTION_CLEANED_ROOT:-/srv/quant/shared_data/options/cleaned_data}"
export OPTION_MERGED_ROOT="${OPTION_MERGED_ROOT:-/srv/quant/shared_data/options/merged}"

MODE="${1:-incr}"
shift || true

case "$MODE" in
  smoke)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --target-dates 2026-05-01 --memory-log
    ;;
  incr)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log "$@"
    ;;
  full)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
      --overwrite-decode --overwrite-gold-filter --overwrite-tbbo --overwrite-align
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log --overwrite-merge "$@"
    ;;
  s2only)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log "$@"
    ;;
  s3only)
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log "$@"
    ;;
  *)
    echo "Usage: $0 {smoke|incr|full|s2only|s3only} [extra args e.g. --target-dates 2026-05-07]"
    exit 1
    ;;
esac
