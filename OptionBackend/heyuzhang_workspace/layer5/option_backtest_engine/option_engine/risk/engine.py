from typing import Any, Dict, List, Optional, Tuple
from ..domain.models import MarketSnapshot, Order, OrderSide, PortfolioGreeksSnapshot, PortfolioState, RiskSnapshot, ScenarioCube

class RiskEngine:
    """风控引擎：pre-trade 审批拦截 + post-trade 风险快照。

    每次 tick:
      1. post_trade_refresh(): 记录当前组合的敞口（delta/vega/持仓数）
      2. pre_trade_check(): 审批新订单——检查「已有敞口 + 新订单敞口」是否超过上限。

    跨 bar 风控:
      第二个 bar 的 pre_trade_check 能看到第一个 bar 留下的 portfolio.positions，
      因此能计算「已有仓位 + 新订单」的总 delta/vega 暴露。
    """

    def __init__(self, config=None):
        c = config or {}
        self.mde = float(c.get("max_delta_exposure", float("inf")))
        self.mve = float(c.get("max_vega_exposure", float("inf")))
        self.mpp = int(c.get("max_position_per_underlying", 100))
        self.mb = float(c.get("margin_buffer", 1.1))

    def post_trade_refresh(self, ts, portfolio, market, greeks=None, scenario=None):
        """记录当前组合风险快照（供下个 tick 的 pre_trade_check 参考）。"""
        m = {
            "position_count": len(portfolio.positions),
            "total_contracts": sum(abs(p.quantity) for p in portfolio.positions),
            "cash": portfolio.cash,
            "total_equity": portfolio.total_equity,
        }
        if greeks:
            td = sum(g.get("delta", 0) for g in greeks.by_underlier.values())
            tv = sum(g.get("vega", 0) for g in greeks.by_underlier.values())
            m["total_delta"] = td
            m["total_vega"] = tv
        breaches = []
        if abs(m.get("total_delta", 0)) > self.mde:
            breaches.append(f"delta_exposure:{m['total_delta']:.1f}>{self.mde}")
        if abs(m.get("total_vega", 0)) > self.mve:
            breaches.append(f"vega_exposure:{m['total_vega']:.1f}>{self.mve}")
        return RiskSnapshot(timestamp=ts, metrics=m, breaches=breaches,
                            approval_decision="reject" if breaches else "approve")

    def pre_trade_check(self, ts, portfolio, orders, market, greeks=None, scenario=None):
        """跨 bar 风控：已有仓位敞口 + 新订单敞口 不能超过上限。

        已有敞口来自 portfolio.positions（上个 tick 留下的），
        新订单敞口从 greeks 快照中查 per-instrument 的 delta/vega。
        """
        approved, rejects = [], []

        # 汇总已有仓位敞口
        existing_delta = existing_vega = 0.0
        if greeks:
            existing_delta = sum(g.get("delta", 0) for g in greeks.by_underlier.values())
            existing_vega = sum(g.get("vega", 0) for g in greeks.by_underlier.values())

        for o in orders:
            reason = self._check_order(o, portfolio, market, greeks,
                                       existing_delta, existing_vega)
            if reason is None:
                o.order_status = "APPROVED"
                approved.append(o)
            else:
                o.order_status = "REJECTED"
                rejects.append(reason)

        m = {"proposed": len(orders), "approved": len(approved),
             "existing_delta": existing_delta, "existing_vega": existing_vega}
        return approved, RiskSnapshot(timestamp=ts, metrics=m, breaches=rejects,
                                      approval_decision="approve" if approved else "reject_all")

    def _check_order(self, o, portfolio, market, greeks,
                     existing_delta, existing_vega):
        """检查单笔订单：现金 + Greeks 暴露 + 每标的持仓上限。"""
        # 现金检查（买方）
        if o.side == OrderSide.BUY.value:
            q = market.options_quotes.get(o.instrument_id)
            if q is None:
                return "no_quote"
            mult = q.multiplier or 1.0
            cost = (q.ask_px or q.mid_px or 0) * mult * o.quantity
            if cost > portfolio.cash:
                return f"no_cash:{cost:.0f}>{portfolio.cash:.0f}"

        # Greeks 暴露检查（需要 greeks 快照）
        order_greeks = o.extra.get("greeks", {}) if getattr(o, "extra", None) else {}
        if order_greeks or (greeks and greeks.by_instrument):
            inst_g = order_greeks or greeks.by_instrument.get(o.instrument_id, {})
            if order_greeks:
                new_delta = inst_g.get("delta", 0)
                new_vega = inst_g.get("vega", 0)
            else:
                side_sign = 1 if o.side == OrderSide.BUY.value else -1
                new_delta = inst_g.get("delta", 0) * o.quantity * side_sign
                new_vega = inst_g.get("vega", 0) * o.quantity * side_sign
            total_delta = existing_delta + new_delta
            total_vega = existing_vega + new_vega

            if abs(total_delta) > self.mde:
                return f"delta_limit:{total_delta:.1f}>{self.mde}"
            if abs(total_vega) > self.mve:
                return f"vega_limit:{total_vega:.1f}>{self.mve}"

        # 每标的持仓上限检查
        per_underlying = {}
        for p in portfolio.positions:
            q = market.options_quotes.get(p.instrument_id)
            if q is None:
                continue
            uid = q.underlying_id or 0
            per_underlying[uid] = per_underlying.get(uid, 0) + abs(p.quantity)
        q = market.options_quotes.get(o.instrument_id)
        if q is not None:
            uid = q.underlying_id or 0
            current_qty = per_underlying.get(uid, 0)
            if current_qty + o.quantity > self.mpp:
                return f"pos_limit:{current_qty}+{o.quantity}>{self.mpp}"

        return None
