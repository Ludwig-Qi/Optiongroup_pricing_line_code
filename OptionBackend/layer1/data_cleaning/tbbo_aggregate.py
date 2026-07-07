from __future__ import annotations

import logging
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.memory_utils import (
    downgrade_dtypes,
    parquet_has_columns,
    read_parquet_subset,
    release_memory,
)
from OptionBackend.pipeline.quality_checks import DataQualityChecker

if TYPE_CHECKING:
    from OptionBackend.pipeline.instrument_config import InstrumentConfig
    from OptionBackend.pipeline.memory_monitor import MemoryMonitor

logger = logging.getLogger(__name__)

TBBO_OUTPUT_REQUIRED = {
    "instrument_id",
    "ts_minute",
    "bid_px_close",
    "ask_px_close",
    "mid_px_close",
    "trade_count",
}


class TbboMinuteAggregator:
    def __init__(
        self,
        *,
        daily_root: Path,
        cleaned_root: Path,
        instrument: InstrumentConfig | str,
        leaf_names: tuple[str, ...] | None = None,
        memory_monitor: MemoryMonitor | None = None,
    ):
        self.daily_root = Path(daily_root)
        self.cleaned_root = Path(cleaned_root)
        self.memory_monitor = memory_monitor
        if isinstance(instrument, str):
            from OptionBackend.pipeline.instrument_config import get_instrument_config

            instrument = get_instrument_config(instrument)
        self.instrument = instrument
        self.leaf_names = leaf_names if leaf_names is not None else instrument.leaf_names

    def _dtype_map(self) -> dict[str, str]:
        return self.instrument.effective_dtype_map()

    @staticmethod
    def should_rebuild_output(input_path: Path, output_path: Path) -> bool:
        if not output_path.exists():
            return True

        if input_path.stat().st_mtime > output_path.stat().st_mtime:
            return True

        return not parquet_has_columns(output_path, TBBO_OUTPUT_REQUIRED)

    def build_output_path(self, leaf_name: str, file_date: str) -> Path:
        output_dir = self.cleaned_root / leaf_name / "tbbo_1m"
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir / f"{file_date}.parquet"

    @staticmethod
    def _normalize_side_label(value: object) -> str:
        text = str(value).strip().upper()
        if not text:
            return "N"
        return text[-1] if text[-1] in {"A", "B", "N"} else text[:1]

    @classmethod
    def _side_aggressor_counts(cls, working: pd.DataFrame) -> pd.DataFrame:
        """Per-minute aggressor counts; must use `working` (has ts_minute), not raw df."""
        base = working[["instrument_id", "ts_minute"]].drop_duplicates()
        if "side" not in working.columns or "price" not in working.columns:
            for column in ("sell_aggressor_count", "buy_aggressor_count", "unknown_aggressor_count"):
                base[column] = 0
            return base

        side_frame = working.loc[:, ["instrument_id", "ts_minute", "side", "price"]].copy()
        side_frame["side_key"] = side_frame["side"].map(cls._normalize_side_label)
        counts = (
            side_frame.groupby(["instrument_id", "ts_minute", "side_key"], dropna=False)["price"]
            .size()
            .unstack(fill_value=0)
            .reset_index()
        )
        rename = {
            "A": "sell_aggressor_count",
            "B": "buy_aggressor_count",
            "N": "unknown_aggressor_count",
        }
        counts = counts.rename(columns={key: rename[key] for key in rename if key in counts.columns})
        for column in rename.values():
            if column not in counts.columns:
                counts[column] = 0
        return counts.loc[
            :, ["instrument_id", "ts_minute", *rename.values()]
        ]

    def aggregate_to_minute(self, df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df.copy()

        working = df.copy()
        working["ts_event"] = pd.to_datetime(working["ts_event"], utc=True)
        if "ts_recv" in working.columns:
            working["ts_recv"] = pd.to_datetime(working["ts_recv"], utc=True)
        sort_columns = [
            column
            for column in ("instrument_id", "ts_event", "sequence", "ts_recv")
            if column in working.columns
        ]
        working = working.sort_values(sort_columns, kind="stable").reset_index(drop=True)

        working["ts_minute"] = working["ts_event"].dt.floor("min")
        working["mid_px"] = (working["bid_px_00"] + working["ask_px_00"]) / 2.0
        working["spread_px"] = working["ask_px_00"] - working["bid_px_00"]
        working["trade_notional"] = working["price"] * working["size"]

        agg_spec: dict[str, tuple[str, str]] = {
            "symbol": ("symbol", "last"),
            "leaf_name": ("leaf_name", "last"),
            "source_schema": ("source_schema", "last"),
            "file_date": ("file_date", "last"),
            "publisher_id": ("publisher_id", "last"),
            "ts_event_first": ("ts_event", "first"),
            "ts_event_last": ("ts_event", "last"),
            "trade_count": ("price", "size"),
            "trade_price_open": ("price", "first"),
            "trade_price_high": ("price", "max"),
            "trade_price_low": ("price", "min"),
            "trade_price_close": ("price", "last"),
            "trade_size_sum": ("size", "sum"),
            "trade_size_max": ("size", "max"),
            "trade_notional_sum": ("trade_notional", "sum"),
            "bid_px_open": ("bid_px_00", "first"),
            "bid_px_high": ("bid_px_00", "max"),
            "bid_px_low": ("bid_px_00", "min"),
            "bid_px_close": ("bid_px_00", "last"),
            "ask_px_open": ("ask_px_00", "first"),
            "ask_px_high": ("ask_px_00", "max"),
            "ask_px_low": ("ask_px_00", "min"),
            "ask_px_close": ("ask_px_00", "last"),
            "bid_sz_last": ("bid_sz_00", "last"),
            "ask_sz_last": ("ask_sz_00", "last"),
            "bid_ct_last": ("bid_ct_00", "last"),
            "ask_ct_last": ("ask_ct_00", "last"),
            "mid_px_open": ("mid_px", "first"),
            "mid_px_high": ("mid_px", "max"),
            "mid_px_low": ("mid_px", "min"),
            "mid_px_close": ("mid_px", "last"),
            "spread_px_open": ("spread_px", "first"),
            "spread_px_high": ("spread_px", "max"),
            "spread_px_low": ("spread_px", "min"),
            "spread_px_close": ("spread_px", "last"),
        }
        if "ts_recv" in working.columns:
            agg_spec["ts_recv_first"] = ("ts_recv", "first")
            agg_spec["ts_recv_last"] = ("ts_recv", "last")
        if "sequence" in working.columns:
            agg_spec["sequence_first"] = ("sequence", "first")
            agg_spec["sequence_last"] = ("sequence", "last")

        grouped = working.groupby(["instrument_id", "ts_minute"], sort=True, dropna=False)
        agg_spec = {
            key: spec
            for key, spec in agg_spec.items()
            if spec[0] in working.columns or spec[0] in working
        }
        summary = grouped.agg(**agg_spec).reset_index()

        side_counts = self._side_aggressor_counts(working)
        summary = summary.merge(side_counts, on=["instrument_id", "ts_minute"], how="left")
        del side_counts, grouped, working
        release_memory()

        for column in ("buy_aggressor_count", "sell_aggressor_count", "unknown_aggressor_count"):
            if column not in summary.columns:
                summary[column] = 0
            summary[column] = summary[column].fillna(0).astype(int)

        return downgrade_dtypes(
            summary.sort_values(["ts_minute", "instrument_id"], kind="stable").reset_index(drop=True),
            dtype_map=self._dtype_map(),
        )

    def resolve_tbbo_input_path(self, leaf_name: str, file_date: str) -> Path | None:
        """Prefer gold-filtered cleaned TBBO; fall back to decoded daily TBBO."""
        cleaned_path = self.cleaned_root / leaf_name / "tbbo" / f"{file_date}.parquet"
        if cleaned_path.exists():
            return cleaned_path
        daily_path = self.daily_root / leaf_name / "tbbo" / f"{file_date}.parquet"
        if daily_path.exists():
            return daily_path
        return None

    def collect_files(self) -> list[tuple[str, Path]]:
        all_files: list[tuple[str, Path]] = []
        for leaf_name in self.leaf_names:
            date_set: set[str] = set()
            for root in (self.cleaned_root, self.daily_root):
                tbbo_dir = root / leaf_name / "tbbo"
                if tbbo_dir.is_dir():
                    date_set.update(path.stem for path in tbbo_dir.glob("*.parquet"))

            if not date_set:
                logger.info("skip leaf=%s: missing tbbo dir under cleaned and daily roots", leaf_name)
                continue

            cleaned_count = 0
            daily_count = 0
            for file_date in sorted(date_set):
                path = self.resolve_tbbo_input_path(leaf_name, file_date)
                if path is None:
                    continue
                all_files.append((leaf_name, path))
                if self.cleaned_root in path.parents:
                    cleaned_count += 1
                else:
                    daily_count += 1

            logger.info(
                "leaf=%s tbbo_input_files=%d (cleaned=%d daily_fallback=%d)",
                leaf_name,
                cleaned_count + daily_count,
                cleaned_count,
                daily_count,
            )
        return all_files

    def build_cleaned_data(self, *, overwrite: bool = False, target_dates: set[str] | None = None) -> pd.DataFrame:
        all_files = self.collect_files()
        if target_dates is not None:
            all_files = [(leaf_name, path) for leaf_name, path in all_files if path.stem in target_dates]
        if not all_files:
            return pd.DataFrame()

        read_columns = list(self.instrument.tbbo_decode_read_columns)
        records: list[dict[str, object]] = []
        progress = tqdm(all_files, total=len(all_files), desc="Aggregating TBBO to 1m", unit="file")
        current_leaf = None

        for leaf_name, path in progress:
            if leaf_name != current_leaf:
                current_leaf = leaf_name
                logger.info("starting cleaned aggregation for leaf=%s", leaf_name)

            file_date = path.stem
            output_path = self.build_output_path(leaf_name, file_date)
            progress.set_postfix(leaf=leaf_name, date=file_date, refresh=False)
            context = f"{leaf_name}/{file_date}"

            if not overwrite and not self.should_rebuild_output(path, output_path):
                records.append(
                    {
                        "leaf_name": leaf_name,
                        "file_date": file_date,
                        "input_path": str(path),
                        "output_path": str(output_path),
                        "row_count": None,
                        "skipped": True,
                    }
                )
                continue

            track_ctx = (
                self.memory_monitor.track("Stage2", "tbbo_date", context)
                if self.memory_monitor is not None
                else nullcontext()
            )
            with track_ctx:
                df = read_parquet_subset(path, columns=read_columns)
                minute_df = self.aggregate_to_minute(df)
                del df
                release_memory()
                minute_df.to_parquet(output_path, index=False)
                row_count = len(minute_df)
                DataQualityChecker.log_issues(minute_df, "Stage2.TbboAggregate", context)
                del minute_df
                release_memory()

            records.append(
                {
                    "leaf_name": leaf_name,
                    "file_date": file_date,
                    "input_path": str(path),
                    "output_path": str(output_path),
                    "row_count": row_count,
                    "skipped": False,
                }
            )

        progress.close()
        return pd.DataFrame(records)
