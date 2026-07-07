from __future__ import annotations

import logging
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.gold_filter import filter_market_frame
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


class MinuteDataAligner:
    OHLCV_FFILL_COLUMNS = ("open", "high", "low", "close")
    OHLCV_ZERO_COLUMNS = ("volume",)
    OHLCV_INT_COLUMNS = ("rtype", "publisher_id", "volume")

    TBBO_FFILL_COLUMNS = (
        "trade_price_open",
        "trade_price_high",
        "trade_price_low",
        "trade_price_close",
        "bid_px_open",
        "bid_px_high",
        "bid_px_low",
        "bid_px_close",
        "ask_px_open",
        "ask_px_high",
        "ask_px_low",
        "ask_px_close",
        "bid_sz_last",
        "ask_sz_last",
        "bid_ct_last",
        "ask_ct_last",
        "mid_px_open",
        "mid_px_high",
        "mid_px_low",
        "mid_px_close",
        "spread_px_open",
        "spread_px_high",
        "spread_px_low",
        "spread_px_close",
    )
    TBBO_ZERO_COLUMNS = (
        "trade_count",
        "trade_size_sum",
        "trade_size_max",
        "trade_notional_sum",
        "sell_aggressor_count",
        "buy_aggressor_count",
        "unknown_aggressor_count",
    )
    TBBO_INT_COLUMNS = (
        "publisher_id",
        "sequence_first",
        "sequence_last",
        "trade_count",
        "trade_size_sum",
        "trade_size_max",
        "bid_sz_last",
        "ask_sz_last",
        "bid_ct_last",
        "ask_ct_last",
        "sell_aggressor_count",
        "buy_aggressor_count",
        "unknown_aggressor_count",
    )
    STATIC_COLUMNS = (
        "symbol",
        "publisher_id",
        "leaf_name",
        "file_date",
        "rtype",
        "source_file",
        "source_job_id",
        "source_schema",
    )

    def __init__(
        self,
        *,
        cleaned_root: Path,
        instrument: InstrumentConfig | str,
        leaf_names: tuple[str, ...] | None = None,
        memory_monitor: MemoryMonitor | None = None,
    ):
        self.cleaned_root = Path(cleaned_root)
        if isinstance(instrument, str):
            from OptionBackend.pipeline.instrument_config import get_instrument_config

            instrument = get_instrument_config(instrument)
        self.instrument = instrument
        self.leaf_names = leaf_names if leaf_names is not None else instrument.leaf_names
        self.source_schemas = instrument.source_schemas_for_align
        self.aligned_schema_dirs = dict(instrument.aligned_schema_dirs)
        self.memory_monitor = memory_monitor

    def _dtype_map(self) -> dict[str, str]:
        return self.instrument.effective_dtype_map()

    def describe_fill_scheme(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "schema": "ohlcv-1m",
                    "fill_type": "ffill",
                    "columns": ", ".join(self.OHLCV_FFILL_COLUMNS),
                    "note": "分钟价格栏位沿 instrument_id 前向填充",
                },
                {
                    "schema": "tbbo_1m",
                    "fill_type": "ffill",
                    "columns": ", ".join(self.TBBO_FFILL_COLUMNS),
                    "note": "报价快照与分钟成交价类字段沿 instrument_id 前向填充",
                },
            ]
        )

    def source_path(self, leaf_name: str, schema_name: str, file_date: str) -> Path:
        return self.cleaned_root / leaf_name / schema_name / f"{file_date}.parquet"

    def definition_path(self, leaf_name: str, file_date: str) -> Path:
        return self.cleaned_root / leaf_name / "definition" / f"{file_date}.parquet"

    def load_definition_instrument_ids(self, leaf_name: str, file_date: str) -> pd.Index | None:
        """Load gold-filtered instrument whitelist for a date."""
        path = self.definition_path(leaf_name, file_date)
        if not path.exists():
            return None
        frame = read_parquet_subset(path, columns=["instrument_id"])
        if frame.empty or "instrument_id" not in frame.columns:
            return pd.Index([])
        ids = pd.to_numeric(frame["instrument_id"], errors="coerce").dropna().astype("Int64").unique()
        return pd.Index(ids)

    def output_path(self, leaf_name: str, schema_name: str, file_date: str) -> Path:
        output_dir = self.cleaned_root / leaf_name / self.aligned_schema_dirs[schema_name]
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir / f"{file_date}.parquet"

    def output_has_required_columns(self, output_path: Path, schema_name: str) -> bool:
        required_columns = {"instrument_id", "datetime"}
        if schema_name == "ohlcv-1m":
            required_columns.update({"open", "high", "low", "close", "volume"})
        else:
            required_columns.update({"bid_px_close", "ask_px_close", "mid_px_close", "trade_count"})
        return parquet_has_columns(output_path, required_columns)

    def should_rebuild_output(
        self, leaf_name: str, schema_name: str, file_date: str, output_path: Path
    ) -> bool:
        if not output_path.exists():
            return True

        source_path = self.source_path(leaf_name, schema_name, file_date)
        if source_path.exists() and source_path.stat().st_mtime > output_path.stat().st_mtime:
            return True

        definition_path = self.definition_path(leaf_name, file_date)
        if definition_path.exists() and definition_path.stat().st_mtime > output_path.stat().st_mtime:
            return True

        return not self.output_has_required_columns(output_path, schema_name)

    def available_dates(self, leaf_name: str) -> list[str]:
        date_set: set[str] = set()
        for schema_name in self.source_schemas:
            schema_dir = self.cleaned_root / leaf_name / schema_name
            if schema_dir.exists():
                date_set.update(path.stem for path in schema_dir.glob("*.parquet"))
        return sorted(date_set)

    def _read_columns_for_schema(self, schema_name: str) -> list[str]:
        if schema_name == "ohlcv-1m":
            return list(self.instrument.ohlcv_read_columns)
        return list(self.instrument.tbbo_1m_read_columns)

    def read_schema(self, leaf_name: str, schema_name: str, file_date: str) -> pd.DataFrame:
        path = self.source_path(leaf_name, schema_name, file_date)
        if not path.exists():
            return pd.DataFrame(columns=["instrument_id", "datetime"])

        read_cols = self._read_columns_for_schema(schema_name)
        frame = read_parquet_subset(path, columns=read_cols).copy()
        if "datetime" not in frame.columns:
            if "ts_event" in frame.columns:
                frame = frame.rename(columns={"ts_event": "datetime"})
            elif "ts_minute" in frame.columns:
                frame = frame.rename(columns={"ts_minute": "datetime"})
        else:
            drop_cols = [c for c in ("ts_event", "ts_minute") if c in frame.columns]
            if drop_cols:
                frame = frame.drop(columns=drop_cols)
        if "datetime" not in frame.columns or "instrument_id" not in frame.columns:
            return pd.DataFrame(columns=["instrument_id", "datetime"])

        frame["datetime"] = pd.to_datetime(frame["datetime"], utc=True)
        frame["instrument_id"] = pd.to_numeric(frame["instrument_id"], errors="coerce").astype("Int64")
        frame = frame.dropna(subset=["instrument_id", "datetime"])
        frame = frame.sort_values(["instrument_id", "datetime"], kind="stable")
        frame = frame.drop_duplicates(subset=["instrument_id", "datetime"], keep="last")
        return frame.reset_index(drop=True)

    def build_static_lookup(self, frames: list[pd.DataFrame]) -> pd.DataFrame:
        available_frames = [frame for frame in frames if not frame.empty]
        if not available_frames:
            return pd.DataFrame(columns=["instrument_id", *self.STATIC_COLUMNS])

        static_parts: list[pd.DataFrame] = []
        for frame in available_frames:
            static_columns = [column for column in self.STATIC_COLUMNS if column in frame.columns]
            if not static_columns:
                continue
            part = (
                frame.loc[:, ["instrument_id", *static_columns]]
                .sort_values("instrument_id", kind="stable")
                .groupby("instrument_id", as_index=False, sort=False)
                .last()
            )
            static_parts.append(part)

        if not static_parts:
            return pd.DataFrame(columns=["instrument_id", *self.STATIC_COLUMNS])

        static_lookup = pd.concat(static_parts, ignore_index=True, sort=False)
        static_lookup = (
            static_lookup.sort_values("instrument_id", kind="stable")
            .groupby("instrument_id", as_index=False, sort=False)
            .last()
        )
        return static_lookup

    def build_daily_datetime_index(self, ohlcv: pd.DataFrame, tbbo: pd.DataFrame) -> pd.DatetimeIndex:
        datetime_arrays = [
            frame["datetime"]
            for frame in (ohlcv, tbbo)
            if not frame.empty and "datetime" in frame.columns
        ]
        if not datetime_arrays:
            return pd.DatetimeIndex([])

        datetime_index = pd.Index(datetime_arrays[0]).unique()
        for series in datetime_arrays[1:]:
            datetime_index = datetime_index.union(pd.Index(series).unique())
        return datetime_index.sort_values()

    def build_daily_grid(self, ohlcv: pd.DataFrame, tbbo: pd.DataFrame) -> pd.MultiIndex:
        all_datetimes = self.build_daily_datetime_index(ohlcv, tbbo)
        instrument_arrays = [
            frame["instrument_id"]
            for frame in (ohlcv, tbbo)
            if not frame.empty and "instrument_id" in frame.columns
        ]
        if all_datetimes.empty or not instrument_arrays:
            return pd.MultiIndex.from_arrays([[], []], names=["instrument_id", "datetime"])

        instrument_index = pd.Index(instrument_arrays[0]).unique()
        for series in instrument_arrays[1:]:
            instrument_index = instrument_index.union(pd.Index(series).unique())
        instrument_index = pd.CategoricalIndex(instrument_index.sort_values())

        return pd.MultiIndex.from_product(
            [instrument_index, all_datetimes], names=["instrument_id", "datetime"]
        )

    def align_schema_frame(
        self,
        frame: pd.DataFrame,
        *,
        schema_name: str,
        grid: pd.MultiIndex,
        static_lookup: pd.DataFrame,
        leaf_name: str,
        file_date: str,
    ) -> pd.DataFrame:
        if grid.empty:
            return pd.DataFrame(columns=["instrument_id", "datetime"])

        static_columns = [column for column in self.STATIC_COLUMNS if column in frame.columns]
        payload = frame.drop(columns=static_columns, errors="ignore")
        aligned = payload.set_index(["instrument_id", "datetime"]).reindex(grid).reset_index()

        if not static_lookup.empty:
            aligned = aligned.merge(static_lookup, on="instrument_id", how="left")

        aligned["leaf_name"] = leaf_name
        aligned["file_date"] = file_date
        aligned["source_schema"] = schema_name

        if schema_name == "ohlcv-1m":
            ffill_columns = [column for column in self.OHLCV_FFILL_COLUMNS if column in aligned.columns]
            zero_columns = [column for column in self.OHLCV_ZERO_COLUMNS if column in aligned.columns]
            int_columns = [column for column in self.OHLCV_INT_COLUMNS if column in aligned.columns]
        else:
            ffill_columns = [column for column in self.TBBO_FFILL_COLUMNS if column in aligned.columns]
            zero_columns = [column for column in self.TBBO_ZERO_COLUMNS if column in aligned.columns]
            int_columns = [column for column in self.TBBO_INT_COLUMNS if column in aligned.columns]

        if ffill_columns:
            aligned[ffill_columns] = aligned.groupby("instrument_id", sort=False)[ffill_columns].ffill()
        for column in zero_columns:
            aligned[column] = aligned[column].fillna(0)
        for column in int_columns:
            aligned[column] = pd.to_numeric(aligned[column], errors="coerce").astype("Int64")

        aligned = downgrade_dtypes(aligned, dtype_map=self._dtype_map())

        ordered_columns = [
            "instrument_id",
            "datetime",
            *[column for column in self.STATIC_COLUMNS if column in aligned.columns],
        ]
        remaining_columns = [column for column in aligned.columns if column not in ordered_columns]
        return (
            aligned.loc[:, ordered_columns + remaining_columns]
            .sort_values(["datetime", "instrument_id"], kind="stable")
            .reset_index(drop=True)
        )

    def align_schema_frame_chunked(
        self,
        frame: pd.DataFrame,
        *,
        schema_name: str,
        all_datetimes: pd.DatetimeIndex,
        static_lookup: pd.DataFrame,
        leaf_name: str,
        file_date: str,
        chunk_size: int | None = None,
    ) -> pd.DataFrame:
        if frame.empty or all_datetimes.empty:
            return pd.DataFrame(columns=["instrument_id", "datetime"])

        chunk_size = chunk_size or self.instrument.align_chunk_size_resolved()
        instruments = sorted(frame["instrument_id"].unique())
        chunks: list[pd.DataFrame] = []

        for index in range(0, len(instruments), chunk_size):
            batch = instruments[index : index + chunk_size]
            batch_grid = pd.MultiIndex.from_product(
                [pd.CategoricalIndex(batch), all_datetimes],
                names=["instrument_id", "datetime"],
            )
            batch_frame = frame[frame["instrument_id"].isin(batch)]
            aligned = self.align_schema_frame(
                batch_frame,
                schema_name=schema_name,
                grid=batch_grid,
                static_lookup=static_lookup,
                leaf_name=leaf_name,
                file_date=file_date,
            )
            chunks.append(aligned)
            del batch_grid, batch_frame, aligned
            release_memory()

        if not chunks:
            return pd.DataFrame(columns=["instrument_id", "datetime"])
        if len(chunks) == 1:
            return chunks[0]
        result = pd.concat(chunks, ignore_index=True)
        del chunks
        release_memory()
        return result

    def build_aligned_data(
        self,
        *,
        overwrite: bool = False,
        limit_dates: int | None = None,
        target_dates: set[str] | None = None,
        filter_by_definition: bool = True,
    ) -> pd.DataFrame:
        records: list[dict[str, object]] = []
        for leaf_name in self.leaf_names:
            file_dates = self.available_dates(leaf_name)
            if target_dates is not None:
                file_dates = [file_date for file_date in file_dates if file_date in target_dates]
            if limit_dates is not None:
                file_dates = file_dates[:limit_dates]

            progress = tqdm(file_dates, desc=f"Align 1m data {leaf_name}", unit="date")
            for file_date in progress:
                ohlcv_path = self.output_path(leaf_name, "ohlcv-1m", file_date)
                tbbo_path = self.output_path(leaf_name, "tbbo_1m", file_date)
                context = f"{leaf_name}/{file_date}"

                if (
                    not overwrite
                    and not self.should_rebuild_output(leaf_name, "ohlcv-1m", file_date, ohlcv_path)
                    and not self.should_rebuild_output(leaf_name, "tbbo_1m", file_date, tbbo_path)
                ):
                    records.append(
                        {
                            "leaf_name": leaf_name,
                            "file_date": file_date,
                            "aligned_keys": None,
                            "instrument_count": None,
                            "ohlcv_rows": None,
                            "tbbo_rows": None,
                            "skipped": True,
                        }
                    )
                    continue

                track_ctx = (
                    self.memory_monitor.track("Stage2", "align_date", context)
                    if self.memory_monitor is not None
                    else nullcontext()
                )
                with track_ctx:
                    ohlcv = self.read_schema(leaf_name, "ohlcv-1m", file_date)
                    tbbo = self.read_schema(leaf_name, "tbbo_1m", file_date)

                    if filter_by_definition:
                        selected_ids = self.load_definition_instrument_ids(leaf_name, file_date)
                        if selected_ids is not None:
                            before_ohlcv = len(ohlcv)
                            before_tbbo = len(tbbo)
                            ohlcv = filter_market_frame(ohlcv, selected_ids)
                            tbbo = filter_market_frame(tbbo, selected_ids)
                            if before_ohlcv or before_tbbo:
                                logger.debug(
                                    "%s: definition filter before align "
                                    "instruments=%d ohlcv %d->%d tbbo %d->%d",
                                    context,
                                    len(selected_ids),
                                    before_ohlcv,
                                    len(ohlcv),
                                    before_tbbo,
                                    len(tbbo),
                                )

                    all_datetimes = self.build_daily_datetime_index(ohlcv, tbbo)

                    if all_datetimes.empty:
                        records.append(
                            {
                                "leaf_name": leaf_name,
                                "file_date": file_date,
                                "aligned_keys": 0,
                                "instrument_count": 0,
                                "ohlcv_rows": 0,
                                "tbbo_rows": 0,
                                "skipped": False,
                            }
                        )
                        continue

                    static_lookup = self.build_static_lookup([ohlcv, tbbo])
                    aligned_ohlcv = self.align_schema_frame_chunked(
                        ohlcv,
                        schema_name="ohlcv-1m",
                        all_datetimes=all_datetimes,
                        static_lookup=static_lookup,
                        leaf_name=leaf_name,
                        file_date=file_date,
                    )
                    aligned_tbbo = self.align_schema_frame_chunked(
                        tbbo,
                        schema_name="tbbo_1m",
                        all_datetimes=all_datetimes,
                        static_lookup=static_lookup,
                        leaf_name=leaf_name,
                        file_date=file_date,
                    )

                    aligned_ohlcv.to_parquet(ohlcv_path, index=False)
                    aligned_tbbo.to_parquet(tbbo_path, index=False)
                    DataQualityChecker.log_issues(aligned_ohlcv, "Stage2.Align", f"{context}/ohlcv")
                    DataQualityChecker.log_issues(aligned_tbbo, "Stage2.Align", f"{context}/tbbo")

                    instrument_count = int(
                        pd.Index(ohlcv["instrument_id"].unique())
                        .union(pd.Index(tbbo["instrument_id"].unique()))
                        .nunique()
                    )
                    aligned_keys = int(len(all_datetimes))
                    ohlcv_rows = int(len(aligned_ohlcv))
                    tbbo_rows = int(len(aligned_tbbo))

                    del ohlcv, tbbo, aligned_ohlcv, aligned_tbbo, static_lookup, all_datetimes
                    release_memory()

                records.append(
                    {
                        "leaf_name": leaf_name,
                        "file_date": file_date,
                        "aligned_keys": aligned_keys,
                        "instrument_count": instrument_count,
                        "ohlcv_rows": ohlcv_rows,
                        "tbbo_rows": tbbo_rows,
                        "skipped": False,
                    }
                )
                progress.set_postfix(
                    keys=records[-1]["aligned_keys"],
                    instruments=records[-1]["instrument_count"],
                    refresh=False,
                )

            progress.close()

        return pd.DataFrame(records)
