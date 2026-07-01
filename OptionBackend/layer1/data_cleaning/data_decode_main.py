from __future__ import annotations

from pathlib import Path

import pandas as pd

from daily_decode import DailyDecoder
from minute_align import MinuteDataAligner
from tbbo_aggregate import TbboMinuteAggregator


RAW_ROOT = Path("/srv/quant/shared_data/options/raw_data")
DECODED_ROOT = Path("/srv/quant/shared_data/options/decoded_data")
DAILY_ROOT = DECODED_ROOT / "daily"
CLEANED_ROOT = Path("/srv/quant/shared_data/options/cleaned_data")

TBBO_LEAF_NAMES = ("gc_futures", "gc_options")
ALIGNMENT_LEAF_NAMES = ("gc_futures", "gc_options")
SOURCE_SCHEMAS = ("ohlcv-1m", "tbbo_1m")
ALIGNED_SCHEMA_DIRS = {
    "ohlcv-1m": "ohlcv_1m_aligned",
    "tbbo_1m": "tbbo_1m_aligned",
}
def run_pipeline(
    *,
    overwrite_decode: bool = False,
    overwrite_tbbo: bool = False,
    overwrite_align: bool = False,
) -> dict[str, pd.DataFrame]:
    DAILY_ROOT.mkdir(parents=True, exist_ok=True)
    CLEANED_ROOT.mkdir(parents=True, exist_ok=True)

    decoder = DailyDecoder(raw_root=RAW_ROOT, daily_root=DAILY_ROOT)
    tbbo_aggregator = TbboMinuteAggregator(
        daily_root=DAILY_ROOT,
        cleaned_root=CLEANED_ROOT,
        leaf_names=TBBO_LEAF_NAMES,
    )
    aligner = MinuteDataAligner(
        cleaned_root=CLEANED_ROOT,
        leaf_names=ALIGNMENT_LEAF_NAMES,
        source_schemas=SOURCE_SCHEMAS,
        aligned_schema_dirs=ALIGNED_SCHEMA_DIRS,
    )

    print("raw_root:", RAW_ROOT)
    print("decoded_root:", DECODED_ROOT)
    print("daily_root:", DAILY_ROOT)
    print("cleaned_root:", CLEANED_ROOT)
    print("source sync: disabled; rebuilding directly from raw_root")

    decode_summary = decoder.build_daily_decoded_tree(
        overwrite=overwrite_decode,
    )
    tbbo_summary = tbbo_aggregator.build_cleaned_data(
        overwrite=overwrite_tbbo,
    )
    alignment_summary = aligner.build_aligned_data(
        overwrite=overwrite_align,
    )

    return {
        "decode_summary": decode_summary,
        "tbbo_summary": tbbo_summary,
        "alignment_summary": alignment_summary,
    }


if __name__ == "__main__":
    results = run_pipeline(
        overwrite_decode=True,
        overwrite_tbbo=True,
        overwrite_align=True,
    )
    for name, frame in results.items():
        print(f"\n{name} rows = {len(frame):,}")
        if not frame.empty:
            print(frame.head(10).to_string(index=False))