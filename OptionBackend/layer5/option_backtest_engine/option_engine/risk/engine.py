from typing import Any, Dict, List, Optional, Tuple
from ..domain.models import MarketSnapshot, Order, OrderSide, PortfolioGreeksSnapshot, PortfolioState, RiskSnapshot, ScenarioCube

class RiskEngine:
    def __init__(self, config=None):
        c = config or {}
        self.mde = float(c.get("max_delta_exposure", float("inf")))
        self.mve = float(c.get("max_vega_exposure", float("inf")))
        self.mpp = int(c.get("max_position_per_underlying", 100))
        self.mb = float(c.get("margin_buffer", 1.1))

    def post_trade_refresh(self, ts, portfolio, market, greeks=None, scenario=None):
        m = {"position_count": len(portfolio.positions), "total_contracts": sum(abs(p.quantity) for p in portfolio.positions), "cash": portfolio.cash, "total_equity": portfolio.total_equity}
        if greeks:
            td = sum(g.get("delta", 0) for g in greeks.by_underlier.values())
            tv = sum(g.get("vega", 0) for g in greeks.by_underlier.values())
            m["total_delta"] = td; m["total_vega"] = tv
        breaches = []
        if abs(m.get("total_delta", 0)) > self.mde: breaches.append("delta_limit")
        if abs(m.get("total_vega", 0)) > self.mve: breaches.append("vega_limit")
        return RiskSnapshot(timestamp=ts, metrics=m, breaches=breaches, approval_decision="reject" if breaches else "approve")

    def pre_trade_check(self, ts, portfolio, orders, market, greeks=None, scenario=None):
        approved, rejects = [], []
        for o in orders:
            reason = self._check(o, portfolio, market)
            if reason is None: o.order_status = "APPROVED"; approved.append(o)
            else: o.order_status = "REJECTED"; rejects.append(reason)
        return approved, RiskSnapshot(timestamp=ts, metrics={"proposed": len(orders), "approved": len(approved)}, breaches=rejects, approval_decision="approve" if approved else "reject_all")

    def _check(self, o, portfolio, market):
        if o.side == OrderSide.BUY.value:
            q = market.options_quotes.get(o.instrument_id)
            if q is None: return "no_quote"
            mult = q.multiplier or 100
            cost = (q.ask_px or q.mid_px or 0) * mult * o.quantity
            if cost > portfolio.cash: return f"no_cash:{cost:.0f}>{portfolio.cash:.0f}"
        return None
