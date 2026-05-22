from __future__ import annotations

import logging

import pandas as pd

from OptionBackend.pipeline.config import PipelinePaths
from OptionBackend.pipeline.gold_filter import GoldDefinitionFilter

from .daily_decode import DailyDecoder
from .minute_align import MinuteDataAligner
from .raw_sync import IncrementalRawSync
from .tbbo_aggregate import TbboMinuteAggregator

logger = logging.getLogger(__name__)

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
        meta = decoder.parse_dbn_path(decoder.raw_root / relative_path)
        group_keys.add((meta["leaf_name"], meta["schema"], meta["file_date"]))
    return group_keys


def extract_impacted_dates(group_keys: set[tuple[str, str, str]]) -> set[str]:
    return {file_date for _, _, file_date in group_keys}


class DataCleaningPipeline:
    """
    Stage-2 orchestrator (Layer 1 data_cleaning):
    sync -> decode -> gold filter -> TBBO 1m -> minute align.
    """

    def __init__(self, paths: PipelinePaths | None = None):
        self.paths = paths or PipelinePaths()
        self.paths.ensure_dirs()

        self.syncer = IncrementalRawSync(
            source_root=self.paths.source_root,
            target_root=self.paths.raw_root,
        )
        self.decoder = DailyDecoder(
            raw_root=self.paths.raw_root,
            daily_root=self.paths.daily_root,
        )
        self.gold_filter = GoldDefinitionFilter(
            decoded_daily_root=self.paths.daily_root,
            cleaned_root=self.paths.cleaned_root,
            leaf_names=self.paths.leaf_names,
        )
        self.tbbo_aggregator = TbboMinuteAggregator(
            daily_root=self.paths.daily_root,
            cleaned_root=self.paths.cleaned_root,
            leaf_names=TBBO_LEAF_NAMES,
        )
        self.aligner = MinuteDataAligner(
            cleaned_root=self.paths.cleaned_root,
            leaf_names=ALIGNMENT_LEAF_NAMES,
            source_schemas=SOURCE_SCHEMAS,
            aligned_schema_dirs=ALIGNED_SCHEMA_DIRS,
        )

    def run(
        self,
        *,
        sync_only: bool = False,
        skip_gold_filter: bool = False,
        overwrite_decode: bool = False,
        overwrite_tbbo: bool = False,
        overwrite_align: bool = False,
    ) -> dict[str, pd.DataFrame]:
        sync_candidates = self.syncer.compare()
        sync_summary = self.syncer.apply(sync_candidates) if sync_candidates else pd.DataFrame()
        impacted_group_keys = build_impacted_group_keys(sync_summary, self.decoder)
        impacted_dates = extract_impacted_dates(impacted_group_keys)

        logger.info("source_root: %s", self.paths.source_root)
        logger.info("raw_root: %s", self.paths.raw_root)
        logger.info("daily_root: %s", self.paths.daily_root)
        logger.info("cleaned_root: %s", self.paths.cleaned_root)
        logger.info("sync_candidates: %d", len(sync_candidates))

        if sync_only:
            return {
                "sync_summary": sync_summary,
                "gold_filter_summary": pd.DataFrame(),
                "decode_summary": pd.DataFrame(),
                "tbbo_summary": pd.DataFrame(),
                "alignment_summary": pd.DataFrame(),
            }

        decode_summary = self.decoder.build_daily_decoded_tree(
            overwrite=overwrite_decode,
            target_groups=impacted_group_keys if impacted_group_keys else set(),
        )

        gold_filter_summary = pd.DataFrame()
        if not skip_gold_filter:
            gold_filter_summary = self.gold_filter.build_cleaned_data(
                target_dates=impacted_dates if impacted_dates else None,
            )

        tbbo_summary = self.tbbo_aggregator.build_cleaned_data(
            overwrite=overwrite_tbbo,
            target_dates=impacted_dates if impacted_dates else None,
        )
        alignment_summary = self.aligner.build_aligned_data(
            overwrite=overwrite_align,
            target_dates=impacted_dates if impacted_dates else None,
        )

        return {
            "sync_summary": sync_summary,
            "gold_filter_summary": gold_filter_summary,
            "decode_summary": decode_summary,
            "tbbo_summary": tbbo_summary,
            "alignment_summary": alignment_summary,
        }
