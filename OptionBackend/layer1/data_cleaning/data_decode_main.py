from __future__ import annotations

from pathlib import Path

import pandas as pd

from daily_decode import DailyDecoder
from minute_align import MinuteDataAligner
from raw_sync import IncrementalRawSync
from tbbo_aggregate import TbboMinuteAggregator


SOURCE_ROOT = Path("/srv/quant/research/options/data/tmp/databento")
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


def build_impacted_group_keys(sync_df: pd.DataFrame, decoder: DailyDecoder) -> set[tuple[str, str, str]]:
    if sync_df.empty:
        return set()

    group_keys: set[tuple[str, str, str]] = set()
    for relative_path in sync_df["relative_path"].astype(str):
        meta = decoder.parse_dbn_path(RAW_ROOT / relative_path)
        group_keys.add((meta["leaf_name"], meta["schema"], meta["file_date"]))
    return group_keys


def extract_impacted_dates(group_keys: set[tuple[str, str, str]]) -> set[str]:
    return {file_date for _, _, file_date in group_keys}


def run_pipeline(
    *,
    sync_only: bool = False,
    overwrite_decode: bool = False,
    overwrite_tbbo: bool = False,
    overwrite_align: bool = False,
) -> dict[str, pd.DataFrame]:
    RAW_ROOT.mkdir(parents=True, exist_ok=True)
    DAILY_ROOT.mkdir(parents=True, exist_ok=True)
    CLEANED_ROOT.mkdir(parents=True, exist_ok=True)

    syncer = IncrementalRawSync(source_root=SOURCE_ROOT, target_root=RAW_ROOT)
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

    sync_candidates = syncer.compare()
    sync_summary = syncer.apply(sync_candidates) if sync_candidates else pd.DataFrame()
    impacted_group_keys = build_impacted_group_keys(sync_summary, decoder)
    impacted_dates = extract_impacted_dates(impacted_group_keys)

    print("source_root:", SOURCE_ROOT)
    print("raw_root:", RAW_ROOT)
    print("decoded_root:", DECODED_ROOT)
    print("daily_root:", DAILY_ROOT)
    print("cleaned_root:", CLEANED_ROOT)
    print("sync_candidates:", len(sync_candidates))
    if not sync_summary.empty:
        print(sync_summary[["action", "relative_path"]].head(20).to_string(index=False))
    else:
        print("No new or updated raw files were found.")

    if sync_only:
        return {
            "sync_summary": sync_summary,
            "decode_summary": pd.DataFrame(),
            "tbbo_summary": pd.DataFrame(),
            "alignment_summary": pd.DataFrame(),
        }

    decode_summary = decoder.build_daily_decoded_tree(
        overwrite=overwrite_decode,
        target_groups=impacted_group_keys if impacted_group_keys else set(),
    )
    tbbo_summary = tbbo_aggregator.build_cleaned_data(
        overwrite=overwrite_tbbo,
        target_dates=impacted_dates if impacted_dates else set(),
    )
    alignment_summary = aligner.build_aligned_data(
        overwrite=overwrite_align,
        target_dates=impacted_dates if impacted_dates else set(),
    )

    return {
        "sync_summary": sync_summary,
        "decode_summary": decode_summary,
        "tbbo_summary": tbbo_summary,
        "alignment_summary": alignment_summary,
    }


if __name__ == "__main__":
    results = run_pipeline()
    for name, frame in results.items():
        print(f"\n{name} rows = {len(frame):,}")
        if not frame.empty:
            print(frame.head(10).to_string(index=False))