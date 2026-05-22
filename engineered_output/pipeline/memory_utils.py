from __future__ import annotations

import gc
from typing import Sequence

import pandas as pd


DTYPE_DOWNGRADE_MAP: dict[str, str] = {
    "instrument_id": "int32",
    "underlying_id": "Int32",
    "publisher_id": "Int16",
    "volume": "int32",
    "trade_count": "int32",
    "open": "float32",
    "high": "float32",
    "low": "float32",
    "close": "float32",
    "bid_px": "float32",
    "ask_px": "float32",
    "mid_px": "float32",
    "spread_px": "float32",
    "strike_price": "float32",
    "contract_multiplier": "float32",
    "min_price_increment": "float32",
    "trade_price_open": "float32",
    "trade_price_high": "float32",
    "trade_price_low": "float32",
    "trade_price_close": "float32",
    "bid_px_open": "float32",
    "bid_px_high": "float32",
    "bid_px_low": "float32",
    "bid_px_close": "float32",
    "ask_px_open": "float32",
    "ask_px_high": "float32",
    "ask_px_low": "float32",
    "ask_px_close": "float32",
    "mid_px_open": "float32",
    "mid_px_high": "float32",
    "mid_px_low": "float32",
    "mid_px_close": "float32",
    "spread_px_open": "float32",
    "spread_px_high": "float32",
    "spread_px_low": "float32",
    "spread_px_close": "float32",
    "trade_notional_sum": "float32",
    "last_trade_price": "float32",
}


def read_parquet_subset(
    path: str | pd.PathLike,
    columns: Sequence[str] | None = None,
) -> pd.DataFrame:
    """Read parquet with optional column pruning to reduce memory."""
    if columns is None:
        return pd.read_parquet(path)
    available = pd.read_parquet(path, columns=[]).columns.tolist()
    pruned = [c for c in columns if c in available]
    if not pruned:
        return pd.read_parquet(path)
    return pd.read_parquet(path, columns=pruned)


def release_memory(*objects: object) -> None:
    """Trigger garbage collection between heavy daily batches.

    Callers should ``del`` their local references *before* calling this so that
    the objects become eligible for collection.  The old ``del obj`` inside
    this function only removed the local parameter binding and had no effect
    on the caller's references.
    """
    gc.collect()


def downgrade_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    """Downgrade numeric columns to smaller dtypes to save memory.

    Applies DTYPE_DOWNGRADE_MAP to any matching column present in *df*.
    Returns the same DataFrame (mutated in-place).
    """
    for col, dtype in DTYPE_DOWNGRADE_MAP.items():
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(dtype)
    return df
