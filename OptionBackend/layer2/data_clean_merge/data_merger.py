from __future__ import annotations

import logging
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.instrument_config import DEFINITION_FIELDS
from OptionBackend.pipeline.memory_utils import downgrade_dtypes, read_parquet_subset, release_memory

from .definition_snapshots import available_columns

if TYPE_CHECKING:
    from OptionBackend.pipeline.instrument_config import InstrumentConfig
    from OptionBackend.pipeline.memory_monitor import MemoryMonitor
    from .definition_snapshots import IncrementalDefinitionSnapshots

logger = logging.getLogger(__name__)

MARKET_SCHEMA_DIRS = {
    "ohlcv": "ohlcv_1m_aligned",
    "tbbo": "tbbo_1m_aligned",
}

MERGE_OHLC_FFILL_COLS = ("open", "high", "low", "close")
MERGE_TBBO_FFILL_COLS = ("bid_px", "ask_px", "mid_px", "spread_px", "last_trade_price")
MERGE_ZERO_FILL_COLS = (
    "volume",
    "trade_count",
    "last_trade_size_sum",
    "trade_notional_sum",
    "bid_sz",
    "ask_sz",
    "bid_ct",
    "ask_ct",
)
DEFINITION_STRING_COLS = tuple(
    col
    for col in DEFINITION_FIELDS
    if col not in {"instrument_id", "underlying_id", "strike_price", "contract_multiplier", "min_price_increment"}
)


class DailyMergedTableBuilder:
    """Merge aligned OHLCV + TBBO with definition snapshots into daily research tables."""

    def __init__(
        self,
        *,
        cleaned_root: Path,
        merged_root: Path,
        instrument: InstrumentConfig | str,
        leaf_names: tuple[str, ...] | None = None,
        memory_monitor: MemoryMonitor | None = None,
    ):
        self.cleaned_root = Path(cleaned_root)
        self.merged_root = Path(merged_root)
        self.memory_monitor = memory_monitor
        if isinstance(instrument, str):
            from OptionBackend.pipeline.instrument_config import get_instrument_config

            instrument = get_instrument_config(instrument)
        self.instrument = instrument
        self.leaf_names = tuple(leaf_names) if leaf_names is not None else instrument.leaf_names
        self.merged_root.mkdir(parents=True, exist_ok=True)

    def _should_skip_merge(self, leaf_name: str, date_text: str) -> bool:
        """Return True if merged output exists and is newer than all input sources."""
        output_path = self.merged_root / leaf_name / f"{date_text}.parquet"
        if not output_path.exists():
            return False
        output_mtime = output_path.stat().st_mtime

        for data_type in MARKET_SCHEMA_DIRS.values():
            source = self.cleaned_root / leaf_name / data_type / f"{date_text}.parquet"
            if source.exists() and source.stat().st_mtime > output_mtime:
                return False

        def_path = self.cleaned_root / leaf_name / "definition" / f"{date_text}.parquet"
        if def_path.exists() and def_path.stat().st_mtime > output_mtime:
            return False

        return True

    def _dtype_map(self) -> dict[str, str]:
        return self.instrument.effective_dtype_map()

    def available_market_dates(self, leaf_name: str) -> list[str]:
        date_set: set[str] = set()
        for data_type in MARKET_SCHEMA_DIRS.values():
            data_dir = self.cleaned_root / leaf_name / data_type
            if data_dir.exists():
                date_set.update(path.stem for path in data_dir.glob("*.parquet"))
        return sorted(date_set)

    def read_ohlcv(self, leaf_name: str, date_text: str) -> pd.DataFrame:
        path = self.cleaned_root / leaf_name / MARKET_SCHEMA_DIRS["ohlcv"] / f"{date_text}.parquet"
        if not path.exists():
            return pd.DataFrame(columns=["instrument_id", "datetime", "open", "high", "low", "close", "volume"])

        frame = read_parquet_subset(path, columns=list(self.instrument.merge_ohlcv_read_columns))
        keep_columns = available_columns(frame, list(self.instrument.merge_ohlcv_read_columns))
        result = frame.loc[:, keep_columns].rename(columns={"ts_event": "datetime"})
        del frame
        release_memory()
        return result

    def read_tbbo(self, leaf_name: str, date_text: str) -> pd.DataFrame:
        path = self.cleaned_root / leaf_name / MARKET_SCHEMA_DIRS["tbbo"] / f"{date_text}.parquet"
        empty_columns = [
            "instrument_id",
            "datetime",
            "bid_px",
            "ask_px",
            "bid_sz",
            "ask_sz",
            "bid_ct",
            "ask_ct",
            "mid_px",
            "spread_px",
            "trade_count",
            "last_trade_price",
            "last_trade_size_sum",
            "trade_notional_sum",
        ]
        if not path.exists():
            return pd.DataFrame(columns=empty_columns)

        frame = read_parquet_subset(path, columns=list(self.instrument.merge_tbbo_read_columns))
        keep_columns = available_columns(frame, list(self.instrument.merge_tbbo_read_columns))
        result = frame.loc[:, keep_columns].rename(
            columns={
                "ts_minute": "datetime",
                "bid_px_close": "bid_px",
                "ask_px_close": "ask_px",
                "bid_sz_last": "bid_sz",
                "ask_sz_last": "ask_sz",
                "bid_ct_last": "bid_ct",
                "ask_ct_last": "ask_ct",
                "mid_px_close": "mid_px",
                "spread_px_close": "spread_px",
                "trade_price_close": "last_trade_price",
                "trade_size_sum": "last_trade_size_sum",
            }
        )
        del frame
        release_memory()
        return result

    @staticmethod
    def fill_market_gaps(market: pd.DataFrame) -> pd.DataFrame:
        """Forward-fill price columns and zero-fill count columns after outer merge."""
        if market.empty:
            return market

        result = market.sort_values(["instrument_id", "datetime"], kind="stable").copy()
        ffill_columns = [
            col
            for col in (*MERGE_OHLC_FFILL_COLS, *MERGE_TBBO_FFILL_COLS)
            if col in result.columns
        ]
        if ffill_columns:
            result[ffill_columns] = result.groupby("instrument_id", sort=False)[ffill_columns].ffill()
        for column in MERGE_ZERO_FILL_COLS:
            if column in result.columns:
                result[column] = result[column].fillna(0)
        return result

    @staticmethod
    def fill_definition_gaps(merged: pd.DataFrame) -> pd.DataFrame:
        """Fill missing definition string fields; numeric fields stay NaN when unknown."""
        if merged.empty:
            return merged

        result = merged.copy()
        for column in DEFINITION_STRING_COLS:
            if column in result.columns:
                result[column] = result[column].fillna("").astype(str)
        return result

    @staticmethod
    def merge_market_data(
        ohlcv: pd.DataFrame,
        tbbo: pd.DataFrame,
        *,
        drop_na_market: bool = False,
        fill_na_market: bool = False,
    ) -> pd.DataFrame:
        merge_keys = ["instrument_id", "datetime"]
        if ohlcv.empty and tbbo.empty:
            return pd.DataFrame()
        if ohlcv.empty:
            market = tbbo.copy()
        elif tbbo.empty:
            market = ohlcv.copy()
        else:
            market = ohlcv.merge(tbbo, how="outer", on=merge_keys, suffixes=("_ohlcv", "_tbbo"))

        for base in ("symbol", "publisher_id"):
            left_col, right_col = f"{base}_ohlcv", f"{base}_tbbo"
            if left_col in market.columns and right_col in market.columns:
                market[base] = market[left_col].combine_first(market[right_col])
                market = market.drop(columns=[left_col, right_col])
            elif left_col in market.columns:
                market = market.rename(columns={left_col: base})
            elif right_col in market.columns:
                market = market.rename(columns={right_col: base})

        if drop_na_market:
            # Drop rows where both OHLCV side (close) and TBBO side (bid_px) are NaN —
            # those rows carry no market information at all.
            key_cols = [c for c in ("close", "bid_px") if c in market.columns]
            if key_cols:
                before = len(market)
                market = market.dropna(subset=key_cols, how="all")
                dropped = before - len(market)
                if dropped:
                    logger.debug("drop_na_market: dropped %d rows with no OHLCV or TBBO data", dropped)

        if fill_na_market:
            market = DailyMergedTableBuilder.fill_market_gaps(market)

        return market

    @staticmethod
    def coalesce_symbol_columns(merged: pd.DataFrame) -> pd.DataFrame:
        if "symbol_def" in merged.columns:
            if "symbol" in merged.columns:
                merged["symbol"] = merged["symbol"].combine_first(merged["symbol_def"])
            else:
                merged["symbol"] = merged["symbol_def"]
            merged = merged.drop(columns=["symbol_def"])
        return merged

    def enrich_option_definition_with_future(
        self,
        option_definition: pd.DataFrame,
        futures_definition: pd.DataFrame,
    ) -> pd.DataFrame:
        if option_definition.empty or "underlying_id" not in option_definition.columns:
            return option_definition
        if futures_definition.empty:
            return option_definition

        future_keep = available_columns(
            futures_definition, list(self.instrument.future_enrich_fields)
        )
        future_info = futures_definition.loc[:, future_keep].copy().rename(
            columns={
                "instrument_id": "fut_instrument_id",
                "symbol": "fut_symbol",
                "raw_symbol": "fut_raw_symbol",
                "expiration": "fut_expiration",
                "contract_multiplier": "fut_contract_multiplier",
                "min_price_increment": "fut_min_price_increment",
                "asset": "fut_asset",
                "exchange": "fut_exchange",
            }
        )
        return option_definition.merge(
            future_info,
            how="left",
            left_on="underlying_id",
            right_on="fut_instrument_id",
        )

    def build_daily_merged_file(
        self,
        leaf_name: str,
        date_text: str,
        definition_snapshot: pd.DataFrame,
        *,
        overwrite: bool = False,
        drop_na_market: bool = False,
        drop_na_definition: bool = False,
        fill_na_market: bool = False,
        fill_na_definition: bool = False,
    ) -> dict[str, object] | None:
        if not overwrite and self._should_skip_merge(leaf_name, date_text):
            return None

        context = f"{leaf_name}/{date_text}"
        track_ctx = (
            self.memory_monitor.track("Stage3", "merge_date", context)
            if self.memory_monitor is not None
            else nullcontext()
        )

        with track_ctx:
            ohlcv = self.read_ohlcv(leaf_name, date_text)
            tbbo = self.read_tbbo(leaf_name, date_text)
            market = self.merge_market_data(
                ohlcv,
                tbbo,
                drop_na_market=drop_na_market,
                fill_na_market=fill_na_market,
            )
            del ohlcv, tbbo
            release_memory()
            if market.empty:
                return None

            if not definition_snapshot.empty and "instrument_id" in definition_snapshot.columns:
                merged = market.merge(
                    definition_snapshot, how="left", on="instrument_id", suffixes=("", "_def")
                )
                merged = self.coalesce_symbol_columns(merged)
            else:
                merged = market.copy()
            del market
            release_memory()

            if drop_na_definition and "raw_symbol" in merged.columns:
                before = len(merged)
                merged = merged.dropna(subset=["raw_symbol"])
                dropped = before - len(merged)
                if dropped:
                    logger.debug(
                        "drop_na_definition: dropped %d rows with no definition match in %s",
                        dropped, context,
                    )
            elif fill_na_definition:
                merged = self.fill_definition_gaps(merged)
                if "raw_symbol" in merged.columns:
                    orphan_mask = merged["raw_symbol"].eq("")
                    orphan_count = int(merged.loc[orphan_mask, "instrument_id"].nunique())
                    if orphan_count:
                        logger.warning(
                            "[Stage3.Merge] %s: %d instrument(s) without definition match",
                            context,
                            orphan_count,
                        )

            merged["leaf_name"] = leaf_name
            merged["file_date"] = pd.Timestamp(date_text)
            merged = merged.sort_values(["datetime", "instrument_id"]).reset_index(drop=True)
            merged = downgrade_dtypes(merged, dtype_map=self._dtype_map())

            output_dir = self.merged_root / leaf_name
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = output_dir / f"{date_text}.parquet"
            merged.to_parquet(output_path, index=False)

            from OptionBackend.pipeline.quality_checks import DataQualityChecker

            DataQualityChecker.log_issues(merged, "Stage3.Merge", context)

            result = {
                "leaf_name": leaf_name,
                "file_date": date_text,
                "rows": int(len(merged)),
                "unique_instruments": int(merged["instrument_id"].nunique()),
                "output_path": str(output_path),
            }
            del merged
            release_memory()
            return result

    def build_merged_tables(
        self,
        definition_snapshot_tables: dict[str, dict[str, pd.DataFrame]],
        *,
        target_dates: set[str] | None = None,
        overwrite: bool = False,
        drop_na_market: bool = False,
        drop_na_definition: bool = False,
        fill_na_market: bool = False,
        fill_na_definition: bool = False,
    ) -> pd.DataFrame:
        build_rows: list[dict[str, object]] = []
        options_leaf = self.instrument.options_leaf
        futures_leaf = self.instrument.futures_leaf

        for leaf_name in self.leaf_names:
            market_dates = self.available_market_dates(leaf_name)
            if target_dates is not None:
                market_dates = [date_text for date_text in market_dates if date_text in target_dates]

            progress = tqdm(market_dates, desc=f"{leaf_name} merged files", unit="file")
            for date_text in progress:
                definition_snapshot = definition_snapshot_tables.get(leaf_name, {}).get(
                    date_text, pd.DataFrame()
                )
                if leaf_name == options_leaf and futures_leaf is not None:
                    definition_snapshot = self.enrich_option_definition_with_future(
                        definition_snapshot,
                        definition_snapshot_tables.get(futures_leaf, {}).get(date_text, pd.DataFrame()),
                    )

                result = self.build_daily_merged_file(
                    leaf_name, date_text, definition_snapshot,
                    overwrite=overwrite,
                    drop_na_market=drop_na_market,
                    drop_na_definition=drop_na_definition,
                    fill_na_market=fill_na_market,
                    fill_na_definition=fill_na_definition,
                )
                if result is not None:
                    build_rows.append(result)
                    progress.set_postfix(
                        rows=result["rows"],
                        instruments=result["unique_instruments"],
                        refresh=False,
                    )

        return pd.DataFrame(build_rows)

    def build_merged_tables_incremental(
        self,
        snapshot_iterators: dict[str, IncrementalDefinitionSnapshots],
        *,
        target_dates: set[str] | None = None,
        overwrite: bool = False,
        drop_na_market: bool = False,
        drop_na_definition: bool = False,
        fill_na_market: bool = False,
        fill_na_definition: bool = False,
    ) -> pd.DataFrame:
        build_rows: list[dict[str, object]] = []
        options_leaf = self.instrument.options_leaf
        futures_leaf = self.instrument.futures_leaf

        for leaf_name in self.leaf_names:
            market_dates = self.available_market_dates(leaf_name)
            if target_dates is not None:
                market_dates = [d for d in market_dates if d in target_dates]

            snapshot_iter = snapshot_iterators.get(leaf_name)
            futures_iter = snapshot_iterators.get(futures_leaf) if futures_leaf else None

            progress = tqdm(market_dates, desc=f"{leaf_name} merged files", unit="file")
            for date_text in progress:
                if snapshot_iter is not None:
                    with (
                        self.memory_monitor.track("Stage3", "definition_snapshot", f"{leaf_name}/{date_text}")
                        if self.memory_monitor is not None
                        else nullcontext()
                    ):
                        definition_snapshot = snapshot_iter.get_snapshot_for_date(date_text)
                else:
                    definition_snapshot = pd.DataFrame()

                if leaf_name == options_leaf and futures_iter is not None:
                    futures_snapshot = futures_iter.get_snapshot_for_date(date_text)
                    definition_snapshot = self.enrich_option_definition_with_future(
                        definition_snapshot, futures_snapshot
                    )

                result = self.build_daily_merged_file(
                    leaf_name, date_text, definition_snapshot,
                    overwrite=overwrite,
                    drop_na_market=drop_na_market,
                    drop_na_definition=drop_na_definition,
                    fill_na_market=fill_na_market,
                    fill_na_definition=fill_na_definition,
                )
                if result is not None:
                    build_rows.append(result)
                    progress.set_postfix(
                        rows=result["rows"],
                        instruments=result["unique_instruments"],
                        refresh=False,
                    )

        return pd.DataFrame(build_rows)
