from __future__ import annotations
from typing import Optional
from ..domain.models import Fill, MarketSnapshot, Order, OrderSide

class FillModel:
    def fill(self, order, market):
        px = self._price(order, market)
        if px is None: return None
        return Fill(order_id=order.order_id, instrument_id=order.instrument_id, side=order.side, quantity=order.quantity, fill_price=px, timestamp=order.created_timestamp or market.timestamp)

    def _price(self, order, market):
        q = market.options_quotes.get(order.instrument_id)
        if q:
            if order.side == OrderSide.BUY.value:
                if q.ask_px and q.ask_px > 0: return q.ask_px
                if q.mid_px and q.mid_px > 0: return q.mid_px
            else:
                if q.bid_px and q.bid_px > 0: return q.bid_px
                if q.mid_px and q.mid_px > 0: return q.mid_px
            return None
        b = market.futures_bars.get(order.instrument_id)
        if b:
            if order.side == OrderSide.BUY.value:
                return b.ask_px if b.ask_px and b.ask_px > 0 else b.mid_px
            return b.bid_px if b.bid_px and b.bid_px > 0 else b.mid_px
        return None
