from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional
import pandas as pd
from ..domain.models import InstrumentBar, MarketSnapshot, OptionChainSnapshot, OptionQuote

class _DataParser:
    DEFAULT_CONTRACT_MULTIPLIER = 100.0
    MAX_REASONABLE_MULTIPLIER = 1_000_000.0

    @staticmethod
    def _float_or_none(row, attr):
        val = getattr(row, attr, None)
        if val is None or (isinstance(val, float) and pd.isna(val)): return None
        try:
            result = float(val)
            return result
        except: return None

    @classmethod
    def _contract_multiplier(cls, row):
        raw = cls._float_or_none(row, "contract_multiplier")
        if raw is None or raw <= 0 or raw >= cls.MAX_REASONABLE_MULTIPLIER:
            return cls.DEFAULT_CONTRACT_MULTIPLIER
        return raw

    @staticmethod
    def _float(row, attr):
        v = getattr(row, attr, 0.0)
        if v is None or (isinstance(v, float) and pd.isna(v)): return 0.0
        try: return float(v)
        except: return 0.0

    @staticmethod
    def _int_or_none(row, attr):
        v = getattr(row, attr, None)
        if v is None or (isinstance(v, float) and pd.isna(v)): return None
        try: return int(v)
        except: return None

    @staticmethod
    def _str_or_none(row, attr):
        v = getattr(row, attr, None)
        if v is None or (isinstance(v, float) and pd.isna(v)): return None
        return str(v)

    @classmethod
    def parse_futures_bar(cls, row):
        iid = int(getattr(row, "instrument_id"))
        return InstrumentBar(
            instrument_id=iid, symbol=str(getattr(row, "symbol", iid)),
            datetime=str(getattr(row, "datetime")), open=cls._float_or_none(row, "open"),
            high=cls._float_or_none(row, "high"), low=cls._float_or_none(row, "low"),
            close=cls._float_or_none(row, "close"), volume=cls._float(row, "volume"),
            bid_px=cls._float_or_none(row, "bid_px"), ask_px=cls._float_or_none(row, "ask_px"),
            mid_px=cls._float_or_none(row, "mid_px"), spread_px=cls._float_or_none(row, "spread_px"),
            last_trade_price=cls._float_or_none(row, "last_trade_price"),
            extra={"expiration": cls._str_or_none(row, "expiration"),
                   "contract_multiplier": cls._contract_multiplier(row),
                   "raw_contract_multiplier": cls._float_or_none(row, "contract_multiplier"),
                   "asset": cls._str_or_none(row, "asset")},
        )

    @classmethod
    def parse_option_quote(cls, row):
        iid = int(getattr(row, "instrument_id"))
        ot = str(getattr(row, "instrument_class", "")).lower()
        return OptionQuote(
            instrument_id=iid, symbol=str(getattr(row, "symbol", iid)),
            underlying_id=cls._int_or_none(row, "underlying_id"), option_type=ot,
            strike=cls._float_or_none(row, "strike_price"),
            expiration=cls._str_or_none(row, "expiration"),
            multiplier=cls._contract_multiplier(row),
            bid_px=cls._float_or_none(row, "bid_px"), ask_px=cls._float_or_none(row, "ask_px"),
            mid_px=cls._float_or_none(row, "mid_px"),
            last_trade_price=cls._float_or_none(row, "last_trade_price"),
            volume=cls._float(row, "volume"),
            extra={"fut_instrument_id": cls._int_or_none(row, "fut_instrument_id"),
                   "fut_symbol": cls._str_or_none(row, "fut_symbol"),
                   "raw_contract_multiplier": cls._float_or_none(row, "contract_multiplier")},
        )

def load_parquet_folder(folder):
    root = Path(folder)
    files = sorted(root.rglob("*.parquet"))
    if not files: return pd.DataFrame()
    return pd.concat([pd.read_parquet(p) for p in files], ignore_index=True)

class OptionChainBuilder:
    def build(self, market):
        grouped = {}
        for q in market.options_quotes.values():
            u = q.underlying_id
            if u is None: continue
            grouped.setdefault(u, []).append(q)
        return OptionChainSnapshot(timestamp=market.timestamp, by_underlier=grouped)

class MarketDataPortal:
    def __init__(self, futures_df, options_df):
        self._fdf = futures_df.copy(); self._odf = options_df.copy()
        self._parser = _DataParser()

    def trading_calendar(self):
        fts = set(self._fdf["datetime"].dropna().unique().tolist())
        ots = set(self._odf["datetime"].dropna().unique().tolist())
        return sorted(str(ts) for ts in (fts | ots))

    def get_market_snapshot(self, ts):
        fr = self._fdf[self._fdf["datetime"] == ts]
        or_ = self._odf[self._odf["datetime"] == ts]
        fbars = {}
        for row in fr.itertuples(index=False):
            b = self._parser.parse_futures_bar(row)
            fbars[b.instrument_id] = b
        oquotes = {}
        for row in or_.itertuples(index=False):
            q = self._parser.parse_option_quote(row)
            oquotes[q.instrument_id] = q
        return MarketSnapshot(timestamp=str(ts), futures_bars=fbars, options_quotes=oquotes)

    def get_option_chain(self, snapshot):
        return OptionChainBuilder().build(snapshot)
