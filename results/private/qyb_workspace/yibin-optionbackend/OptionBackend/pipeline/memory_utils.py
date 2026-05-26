from __future__ import annotations

import gc
import logging
from pathlib import Path
from typing import Mapping, Sequence

import pandas as pd

logger = logging.getLogger(__name__)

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
    "bid_px_00": "float32",
    "ask_px_00": "float32",
    "price": "float32",
    "size": "float32",
}


def parquet_column_names(path: str | Path) -> set[str]:
    import pyarrow.parquet as pq

    return set(pq.read_schema(path).names)


def parquet_has_columns(path: str | Path, required: set[str]) -> bool:
    try:
        return required.issubset(parquet_column_names(path))
    except Exception:
        return False


def read_parquet_subset(
    path: str | pd.PathLike,
    columns: Sequence[str] | None = None,
) -> pd.DataFrame:
    """Read parquet with optional column pruning to reduce memory."""
    if columns is None:
        return pd.read_parquet(path)

    available = parquet_column_names(path)
    pruned = [column for column in columns if column in available]
    if not pruned:
        logger.warning("No requested columns in %s; returning empty DataFrame", path)
        return pd.DataFrame()
    return pd.read_parquet(path, columns=pruned)


def release_memory(*objects: object) -> None:
    """Trigger garbage collection between heavy daily batches.

    Callers should ``del`` their local references *before* calling this.
    """
    gc.collect()


def downgrade_dtypes(
    df: pd.DataFrame,
    *,
    dtype_map: Mapping[str, str] | None = None,
) -> pd.DataFrame:
    """Downgrade numeric columns to smaller dtypes to save memory."""
    mapping = dict(DTYPE_DOWNGRADE_MAP)
    if dtype_map is not None:
        mapping.update(dtype_map)
    for col, dtype in mapping.items():
        if col not in df.columns:
            continue
        series = pd.to_numeric(df[col], errors="coerce")
        # Outer merges leave NaN in numeric columns; use nullable Int* dtypes.
        if dtype.startswith("int") and series.isna().any():
            dtype = "Int" + dtype[3:]
        df[col] = series.astype(dtype)
    return df
