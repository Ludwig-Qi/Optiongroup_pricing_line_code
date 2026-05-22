from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.memory_utils import read_parquet_subset, release_memory

logger = logging.getLogger(__name__)


class TbboMinuteAggregator:
    def __init__(self, *, daily_root: Path, cleaned_root: Path, leaf_names: tuple[str, ...]):
        self.daily_root = Path(daily_root)
        self.cleaned_root = Path(cleaned_root)
        self.leaf_names = leaf_names

    @staticmethod
    def should_rebuild_output(input_path: Path, output_path: Path) -> bool:
        if not output_path.exists():
            return True

        if input_path.stat().st_mtime > output_path.stat().st_mtime:
            return True

        try:
            output_df = pd.read_parquet(output_path)
        except Exception:
            return True

        required_columns = {
            "instrument_id",
            "ts_minute",
            "bid_px_close",
            "ask_px_close",
            "mid_px_close",
            "trade_count",
        }
        return output_df.empty or not required_columns.issubset(output_df.columns)

    def build_output_path(self, leaf_name: str, file_date: str) -> Path:
        output_dir = self.cleaned_root / leaf_name / "tbbo_1m"
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir / f"{file_date}.parquet"

    def aggregate_to_minute(self, df: pd.DataFrame) -> pd.DataFrame:
        working = df.copy()
        working["ts_event"] = pd.to_datetime(working["ts_event"], utc=True)
        working["ts_recv"] = pd.to_datetime(working["ts_recv"], utc=True)
        working = working.sort_values(["instrument_id", "ts_event", "sequence", "ts_recv"], kind="stable").reset_index(drop=True)

        working["ts_minute"] = working["ts_event"].dt.floor("min")
        working["mid_px"] = (working["bid_px_00"] + working["ask_px_00"]) / 2.0
        working["spread_px"] = working["ask_px_00"] - working["bid_px_00"]
        working["trade_notional"] = working["price"] * working["size"]

        grouped = working.groupby(["instrument_id", "ts_minute"], sort=True, dropna=False)
        summary = grouped.agg(
            symbol=("symbol", "last"),
            leaf_name=("leaf_name", "last"),
            source_schema=("source_schema", "last"),
            file_date=("file_date", "last"),
            publisher_id=("publisher_id", "last"),
            ts_event_first=("ts_event", "first"),
            ts_event_last=("ts_event", "last"),
            ts_recv_first=("ts_recv", "first"),
            ts_recv_last=("ts_recv", "last"),
            sequence_first=("sequence", "first"),
            sequence_last=("sequence", "last"),
            trade_count=("price", "size"),
            trade_price_open=("price", "first"),
            trade_price_high=("price", "max"),
            trade_price_low=("price", "min"),
            trade_price_close=("price", "last"),
            trade_size_sum=("size", "sum"),
            trade_size_max=("size", "max"),
            trade_notional_sum=("trade_notional", "sum"),
            bid_px_open=("bid_px_00", "first"),
            bid_px_high=("bid_px_00", "max"),
            bid_px_low=("bid_px_00", "min"),
            bid_px_close=("bid_px_00", "last"),
            ask_px_open=("ask_px_00", "first"),
            ask_px_high=("ask_px_00", "max"),
            ask_px_low=("ask_px_00", "min"),
            ask_px_close=("ask_px_00", "last"),
            bid_sz_last=("bid_sz_00", "last"),
            ask_sz_last=("ask_sz_00", "last"),
            bid_ct_last=("bid_ct_00", "last"),
            ask_ct_last=("ask_ct_00", "last"),
            mid_px_open=("mid_px", "first"),
            mid_px_high=("mid_px", "max"),
            mid_px_low=("mid_px", "min"),
            mid_px_close=("mid_px", "last"),
            spread_px_open=("spread_px", "first"),
            spread_px_high=("spread_px", "max"),
            spread_px_low=("spread_px", "min"),
            spread_px_close=("spread_px", "last"),
        ).reset_index()

        side_counts = (
            working.assign(side=working["side"].astype(str))
            .pivot_table(
                index=["instrument_id", "ts_minute"],
                columns="side",
                values="price",
                aggfunc="size",
                fill_value=0,
            )
            .rename(columns={"A": "sell_aggressor_count", "B": "buy_aggressor_count", "N": "unknown_aggressor_count"})
            .reset_index()
        )

        summary = summary.merge(side_counts, on=["instrument_id", "ts_minute"], how="left")
        for column in ["buy_aggressor_count", "sell_aggressor_count", "unknown_aggressor_count"]:
            if column not in summary.columns:
                summary[column] = 0
            summary[column] = summary[column].fillna(0).astype(int)

        return summary.sort_values(["ts_minute", "instrument_id"], kind="stable").reset_index(drop=True)

    def collect_files(self) -> list[tuple[str, Path]]:
        all_files: list[tuple[str, Path]] = []
        for leaf_name in self.leaf_names:
            tbbo_dir = self.daily_root / leaf_name / "tbbo"
            if not tbbo_dir.is_dir():
                logger.info("skip leaf=%s: missing tbbo dir %s", leaf_name, tbbo_dir)
                continue

            parquet_files = sorted(tbbo_dir.glob("*.parquet"))
            logger.info("leaf=%s tbbo_daily_files=%d", leaf_name, len(parquet_files))
            all_files.extend((leaf_name, path) for path in parquet_files)
        return all_files

    def build_cleaned_data(self, *, overwrite: bool = False, target_dates: set[str] | None = None) -> pd.DataFrame:
        all_files = self.collect_files()
        if target_dates is not None:
            all_files = [(leaf_name, path) for leaf_name, path in all_files if path.stem in target_dates]
        if not all_files:
            return pd.DataFrame()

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

            df = read_parquet_subset(path)
            minute_df = self.aggregate_to_minute(df)
            minute_df.to_parquet(output_path, index=False)
            row_count = len(minute_df)
            del df, minute_df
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
