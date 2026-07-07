from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pandas as pd

from OptionBackend.pipeline.config import PipelinePaths
from OptionBackend.pipeline.gold_filter import GoldDefinitionFilter
from OptionBackend.pipeline.memory_monitor import MemoryMonitor, NullMemoryMonitor

from .daily_decode import DailyDecoder
from .minute_align import MinuteDataAligner
from .raw_sync import IncrementalRawSync
from .tbbo_aggregate import TbboMinuteAggregator

if TYPE_CHECKING:
    from OptionBackend.pipeline.instrument_config import InstrumentConfig

logger = logging.getLogger(__name__)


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
    sync -> decode -> gold filter (definition + market) -> TBBO 1m -> minute align.

    gold_filter must run before TBBO aggregation and minute align so that only
    definition-selected instruments are aggregated and aligned.
    """

    def __init__(
        self,
        paths: PipelinePaths | None = None,
        *,
        memory_monitor: MemoryMonitor | None = None,
    ):
        self.paths = paths or PipelinePaths()
        self.paths.ensure_dirs()
        self.instrument = self.paths.instrument_config
        self.memory_monitor = memory_monitor or NullMemoryMonitor()

        self.syncer = IncrementalRawSync(
            source_root=self.paths.source_root,
            target_root=self.paths.raw_root,
        )
        self.decoder = DailyDecoder(
            raw_root=self.paths.raw_root,
            daily_root=self.paths.daily_root,
            memory_monitor=self.memory_monitor,
            instrument=self.instrument,
        )
        self.gold_filter = GoldDefinitionFilter(
            decoded_daily_root=self.paths.daily_root,
            cleaned_root=self.paths.cleaned_root,
            instrument=self.instrument,
        )
        self.tbbo_aggregator = TbboMinuteAggregator(
            daily_root=self.paths.daily_root,
            cleaned_root=self.paths.cleaned_root,
            instrument=self.instrument,
            memory_monitor=self.memory_monitor,
        )
        self.aligner = MinuteDataAligner(
            cleaned_root=self.paths.cleaned_root,
            instrument=self.instrument,
            memory_monitor=self.memory_monitor,
        )

    def run(
        self,
        *,
        sync_only: bool = False,
        skip_gold_filter: bool = False,
        overwrite_decode: bool = False,
        overwrite_gold_filter: bool = False,
        overwrite_tbbo: bool = False,
        overwrite_align: bool = False,
        direct_aggregate_tbbo: bool = False,
        keep_decoded_tbbo: bool = True,
    ) -> dict[str, pd.DataFrame]:
        sync_candidates = self.syncer.compare()
        sync_summary = self.syncer.apply(sync_candidates) if sync_candidates else pd.DataFrame()
        impacted_group_keys = build_impacted_group_keys(sync_summary, self.decoder)
        impacted_dates = extract_impacted_dates(impacted_group_keys)

        logger.info("instrument: %s", self.instrument.code)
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

        self.decoder.direct_aggregate_tbbo = direct_aggregate_tbbo
        self.decoder.keep_decoded_tbbo = keep_decoded_tbbo
        self.decoder.gold_filter = self.gold_filter
        self.decoder.tbbo_aggregator = self.tbbo_aggregator

        with self.memory_monitor.track("Stage2", "decode", context=self.instrument.code):
            decode_summary = self.decoder.build_daily_decoded_tree(
                leaf_names=self.instrument.leaf_names,
                overwrite=overwrite_decode,
                target_groups=impacted_group_keys if impacted_group_keys else None,
            )

        gold_filter_summary = pd.DataFrame()
        if not skip_gold_filter and not direct_aggregate_tbbo:
            with self.memory_monitor.track("Stage2", "gold_filter", context=self.instrument.code):
                gold_filter_summary = self.gold_filter.build_cleaned_data(
                    target_dates=impacted_dates if impacted_dates else None,
                    overwrite=overwrite_gold_filter,
                )
        elif direct_aggregate_tbbo:
            logger.info("Skipping separate gold_filter pass (inline with direct TBBO aggregate)")
        else:
            logger.info(
                "gold_filter runs before TBBO aggregate and minute align "
                "(definition whitelist restricts instrument grid)"
            )

        tbbo_summary = pd.DataFrame()
        if not direct_aggregate_tbbo:
            with self.memory_monitor.track("Stage2", "tbbo_aggregate", context=self.instrument.code):
                tbbo_summary = self.tbbo_aggregator.build_cleaned_data(
                    overwrite=overwrite_tbbo,
                    target_dates=impacted_dates if impacted_dates else None,
                )

        with self.memory_monitor.track("Stage2", "minute_align", context=self.instrument.code):
            alignment_summary = self.aligner.build_aligned_data(
                overwrite=overwrite_align,
                target_dates=impacted_dates if impacted_dates else None,
            )

        budget = self.instrument.memory_budgets_mb.get("Stage2", 2048)
        self.memory_monitor.check_budget("Stage2", budget)

        return {
            "sync_summary": sync_summary,
            "gold_filter_summary": gold_filter_summary,
            "decode_summary": decode_summary,
            "tbbo_summary": tbbo_summary,
            "alignment_summary": alignment_summary,
        }
