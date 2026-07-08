from __future__ import annotations

from pathlib import Path
from typing import Any, List

import pandas as pd

from .contracts import (
    InstrumentBar,
    MarketSnapshot,
    OptionChainSnapshot,
    OptionQuote,
)


class MergedDataStore:
    def __init__(self, futures_df: pd.DataFrame, options_df: pd.DataFrame):
        self.futures_df = futures_df.copy()
        self.options_df = options_df.copy()

    def trading_calendar(self) -> List[Any]:
        futures_ts = set(self.futures_df["datetime"].dropna().unique().tolist())
        options_ts = set(self.options_df["datetime"].dropna().unique().tolist())
        return sorted(futures_ts | options_ts)

    def get_market_snapshot(self, ts: Any) -> MarketSnapshot:
        fut_rows = self.futures_df[self.futures_df["datetime"] == ts]
        opt_rows = self.options_df[self.options_df["datetime"] == ts]

        futures_bars = {}
        for row in fut_rows.itertuples(index=False):
            instrument_id = int(getattr(row, "instrument_id"))
            futures_bars[instrument_id] = InstrumentBar(
                instrument_id=instrument_id,
                symbol=str(getattr(row, "symbol", instrument_id)),
                datetime=str(getattr(row, "datetime")),
                open=_to_float_or_none(getattr(row, "open", None)),
                high=_to_float_or_none(getattr(row, "high", None)),
                low=_to_float_or_none(getattr(row, "low", None)),
                close=_to_float_or_none(getattr(row, "close", None)),
                volume=_to_float(getattr(row, "volume", 0.0)),
                bid_px=_to_float_or_none(getattr(row, "bid_px", None)),
                ask_px=_to_float_or_none(getattr(row, "ask_px", None)),
                mid_px=_to_float_or_none(getattr(row, "mid_px", None)),
                spread_px=_to_float_or_none(getattr(row, "spread_px", None)),
                last_trade_price=_to_float_or_none(getattr(row, "last_trade_price", None)),
                extra={
                    "expiration": _to_str_or_none(getattr(row, "expiration", None)),
                    "contract_multiplier": _to_float_or_none(getattr(row, "contract_multiplier", None)),
                    "asset": _to_str_or_none(getattr(row, "asset", None)),
                },
            )

        options_quotes = {}
        for row in opt_rows.itertuples(index=False):
            instrument_id = int(getattr(row, "instrument_id"))
            option_type = str(getattr(row, "instrument_class", "")).lower()
            options_quotes[instrument_id] = OptionQuote(
                instrument_id=instrument_id,
                symbol=str(getattr(row, "symbol", instrument_id)),
                underlying_id=_to_int_or_none(getattr(row, "underlying_id", None)),
                option_type=option_type,
                strike=_to_float_or_none(getattr(row, "strike_price", None)),
                expiration=_to_str_or_none(getattr(row, "expiration", None)),
                multiplier=_to_float_or_none(getattr(row, "contract_multiplier", None)),
                bid_px=_to_float_or_none(getattr(row, "bid_px", None)),
                ask_px=_to_float_or_none(getattr(row, "ask_px", None)),
                mid_px=_to_float_or_none(getattr(row, "mid_px", None)),
                last_trade_price=_to_float_or_none(getattr(row, "last_trade_price", None)),
                volume=_to_float(getattr(row, "volume", 0.0)),
                extra={
                    "fut_instrument_id": _to_int_or_none(getattr(row, "fut_instrument_id", None)),
                    "fut_symbol": _to_str_or_none(getattr(row, "fut_symbol", None)),
                },
            )

        return MarketSnapshot(
            timestamp=str(ts),
            futures_bars=futures_bars,
            options_quotes=options_quotes,
        )


class OptionChainBuilder:
    def build(self, market: MarketSnapshot) -> OptionChainSnapshot:
        grouped = {}
        for quote in market.options_quotes.values():
            underlier = quote.underlying_id
            if underlier is None:
                continue
            grouped.setdefault(underlier, []).append(quote)

        return OptionChainSnapshot(
            timestamp=market.timestamp,
            by_underlier=grouped,
        )


def load_parquet_folder(folder: str | Path) -> pd.DataFrame:
    root = Path(folder)
    parquet_files = sorted(root.rglob("*.parquet"))
    if not parquet_files:
        return pd.DataFrame()
    parts = [pd.read_parquet(path) for path in parquet_files]
    return pd.concat(parts, ignore_index=True)


def _to_float_or_none(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


def _to_float(value: Any) -> float:
    if value is None or pd.isna(value):
        return 0.0
    return float(value)


def _to_int_or_none(value: Any) -> int | None:
    if value is None or pd.isna(value):
        return None
    return int(value)


def _to_str_or_none(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    return str(value)
