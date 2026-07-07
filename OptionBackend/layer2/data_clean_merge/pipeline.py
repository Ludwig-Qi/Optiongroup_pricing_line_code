from __future__ import annotations

import logging

import pandas as pd

from OptionBackend.pipeline.config import PipelinePaths
from OptionBackend.pipeline.gold_filter import GoldDefinitionFilter
from OptionBackend.pipeline.memory_monitor import MemoryMonitor, NullMemoryMonitor

from .data_merger import DailyMergedTableBuilder
from .definition_snapshots import (
    DefinitionSnapshotBuilder,
    IncrementalDefinitionSnapshots,
)

logger = logging.getLogger(__name__)


class DataMergePipeline:
    """
    Stage-3 orchestrator (Layer 2 data_clean_merge):
    optional gold filter -> definition snapshots -> daily merged tables.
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

        self.gold_filter = GoldDefinitionFilter(
            decoded_daily_root=self.paths.daily_root,
            cleaned_root=self.paths.cleaned_root,
            instrument=self.instrument,
        )
        self.snapshot_builder = DefinitionSnapshotBuilder(
            cleaned_root=self.paths.cleaned_root,
            definition_root=self.paths.definition_root,
            definition_fields=self.instrument.definition_fields,
        )
        self.merger = DailyMergedTableBuilder(
            cleaned_root=self.paths.cleaned_root,
            merged_root=self.paths.merged_root,
            instrument=self.instrument,
            memory_monitor=self.memory_monitor,
        )

    def run(
        self,
        *,
        run_gold_filter: bool = False,
        target_dates: set[str] | None = None,
        incremental: bool = True,
        overwrite_merge: bool = False,
        drop_na_market: bool = False,
        drop_na_definition: bool = False,
        fill_na_market: bool = False,
        fill_na_definition: bool = False,
    ) -> dict[str, pd.DataFrame]:
        gold_filter_summary = pd.DataFrame()
        if run_gold_filter:
            gold_filter_summary = self.gold_filter.build_cleaned_data(target_dates=target_dates)

        if incremental:
            return self._run_incremental(
                gold_filter_summary=gold_filter_summary,
                target_dates=target_dates,
                overwrite_merge=overwrite_merge,
                drop_na_market=drop_na_market,
                drop_na_definition=drop_na_definition,
                fill_na_market=fill_na_market,
                fill_na_definition=fill_na_definition,
            )
        return self._run_batch(
            gold_filter_summary=gold_filter_summary,
            target_dates=target_dates,
            overwrite_merge=overwrite_merge,
            drop_na_market=drop_na_market,
            drop_na_definition=drop_na_definition,
            fill_na_market=fill_na_market,
            fill_na_definition=fill_na_definition,
        )

    def _run_incremental(
        self,
        *,
        gold_filter_summary: pd.DataFrame,
        target_dates: set[str] | None,
        overwrite_merge: bool = False,
        drop_na_market: bool = False,
        drop_na_definition: bool = False,
        fill_na_market: bool = False,
        fill_na_definition: bool = False,
    ) -> dict[str, pd.DataFrame]:
        logger.info("Stage 3 running in incremental (memory-efficient) mode")

        snapshot_iterators: dict[str, IncrementalDefinitionSnapshots] = {}
        for leaf_name in self.paths.leaf_names:
            snapshot_iterators[leaf_name] = IncrementalDefinitionSnapshots(
                self.paths.cleaned_root,
                leaf_name,
                definition_fields=self.instrument.definition_fields,
            )
            logger.info(
                "leaf=%s definition files=%d",
                leaf_name,
                snapshot_iterators[leaf_name].total_files,
            )

        with self.memory_monitor.track("Stage3", "merge_all", self.instrument.code):
            merge_summary = self.merger.build_merged_tables_incremental(
                snapshot_iterators,
                target_dates=target_dates,
                overwrite=overwrite_merge,
                drop_na_market=drop_na_market,
                drop_na_definition=drop_na_definition,
                fill_na_market=fill_na_market,
                fill_na_definition=fill_na_definition,
            )

        definition_summary_rows = []
        for leaf_name, iterator in snapshot_iterators.items():
            definition_summary_rows.append(
                {
                    "leaf_name": leaf_name,
                    "definition_files_consumed": iterator.consumed_files,
                    "definition_files_total": iterator.total_files,
                    "latest_snapshot_rows": iterator.current_snapshot_rows,
                }
            )
        definition_summary = pd.DataFrame(definition_summary_rows)

        budget = self.instrument.memory_budgets_mb.get("Stage3", 512)
        self.memory_monitor.check_budget("Stage3", budget)

        return {
            "gold_filter_summary": gold_filter_summary,
            "definition_summary": definition_summary,
            "merge_summary": merge_summary,
        }

    def _run_batch(
        self,
        *,
        gold_filter_summary: pd.DataFrame,
        target_dates: set[str] | None,
        overwrite_merge: bool = False,
        drop_na_market: bool = False,
        drop_na_definition: bool = False,
        fill_na_market: bool = False,
        fill_na_definition: bool = False,
    ) -> dict[str, pd.DataFrame]:
        logger.info("Stage 3 running in batch (legacy) mode")

        market_dates_by_leaf = {
            leaf_name: self.merger.available_market_dates(leaf_name)
            for leaf_name in self.paths.leaf_names
        }

        definition_snapshot_tables: dict[str, dict[str, pd.DataFrame]] = {}
        definition_summary_frames: list[pd.DataFrame] = []

        for leaf_name in self.paths.leaf_names:
            long_table = self.snapshot_builder.collect_definition_long_table(leaf_name)
            snapshots, summary = self.snapshot_builder.build_definition_snapshots(
                long_table,
                market_dates_by_leaf.get(leaf_name, []),
                leaf_name=leaf_name,
            )
            definition_snapshot_tables[leaf_name] = snapshots
            definition_summary_frames.append(summary)
            del long_table

        merge_summary = self.merger.build_merged_tables(
            definition_snapshot_tables,
            target_dates=target_dates,
            overwrite=overwrite_merge,
            drop_na_market=drop_na_market,
            drop_na_definition=drop_na_definition,
            fill_na_market=fill_na_market,
            fill_na_definition=fill_na_definition,
        )

        definition_summary = (
            pd.concat(definition_summary_frames, ignore_index=True)
            if definition_summary_frames
            else pd.DataFrame()
        )

        return {
            "gold_filter_summary": gold_filter_summary,
            "definition_summary": definition_summary,
            "merge_summary": merge_summary,
        }
