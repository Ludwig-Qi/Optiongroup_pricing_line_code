from __future__ import annotations
from typing import Dict, List, Tuple
from ..domain.models import Fill, MarketSnapshot, Order, OrderStatus
from .cost_model import CostModel
from .fill_model import FillModel

class ExecutionEngine:
    def __init__(self, fill_model=None, cost_model=None):
        self.fm = fill_model or FillModel(); self.cm = cost_model or CostModel()

    def execute(self, orders, market, mode="leg_by_leg"):
        return self._atomic(orders, market) if mode == "atomic" else self._leg(orders, market)

    def _leg(self, orders, market):
        fills, diag = [], []
        for o in orders:
            f = self.fm.fill(o, market)
            if f is None: diag.append(f"REJECT:{o.instrument_id}"); o.order_status = OrderStatus.REJECTED.value
            else:
                f = self.cm.apply(f, self._multiplier(o.instrument_id, market)); fills.append(f); diag.append(f"FILLED:{o.instrument_id} leg={o.leg_id} @ {f.fill_price:.2f}"); o.order_status = OrderStatus.FILLED.value
        return fills, diag

    def _atomic(self, orders, market):
        fills, diag = [], []
        grps = {}; [grps.setdefault(o.multi_leg_order_id or o.order_id, []).append(o) for o in orders]
        for gk, gos in grps.items():
            gfs, ok = [], True
            for o in gos:
                f = self.fm.fill(o, market)
                if f is None: ok = False; diag.append(f"ATOMIC REJECT:{gk}"); o.order_status = OrderStatus.REJECTED.value; break
                gfs.append((o, f))
            if ok:
                for o, f in gfs:
                    f = self.cm.apply(f, self._multiplier(o.instrument_id, market)); fills.append(f); diag.append(f"ATOMIC:{gk} leg={o.leg_id}"); o.order_status = OrderStatus.FILLED.value
        return fills, diag

    @staticmethod
    def _multiplier(instrument_id, market):
        q = market.options_quotes.get(instrument_id)
        if q and q.multiplier:
            return q.multiplier
        b = market.futures_bars.get(instrument_id)
        if b:
            return b.extra.get("contract_multiplier", 1.0) or 1.0
        return 1.0
