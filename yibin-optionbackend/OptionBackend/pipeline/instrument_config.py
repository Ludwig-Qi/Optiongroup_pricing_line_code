from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

from .memory_utils import DTYPE_DOWNGRADE_MAP

DEFINITION_FIELDS: list[str] = [
    "instrument_id",
    "raw_symbol",
    "symbol",
    "instrument_class",
    "exchange",
    "asset",
    "security_type",
    "currency",
    "settl_currency",
    "underlying",
    "underlying_id",
    "expiration",
    "strike_price",
    "strike_price_currency",
    "contract_multiplier",
    "min_price_increment",
    "unit_of_measure",
    "cfi",
    "md_security_trading_status",
]

OHLCV_READ_COLUMNS: list[str] = [
    "instrument_id",
    "ts_event",
    "datetime",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "symbol",
    "publisher_id",
    "leaf_name",
    "file_date",
    "rtype",
    "source_file",
    "source_job_id",
    "source_schema",
]

TBBO_READ_COLUMNS: list[str] = [
    "instrument_id",
    "ts_event",
    "ts_recv",
    "ts_minute",
    "datetime",
    "price",
    "size",
    "side",
    "sequence",
    "bid_px_00",
    "ask_px_00",
    "bid_sz_00",
    "ask_sz_00",
    "bid_ct_00",
    "ask_ct_00",
    "symbol",
    "publisher_id",
    "leaf_name",
    "file_date",
    "source_file",
    "source_job_id",
    "source_schema",
]

TBBO_AGGREGATE_READ_COLUMNS: list[str] = list(TBBO_READ_COLUMNS)

TBBO_1M_READ_COLUMNS: list[str] = [
    "instrument_id",
    "ts_minute",
    "datetime",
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
    "trade_count",
    "trade_size_sum",
    "trade_size_max",
    "trade_notional_sum",
    "sell_aggressor_count",
    "buy_aggressor_count",
    "unknown_aggressor_count",
    "ts_event_first",
    "ts_event_last",
    "ts_recv_first",
    "ts_recv_last",
    "sequence_first",
    "sequence_last",
    "symbol",
    "publisher_id",
    "leaf_name",
    "file_date",
    "source_file",
    "source_job_id",
    "source_schema",
]

MERGE_OHLCV_READ_COLUMNS: list[str] = [
    "instrument_id",
    "datetime",
    "ts_event",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "symbol",
    "publisher_id",
]

MERGE_TBBO_READ_COLUMNS: list[str] = [
    "instrument_id",
    "datetime",
    "ts_minute",
    "bid_px_close",
    "ask_px_close",
    "bid_sz_last",
    "ask_sz_last",
    "bid_ct_last",
    "ask_ct_last",
    "mid_px_close",
    "spread_px_close",
    "trade_count",
    "trade_price_close",
    "trade_size_sum",
    "trade_notional_sum",
    "symbol",
    "publisher_id",
]

FUTURE_ENRICH_FIELDS: list[str] = [
    "instrument_id",
    "symbol",
    "raw_symbol",
    "expiration",
    "contract_multiplier",
    "min_price_increment",
    "asset",
    "exchange",
]


@dataclass(frozen=True)
class FilterRules:
    """Per-leaf definition filter rules."""

    option_raw_prefix: str = ""
    option_underlying_prefix: str = ""
    future_asset: str | None = None
    future_symbol_prefixes: tuple[str, ...] = ()

    def is_options_leaf(self, leaf_name: str) -> bool:
        return leaf_name.endswith("_options")

    def is_futures_leaf(self, leaf_name: str) -> bool:
        return leaf_name.endswith("_futures")


@dataclass(frozen=True)
class InstrumentConfig:
    code: str
    leaf_names: tuple[str, ...]
    filter_rules: Mapping[str, FilterRules]
    definition_fields: tuple[str, ...] = tuple(DEFINITION_FIELDS)
    ohlcv_read_columns: tuple[str, ...] = tuple(OHLCV_READ_COLUMNS)
    tbbo_decode_read_columns: tuple[str, ...] = tuple(TBBO_AGGREGATE_READ_COLUMNS)
    tbbo_1m_read_columns: tuple[str, ...] = tuple(TBBO_1M_READ_COLUMNS)
    merge_ohlcv_read_columns: tuple[str, ...] = tuple(MERGE_OHLCV_READ_COLUMNS)
    merge_tbbo_read_columns: tuple[str, ...] = tuple(MERGE_TBBO_READ_COLUMNS)
    future_enrich_fields: tuple[str, ...] = tuple(FUTURE_ENRICH_FIELDS)
    market_schemas_to_filter: tuple[str, ...] = ("ohlcv-1m", "tbbo")
    source_schemas_for_align: tuple[str, ...] = ("ohlcv-1m", "tbbo_1m")
    aligned_schema_dirs: Mapping[str, str] = field(
        default_factory=lambda: {
            "ohlcv-1m": "ohlcv_1m_aligned",
            "tbbo_1m": "tbbo_1m_aligned",
        }
    )
    dtype_map: Mapping[str, str] | None = None
    align_chunk_size: int = 5000
    memory_budgets_mb: Mapping[str, int] = field(
        default_factory=lambda: {"Stage1": 512, "Stage2": 2048, "Stage3": 512}
    )

    @property
    def options_leaf(self) -> str | None:
        for name in self.leaf_names:
            if name.endswith("_options"):
                return name
        return None

    @property
    def futures_leaf(self) -> str | None:
        for name in self.leaf_names:
            if name.endswith("_futures"):
                return name
        return None

    def effective_dtype_map(self) -> dict[str, str]:
        if self.dtype_map is None:
            return dict(DTYPE_DOWNGRADE_MAP)
        merged = dict(DTYPE_DOWNGRADE_MAP)
        merged.update(self.dtype_map)
        return merged

    def align_chunk_size_resolved(self) -> int:
        env = os.environ.get("ALIGN_INSTRUMENT_CHUNK")
        if env:
            try:
                return max(1, int(env))
            except ValueError:
                pass
        return self.align_chunk_size


def _gc_config() -> InstrumentConfig:
    return InstrumentConfig(
        code="gc",
        leaf_names=("gc_futures", "gc_options"),
        filter_rules={
            "gc_options": FilterRules(
                option_raw_prefix="OG",
                option_underlying_prefix="GC",
            ),
            "gc_futures": FilterRules(
                future_asset="GC",
                future_symbol_prefixes=("GC",),
            ),
        },
        memory_budgets_mb={"Stage1": 512, "Stage2": 2048, "Stage3": 512},
    )


def _si_config() -> InstrumentConfig:
    """Silver (SI) skeleton — confirm FilterRules with business before production."""
    return InstrumentConfig(
        code="si",
        leaf_names=("si_futures", "si_options"),
        filter_rules={
            "si_options": FilterRules(
                option_raw_prefix="SO",
                option_underlying_prefix="SI",
            ),
            "si_futures": FilterRules(
                future_asset="SI",
                future_symbol_prefixes=("SI",),
            ),
        },
        memory_budgets_mb={"Stage1": 512, "Stage2": 2048, "Stage3": 512},
    )


INSTRUMENT_REGISTRY: dict[str, InstrumentConfig] = {
    "gc": _gc_config(),
    "si": _si_config(),
}


def get_instrument_config(code: str) -> InstrumentConfig:
    key = code.lower().strip()
    if key not in INSTRUMENT_REGISTRY:
        available = ", ".join(sorted(INSTRUMENT_REGISTRY))
        raise KeyError(f"Unknown instrument {code!r}; available: {available}")
    return INSTRUMENT_REGISTRY[key]
