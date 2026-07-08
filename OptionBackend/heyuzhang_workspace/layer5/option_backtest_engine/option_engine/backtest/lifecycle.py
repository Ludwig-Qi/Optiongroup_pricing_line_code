from __future__ import annotations
from typing import List, Optional
import pandas as pd
from zoneinfo import ZoneInfo
from ..domain.models import EventType, LifecycleEvent, LifecycleLog, MarketSnapshot, PortfolioState, Position

class ExpirationHandler:
    def __init__(self, exercise_style="european", settle_price_source="mid", market_timezone="America/Chicago"):
        self.style = exercise_style; self.settle = settle_price_source; self.tz = ZoneInfo(market_timezone)

    def handle(self, timestamp, portfolio, market=None):
        events = []; to_remove = []
        for i, pos in enumerate(portfolio.positions):
            if not self._is_expiring(pos, timestamp, market): continue
            upx = self._underlying_px(pos, market); spx = self._strike(pos, market)
            mult = pos.multiplier or 100
            is_c = "call" in pos.asset_type.lower()
            is_itm = (upx > spx) if is_c else (spx > upx)
            intrinsic = abs(spx-upx) if is_itm else 0.0
            cf = intrinsic * mult * abs(pos.quantity)
            if pos.quantity < 0: cf = -cf
            pb = Position(position_id=pos.position_id, instrument_id=pos.instrument_id, symbol=pos.symbol, quantity=pos.quantity, avg_price=pos.avg_price, multiplier=mult, asset_type=pos.asset_type, strategy_id=pos.strategy_id, open_timestamp=pos.open_timestamp)
            portfolio.cash += cf; portfolio.realized_pnl += cf; to_remove.append(i)
            events.append(LifecycleEvent(event_type=EventType.EXPIRATION.value if is_itm else EventType.SETTLEMENT.value, timestamp=timestamp, instrument_id=pos.instrument_id, settlement_price=upx, cash_flow=cf, position_before=pb, position_after=None, reason=f"expiry: {pos.symbol} S={upx:.2f} K={spx:.2f} ITM={is_itm} intrinsic={intrinsic:.2f}"))
        for idx in reversed(to_remove): portfolio.positions.pop(idx)
        return events

    def _is_expiring(self, pos, ts, market):
        if not market: return False
        q = market.options_quotes.get(pos.instrument_id)
        if not q or not q.expiration: return False
        return self._local_date(q.expiration) == self._local_date(ts)

    def _local_date(self, value):
        t = pd.Timestamp(value)
        if t.tzinfo is None:
            t = t.tz_localize(self.tz)
        else:
            t = t.tz_convert(self.tz)
        return t.date()

    @staticmethod
    def _underlying_px(pos, market):
        if not market: return 0
        q = market.options_quotes.get(pos.instrument_id)
        if not q or not q.underlying_id: return 0
        b = market.futures_bars.get(q.underlying_id)
        if not b: return 0
        for a in ("close","mid_px","last_trade_price"):
            v = getattr(b, a, None)
            if v and v > 0: return float(v)
        return float((b.bid_px+b.ask_px)/2) if b.bid_px and b.ask_px else 0

    @staticmethod
    def _strike(pos, market):
        if not market: return 0
        q = market.options_quotes.get(pos.instrument_id)
        return q.strike if q and q.strike else 0

class LifecycleEngine:
    def __init__(self, handlers=None, market_timezone="America/Chicago"): self.handlers = handlers or [ExpirationHandler(market_timezone=market_timezone)]
    def handle(self, timestamp, portfolio, market=None):
        events = []; total_cf = 0.0
        for h in self.handlers:
            evs = h.handle(timestamp, portfolio, market)
            events.extend(evs); total_cf += sum(e.cash_flow for e in evs)
        return LifecycleLog(timestamp=timestamp, events=events, total_cash_flow=total_cf)
