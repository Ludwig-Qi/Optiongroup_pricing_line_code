from __future__ import annotations

import gc
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from IVGreeksCommodity import calc_iv_and_greeks_from_mid


@dataclass(slots=True)
class MarketDataConfig:
    opt_path: Path
    fut_path: Path
    load_start_date: pd.Timestamp
    strike_price_low: float
    strike_price_high: float
    monthly_option_asset: str
    option_columns: list[str]
    future_columns: list[str]
    future_rename_map: dict[str, str]


@dataclass(slots=True)
class MarketLoadResult:
    opt: pd.DataFrame
    fut: pd.DataFrame
    opt_all: pd.DataFrame
    opt_monthly: pd.DataFrame
    opt_source_rows: int
    opt_kept_rows: int
    fut_source_rows: int
    fut_kept_rows: int
    option_summary: pd.DataFrame
    future_summary: pd.DataFrame


@dataclass(slots=True)
class ForwardFillResult:
    opt: pd.DataFrame
    fut: pd.DataFrame
    opt_all: pd.DataFrame


@dataclass(slots=True)
class UnderlyingMergeResult:
    opt_monthly_with_und: pd.DataFrame
    opt_df: pd.DataFrame
    rows_before_dropna: int
    rows_after_dropna: int
    matched_rows: int
    unmatched_rows: int


@dataclass(slots=True)
class IVSurfaceConfig:
    analysis_start: pd.Timestamp
    risk_free_rate: float
    target_deltas: list[float]
    target_dte_days: list[int]


@dataclass(slots=True)
class IVSurfaceResult:
    opt_iv_df: pd.DataFrame
    delta_iv_surface: pd.DataFrame
    interp_iv_surface: pd.DataFrame
    analysis_dates: list[pd.Timestamp]


class GoldMarketDataLoader:
    def __init__(self, config: MarketDataConfig):
        self.config = config

    @staticmethod
    def as_string(series: pd.Series) -> pd.Series:
        return series.astype("string").fillna("")

    def collect_parquet_files(self, base_path: Path) -> list[Path]:
        parquet_files: list[Path] = []
        for path in sorted(base_path.glob("*.parquet")):
            try:
                file_date = pd.Timestamp(path.stem)
            except ValueError:
                continue
            if file_date >= self.config.load_start_date:
                parquet_files.append(path)

        if not parquet_files:
            raise FileNotFoundError(
                f"No parquet files found under {base_path} on or after {self.config.load_start_date.date()}"
            )

        return parquet_files

    def filter_gold_options(self, df: pd.DataFrame) -> pd.DataFrame:
        strike_price = pd.to_numeric(df["strike_price"], errors="coerce")
        gold_mask = (
            self.as_string(df["fut_asset"]).eq("GC")
            | self.as_string(df["underlying"]).str.startswith("GC")
            | self.as_string(df["raw_symbol"]).str.startswith("OG")
        )
        strike_mask = strike_price.between(
            self.config.strike_price_low,
            self.config.strike_price_high,
            inclusive="both",
        )
        filtered = df.loc[gold_mask & strike_mask].copy()
        filtered["strike_price"] = strike_price.loc[gold_mask & strike_mask]
        return filtered

    def filter_gold_futures(self, df: pd.DataFrame) -> pd.DataFrame:
        mask = (
            self.as_string(df["und_asset"]).eq("GC")
            | self.as_string(df["und_raw_symbol"]).str.startswith("GC")
        )
        return df.loc[mask].copy()

    def load_daily_filtered_frames(
        self,
        *,
        base_path: Path,
        columns: list[str],
        name: str,
        filter_fn,
        rename_map: dict[str, str] | None = None,
    ) -> tuple[pd.DataFrame, int, int]:
        parquet_files = self.collect_parquet_files(base_path)
        frames: list[pd.DataFrame] = []
        source_rows = 0
        kept_rows = 0

        for path in parquet_files:
            daily_df = pd.read_parquet(path, columns=columns)
            source_rows += len(daily_df)

            if rename_map:
                daily_df = daily_df.rename(columns=rename_map)

            daily_df = filter_fn(daily_df)
            kept_rows += len(daily_df)
            if not daily_df.empty:
                frames.append(daily_df)

        if not frames:
            raise FileNotFoundError(
                f"No filtered rows were produced under {base_path} on or after {self.config.load_start_date.date()}"
            )

        result = pd.concat(frames, ignore_index=True, sort=False)
        memory_gb = result.memory_usage(deep=True).sum() / 1024 ** 3
        print(
            f"{name}: files={len(parquet_files)}, source_rows={source_rows:,}, "
            f"kept_rows={kept_rows:,}, memory_gb={memory_gb:.3f}"
        )
        return result, source_rows, kept_rows

    @staticmethod
    def summarize_unique_values(df: pd.DataFrame, name: str, columns: list[str]) -> pd.DataFrame:
        summary_rows: list[dict[str, object]] = []
        for column in columns:
            if column not in df.columns:
                summary_rows.append({"dataset": name, "column": column, "unique_count": None})
                print(f"{name}: column {column} not found")
                continue

            non_null_values = df[column].dropna()
            unique_values = sorted(non_null_values.astype(str).unique().tolist())
            summary_rows.append(
                {
                    "dataset": name,
                    "column": column,
                    "unique_count": len(unique_values),
                }
            )
            print(f"{name} - {column} unique_count = {len(unique_values)}")
            print(unique_values)
            print()

        return pd.DataFrame(summary_rows)

    def load(self) -> MarketLoadResult:
        opt, opt_source_rows, opt_kept_rows = self.load_daily_filtered_frames(
            base_path=self.config.opt_path,
            columns=self.config.option_columns,
            name="opt",
            filter_fn=self.filter_gold_options,
        )
        fut, fut_source_rows, fut_kept_rows = self.load_daily_filtered_frames(
            base_path=self.config.fut_path,
            columns=self.config.future_columns,
            name="fut",
            filter_fn=self.filter_gold_futures,
            rename_map=self.config.future_rename_map,
        )

        opt_all = opt.copy()
        monthly_option_mask = opt["asset"].fillna("").astype(str).eq(self.config.monthly_option_asset)
        opt_monthly = opt.loc[monthly_option_mask].copy()

        return MarketLoadResult(
            opt=opt,
            fut=fut,
            opt_all=opt_all,
            opt_monthly=opt_monthly,
            opt_source_rows=opt_source_rows,
            opt_kept_rows=opt_kept_rows,
            fut_source_rows=fut_source_rows,
            fut_kept_rows=fut_kept_rows,
            option_summary=self.summarize_unique_values(opt, "gold_opt", ["asset", "underlying", "raw_symbol"]),
            future_summary=self.summarize_unique_values(fut, "fut", ["und_asset", "und_symbol", "und_raw_symbol"]),
        )


class PriceForwardFillProcessor:
    def __init__(
        self,
        *,
        option_group_column: str = "raw_symbol",
        future_group_column: str = "und_raw_symbol",
        option_columns: list[str] | None = None,
        future_columns: list[str] | None = None,
    ):
        self.option_group_column = option_group_column
        self.future_group_column = future_group_column
        self.option_columns = option_columns or ["open", "high", "low", "close", "bid_px", "ask_px"]
        self.future_columns = future_columns or [
            "und_open",
            "und_high",
            "und_low",
            "und_close",
            "und_bid_px",
            "und_ask_px",
            "und_mid_px",
            "und_spread_px",
        ]

    @staticmethod
    def ffill_price_columns_by_symbol(
        df: pd.DataFrame,
        *,
        name: str,
        group_column: str,
        columns: list[str],
        datetime_column: str = "datetime",
    ) -> pd.DataFrame:
        available_columns = [column for column in columns if column in df.columns]
        if not available_columns:
            print(f"{name}: no price columns available for ffill")
            return df.copy()

        if group_column not in df.columns or datetime_column not in df.columns:
            print(f"{name}: missing {group_column} or {datetime_column}, skip ffill")
            return df.copy()

        result = df.copy()
        result[datetime_column] = pd.to_datetime(result[datetime_column], utc=True, errors="coerce")
        result = result.sort_values([group_column, datetime_column]).reset_index(drop=True)

        missing_before = int(result[available_columns].isna().sum().sum())
        result[available_columns] = result.groupby(group_column, sort=False)[available_columns].ffill()
        missing_after = int(result[available_columns].isna().sum().sum())

        print(
            f"{name}: group_column={group_column}, ffill_columns={available_columns}, "
            f"missing_before={missing_before:,}, missing_after={missing_after:,}"
        )

        return result

    def process(self, opt: pd.DataFrame, fut: pd.DataFrame) -> ForwardFillResult:
        filled_opt = self.ffill_price_columns_by_symbol(
            opt,
            name="opt",
            group_column=self.option_group_column,
            columns=self.option_columns,
        )
        filled_fut = self.ffill_price_columns_by_symbol(
            fut,
            name="fut",
            group_column=self.future_group_column,
            columns=self.future_columns,
        )
        return ForwardFillResult(opt=filled_opt, fut=filled_fut, opt_all=filled_opt.copy())


class MonthlyOptionUnderlyingJoiner:
    def __init__(self, required_price_columns: list[str] | None = None):
        self.required_price_columns = required_price_columns or [
            "open",
            "high",
            "low",
            "close",
            "bid_px",
            "ask_px",
            "und_open",
            "und_high",
            "und_low",
            "und_close",
            "und_bid_px",
            "und_ask_px",
        ]

    def build(self, opt_monthly: pd.DataFrame, fut: pd.DataFrame) -> UnderlyingMergeResult:
        opt_monthly_with_und = opt_monthly.merge(
            fut,
            left_on=["underlying", "datetime"],
            right_on=["und_raw_symbol", "datetime"],
            how="left",
        )

        rows_before_dropna = len(opt_monthly_with_und)
        available_required_columns = [
            column for column in self.required_price_columns if column in opt_monthly_with_und.columns
        ]
        opt_monthly_with_und = opt_monthly_with_und.dropna(subset=available_required_columns).copy()
        rows_after_dropna = len(opt_monthly_with_und)

        opt_df = opt_monthly_with_und[
            [
                "datetime",
                "raw_symbol",
                "underlying",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "instrument_class",
                "strike_price",
                "expiration",
                "bid_px",
                "ask_px",
                "und_raw_symbol",
                "und_close",
                "und_volume",
            ]
        ].copy()

        matched_rows = int(opt_monthly_with_und["und_close"].notna().sum()) if "und_close" in opt_monthly_with_und.columns else 0
        unmatched_rows = int(opt_monthly_with_und["und_close"].isna().sum()) if "und_close" in opt_monthly_with_und.columns else 0

        return UnderlyingMergeResult(
            opt_monthly_with_und=opt_monthly_with_und,
            opt_df=opt_df,
            rows_before_dropna=rows_before_dropna,
            rows_after_dropna=rows_after_dropna,
            matched_rows=matched_rows,
            unmatched_rows=unmatched_rows,
        )


class IVSurfaceCalculator:
    def __init__(self, config: IVSurfaceConfig):
        self.config = config
        self.delta_iv_columns = [f"iv_delta_{int(target * 100):02d}" for target in config.target_deltas]

    @staticmethod
    def filter_expirations(opt_df: pd.DataFrame, max_expirations: int) -> tuple[pd.DataFrame, list[pd.Timestamp]]:
        filtered = opt_df.copy()
        filtered["expiration"] = pd.to_datetime(filtered["expiration"], utc=True, errors="coerce")
        selected_expirations = sorted(filtered["expiration"].dropna().unique().tolist())[1 : max_expirations + 1]
        filtered = filtered.loc[filtered["expiration"].isin(selected_expirations)].copy()
        return filtered, selected_expirations

    @staticmethod
    def linear_interp_with_extrapolation(x_values: np.ndarray, y_values: np.ndarray, target: float) -> float:
        if len(x_values) < 2:
            return np.nan

        if target <= x_values[0]:
            x0, x1 = x_values[0], x_values[1]
            y0, y1 = y_values[0], y_values[1]
        elif target >= x_values[-1]:
            x0, x1 = x_values[-2], x_values[-1]
            y0, y1 = y_values[-2], y_values[-1]
        else:
            return float(np.interp(target, x_values, y_values))

        if x1 == x0:
            return float(y0)

        weight = (target - x0) / (x1 - x0)
        return float(y0 + weight * (y1 - y0))

    def prepare_option_frame(self, df: pd.DataFrame) -> pd.DataFrame:
        work_df = df.copy()
        work_df["datetime"] = pd.to_datetime(work_df["datetime"], utc=True)
        work_df["expiration"] = pd.to_datetime(work_df["expiration"], utc=True)
        work_df = work_df.loc[work_df["datetime"].ge(self.config.analysis_start)].copy()

        for column in ["close", "strike_price", "bid_px", "ask_px", "und_close", "und_volume"]:
            if column in work_df.columns:
                work_df[column] = pd.to_numeric(work_df[column], errors="coerce")
            else:
                work_df[column] = np.nan

        quoted_mid = (work_df["bid_px"] + work_df["ask_px"]) / 2.0
        work_df["mid_price"] = quoted_mid.where(
            work_df["bid_px"].notna() & work_df["ask_px"].notna(),
            work_df["close"],
        )
        work_df["dte_days"] = (work_df["expiration"] - work_df["datetime"]).dt.total_seconds() / (24.0 * 3600.0)
        work_df["dte_years"] = work_df["dte_days"] / 365.0
        work_df["option_type"] = work_df["instrument_class"].map({"C": "call", "P": "put"})
        work_df["analysis_date"] = work_df["datetime"].dt.normalize()

        for column in ["iv", "delta", "gamma", "vega", "theta", "surface_delta", "abs_delta"]:
            work_df[column] = np.nan

        return work_df

    def compute_greeks_in_place(self, work_df: pd.DataFrame, row_index: pd.Index) -> None:
        day_rows = work_df.loc[row_index]
        valid_mask = (
            day_rows["mid_price"].gt(0)
            & day_rows["und_close"].gt(0)
            & day_rows["strike_price"].gt(0)
            & day_rows["dte_years"].gt(0)
            & day_rows["option_type"].notna()
        )
        valid_rows = day_rows.loc[valid_mask]

        for idx, row in valid_rows.iterrows():
            result = calc_iv_and_greeks_from_mid(
                F=float(row.und_close),
                K=float(row.strike_price),
                T=float(row.dte_years),
                r=float(self.config.risk_free_rate),
                mid_price=float(row.mid_price),
                option_type=str(row.option_type),
            )
            if result["iv"] is None:
                continue

            delta_value = float(result["delta"])
            surface_delta = delta_value if str(row.option_type) == "call" else 1.0 + delta_value
            work_df.at[idx, "iv"] = float(result["iv"])
            work_df.at[idx, "delta"] = delta_value
            work_df.at[idx, "gamma"] = float(result["gamma"])
            work_df.at[idx, "vega"] = float(result["vega"])
            work_df.at[idx, "theta"] = float(result["theta"])
            work_df.at[idx, "surface_delta"] = surface_delta
            work_df.at[idx, "abs_delta"] = abs(surface_delta)

    def build_delta_surface(self, work_df: pd.DataFrame) -> pd.DataFrame:
        surface_rows: list[dict[str, object]] = []
        grouped = work_df.groupby(["datetime", "expiration"], sort=True)

        for (dt_value, exp_value), group in grouped:
            valid_group = group.dropna(subset=["iv", "surface_delta", "dte_days"])
            row: dict[str, object] = {
                "datetime": dt_value,
                "expiration": exp_value,
                "dte_days": float(valid_group["dte_days"].median()) if not valid_group.empty else np.nan,
                "quote_count": int(len(group)),
                "iv_point_count": int(len(valid_group)),
            }

            if not valid_group.empty:
                valid_group = valid_group.sort_values("surface_delta")
                x_values = valid_group["surface_delta"].to_numpy(dtype=float)
                y_values = valid_group["iv"].to_numpy(dtype=float)
                dedup = pd.DataFrame({"x": x_values, "y": y_values}).groupby("x", as_index=False)["y"].mean()
                x_values = dedup["x"].to_numpy(dtype=float)
                y_values = dedup["y"].to_numpy(dtype=float)
                for target_delta, column in zip(self.config.target_deltas, self.delta_iv_columns):
                    row[column] = self.linear_interp_with_extrapolation(x_values, y_values, float(target_delta))
            else:
                for column in self.delta_iv_columns:
                    row[column] = np.nan

            surface_rows.append(row)

        if not surface_rows:
            return pd.DataFrame(columns=["datetime", "expiration", "dte_days", "quote_count", "iv_point_count", *self.delta_iv_columns])

        return pd.DataFrame(surface_rows).sort_values(["datetime", "expiration"]).reset_index(drop=True)

    def build_interp_surface(self, delta_surface: pd.DataFrame) -> pd.DataFrame:
        if delta_surface.empty:
            return pd.DataFrame(columns=["datetime", "target_dte_days", *self.delta_iv_columns])

        interp_rows: list[dict[str, object]] = []
        for dt_value, group in delta_surface.groupby("datetime", sort=True):
            valid_group = group.dropna(subset=["dte_days"]).sort_values("dte_days")
            if len(valid_group) < 2:
                continue

            x_values = valid_group["dte_days"].to_numpy(dtype=float)
            for target_dte in self.config.target_dte_days:
                row: dict[str, object] = {
                    "datetime": dt_value,
                    "target_dte_days": int(target_dte),
                }
                for column in self.delta_iv_columns:
                    valid_column_group = valid_group.dropna(subset=[column])
                    if len(valid_column_group) < 2:
                        row[column] = np.nan
                        continue
                    row[column] = self.linear_interp_with_extrapolation(
                        valid_column_group["dte_days"].to_numpy(dtype=float),
                        valid_column_group[column].to_numpy(dtype=float),
                        float(target_dte),
                    )
                interp_rows.append(row)

        if not interp_rows:
            return pd.DataFrame(columns=["datetime", "target_dte_days", *self.delta_iv_columns])

        return pd.DataFrame(interp_rows).sort_values(["datetime", "target_dte_days"]).reset_index(drop=True)

    def compute(self, opt_df: pd.DataFrame) -> IVSurfaceResult:
        work_df = self.prepare_option_frame(opt_df)
        analysis_dates = sorted(work_df["analysis_date"].dropna().unique().tolist())

        for analysis_date in analysis_dates:
            row_index = work_df.index[work_df["analysis_date"].eq(analysis_date)]
            if len(row_index) == 0:
                continue
            self.compute_greeks_in_place(work_df, row_index)
            gc.collect()

        delta_iv_surface = self.build_delta_surface(work_df)
        interp_iv_surface = self.build_interp_surface(delta_iv_surface)

        if delta_iv_surface.empty:
            delta_iv_surface = pd.DataFrame(
                columns=["datetime", "expiration", "dte_days", "quote_count", "iv_point_count", *self.delta_iv_columns]
            )
        if interp_iv_surface.empty:
            interp_iv_surface = pd.DataFrame(columns=["datetime", "target_dte_days", *self.delta_iv_columns])

        return IVSurfaceResult(
            opt_iv_df=work_df,
            delta_iv_surface=delta_iv_surface,
            interp_iv_surface=interp_iv_surface,
            analysis_dates=analysis_dates,
        )
