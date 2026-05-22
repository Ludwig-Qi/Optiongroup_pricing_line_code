from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from OptionBackend.layer1.data_cleaning.pipeline import DataCleaningPipeline
from OptionBackend.layer1.raw_data_fetch.batch_downloader import DatabentoBatchDownloader
from OptionBackend.layer1.raw_data_fetch.config import FetchConfig
from OptionBackend.layer2.data_clean_merge.pipeline import DataMergePipeline
from OptionBackend.pipeline.logging_config import setup_pipeline_logger


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run option data pipeline stages 1->2->3")
    parser.add_argument(
        "--stage",
        choices=("1", "2", "3", "all"),
        default="all",
        help="1=raw fetch, 2=cleaning, 3=merge, all=sequential",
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

    # Stage 3
    parser.add_argument("--run-gold-filter", action="store_true", help="Stage 3: re-run gold filter from decoded")
    parser.add_argument("--target-dates", nargs="*", help="Only process specified dates (YYYY-MM-DD)")
    parser.add_argument(
        "--no-incremental", action="store_true",
        help="Stage 3: use legacy batch mode instead of incremental snapshots",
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


def main() -> None:
    args = parse_args()

    level = getattr(logging, args.log_level.upper(), logging.INFO)
    logger = setup_pipeline_logger(level=level)

    target_dates_set: set[str] | None = None
    if args.target_dates:
        target_dates_set = set(args.target_dates)

    if args.dry_run:
        logger.info("[DRY-RUN] stages to run: %s", args.stage)
        if args.stage in {"1", "all"}:
            logger.info("[DRY-RUN] Stage 1: fetch %s -> %s schema=%s", args.start, args.end, args.market_data_schema)
        if args.stage in {"2", "all"}:
            logger.info(
                "[DRY-RUN] Stage 2: sync_only=%s skip_gold_filter=%s overwrite_decode=%s",
                args.sync_only, args.skip_gold_filter, args.overwrite_decode,
            )
        if args.stage in {"3", "all"}:
            logger.info(
                "[DRY-RUN] Stage 3: run_gold_filter=%s incremental=%s target_dates=%s",
                args.run_gold_filter, not args.no_incremental, target_dates_set,
            )
        return

    if args.stage in {"1", "all"}:
        logger.info("=== Stage 1: raw_data_fetch ===")
        config = FetchConfig(
            start=args.start,
            end=args.end,
            market_data_schema=args.market_data_schema,
        )
        DatabentoBatchDownloader(config).run()

    if args.stage in {"2", "all"}:
        logger.info("=== Stage 2: data_cleaning ===")
        DataCleaningPipeline().run(
            sync_only=args.sync_only,
            skip_gold_filter=args.skip_gold_filter,
            overwrite_decode=args.overwrite_decode,
            overwrite_tbbo=args.overwrite_tbbo,
            overwrite_align=args.overwrite_align,
        )

    if args.stage in {"3", "all"}:
        logger.info("=== Stage 3: data_clean_merge ===")
        DataMergePipeline().run(
            run_gold_filter=args.run_gold_filter,
            target_dates=target_dates_set,
            incremental=not args.no_incremental,
        )

    logger.info("Pipeline finished.")


if __name__ == "__main__":
    main()
