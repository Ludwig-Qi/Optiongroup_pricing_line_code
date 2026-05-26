from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

# Package root: engineered_output/ (parent of OptionBackend/)
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from OptionBackend.layer1.data_cleaning.pipeline import DataCleaningPipeline
from OptionBackend.layer1.raw_data_fetch.batch_downloader import DatabentoBatchDownloader
from OptionBackend.layer1.raw_data_fetch.config import FetchConfig
from OptionBackend.layer2.data_clean_merge.pipeline import DataMergePipeline
from OptionBackend.pipeline.config import PipelinePaths
from OptionBackend.pipeline.logging_config import setup_pipeline_logger
from OptionBackend.pipeline.memory_monitor import MemoryMonitor, NullMemoryMonitor, enable_tracemalloc_debug


def resolve_stages(stage_args: list[str] | None) -> set[str]:
    """
    Normalize CLI stage options into an executable stage set.

    - default: run Stage 2 + 3 (Stage 1 downloader is a placeholder)
    - includes "all": run Stage 1 + 2 + 3
    """
    if not stage_args:
        return {"2", "3"}
    if "all" in stage_args:
        return {"1", "2", "3"}
    return set(stage_args)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run option data pipeline stages 1->2->3")
    parser.add_argument(
        "--stage",
        action="append",
        choices=("1", "2", "3", "all"),
        default=None,
        help="Repeatable. 1=raw fetch, 2=cleaning, 3=merge, all=sequential (default: 2+3)",
    )
    parser.add_argument(
        "--instrument",
        default="gc",
        help="Instrument code from registry (e.g. gc, si)",
    )

    # Stage 1
    parser.add_argument("--start", default="2026-05-01", help="Stage 1 start date")
    parser.add_argument("--end", default="2026-05-19", help="Stage 1 end date")
    parser.add_argument("--schema", default="tbbo", dest="market_data_schema", help="Market data schema")

    # Stage 2
    parser.add_argument("--sync-only", action="store_true", help="Stage 2: only sync raw files")
    parser.add_argument("--skip-gold-filter", action="store_true", help="Stage 2: skip gold definition filter")
    parser.add_argument("--overwrite-decode", action="store_true", help="Stage 2: force re-decode all groups")
    parser.add_argument("--overwrite-tbbo", action="store_true", help="Stage 2: force re-aggregate TBBO")
    parser.add_argument("--overwrite-align", action="store_true", help="Stage 2: force re-align minute data")
    parser.add_argument(
        "--direct-aggregate-tbbo",
        action="store_true",
        help="Stage 2: decode TBBO -> filter -> 1m aggregate in one pass (single DBN only)",
    )
    parser.add_argument(
        "--keep-decoded-tbbo",
        action="store_true",
        default=True,
        help="When using --direct-aggregate-tbbo, also write decoded tick parquet",
    )
    parser.add_argument(
        "--no-keep-decoded-tbbo",
        action="store_false",
        dest="keep_decoded_tbbo",
        help="Skip writing decoded tbbo parquet when using direct aggregate",
    )

    # Stage 3
    parser.add_argument("--run-gold-filter", action="store_true", help="Stage 3: re-run gold filter from decoded")
    parser.add_argument("--target-dates", nargs="*", help="Only process specified dates (YYYY-MM-DD)")
    parser.add_argument(
        "--no-incremental",
        action="store_true",
        help="Stage 3: use legacy batch mode instead of incremental snapshots",
    )

    # Memory monitoring
    parser.add_argument("--memory-log", action="store_true", help="Enable RSS memory monitor and JSONL log")
    parser.add_argument("--memory-debug", action="store_true", help="Enable tracemalloc (debug only)")
    parser.add_argument(
        "--memory-budget-stage2",
        type=int,
        default=None,
        help="Stage 2 RSS warning threshold in MB (default: from instrument config)",
    )
    parser.add_argument(
        "--memory-fail-on-budget",
        action="store_true",
        help="Abort if stage memory budget is exceeded",
    )

    # General
    parser.add_argument("--dry-run", action="store_true", help="Print planned actions without executing")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level",
    )

    return parser.parse_args()


def _build_memory_monitor(args: argparse.Namespace, paths: PipelinePaths) -> MemoryMonitor:
    if not args.memory_log:
        return NullMemoryMonitor()
    log_dir = paths.merged_root.parent / "logs" / "memory"
    return MemoryMonitor(log_dir=log_dir, enabled=True)


def main() -> None:
    args = parse_args()
    stages = resolve_stages(args.stage)

    level = getattr(logging, args.log_level.upper(), logging.INFO)
    logger = setup_pipeline_logger(level=level)

    paths = PipelinePaths(instrument=args.instrument)
    for warning in paths.validate():
        logger.warning("paths: %s", warning)

    target_dates_set: set[str] | None = None
    if args.target_dates:
        target_dates_set = set(args.target_dates)

    if args.dry_run:
        logger.info("[DRY-RUN] instrument=%s stages=%s", args.instrument, sorted(stages))
        if "1" in stages:
            logger.info("[DRY-RUN] Stage 1: fetch %s -> %s schema=%s", args.start, args.end, args.market_data_schema)
        if "2" in stages:
            logger.info(
                "[DRY-RUN] Stage 2: sync_only=%s skip_gold_filter=%s direct_tbbo=%s memory_log=%s",
                args.sync_only,
                args.skip_gold_filter,
                args.direct_aggregate_tbbo,
                args.memory_log,
            )
        if "3" in stages:
            logger.info(
                "[DRY-RUN] Stage 3: incremental=%s target_dates=%s",
                not args.no_incremental,
                target_dates_set,
            )
        return

    if args.memory_debug:
        enable_tracemalloc_debug()

    memory_monitor = _build_memory_monitor(args, paths)
    run_id = time.strftime("%Y%m%d_%H%M%S")

    budget_stage2 = args.memory_budget_stage2
    if budget_stage2 is None:
        budget_stage2 = paths.instrument_config.memory_budgets_mb.get("Stage2", 2048)

    if "1" in stages:
        logger.info("=== Stage 1: raw_data_fetch ===")
        config = FetchConfig(
            start=args.start,
            end=args.end,
            market_data_schema=args.market_data_schema,
        )
        with memory_monitor.track("Stage1", "fetch", args.instrument):
            DatabentoBatchDownloader(config).run()

    if "2" in stages:
        logger.info("=== Stage 2: data_cleaning ===")
        cleaning = DataCleaningPipeline(paths=paths, memory_monitor=memory_monitor)
        cleaning.run(
            sync_only=args.sync_only,
            skip_gold_filter=args.skip_gold_filter,
            overwrite_decode=args.overwrite_decode,
            overwrite_tbbo=args.overwrite_tbbo,
            overwrite_align=args.overwrite_align,
            direct_aggregate_tbbo=args.direct_aggregate_tbbo,
            keep_decoded_tbbo=args.keep_decoded_tbbo,
        )
        memory_monitor.check_budget(
            "Stage2",
            budget_stage2,
            fail=args.memory_fail_on_budget,
        )

    if "3" in stages:
        logger.info("=== Stage 3: data_clean_merge ===")
        merge = DataMergePipeline(paths=paths, memory_monitor=memory_monitor)
        merge.run(
            run_gold_filter=args.run_gold_filter,
            target_dates=target_dates_set,
            incremental=not args.no_incremental,
        )
        budget_stage3 = paths.instrument_config.memory_budgets_mb.get("Stage3", 512)
        memory_monitor.check_budget(
            "Stage3",
            budget_stage3,
            fail=args.memory_fail_on_budget,
        )

    if args.memory_log and isinstance(memory_monitor, MemoryMonitor):
        memory_monitor.log_report(run_id)

    logger.info("Pipeline finished.")


if __name__ == "__main__":
    main()
