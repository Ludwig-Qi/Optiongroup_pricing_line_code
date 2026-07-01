from __future__ import annotations
from typing import List
from ..domain.models import Context, PortfolioState, StrategyDecision
from .primitives import (UniversePrimitive, FilterPrimitive, SignalPrimitive, ConstructorPrimitive, SizerPrimitive, ExitPrimitive, HedgePrimitive)

class StrategyEngine:
    def __init__(self, universe, filter_primitive, signal, constructor, sizer, exit_primitive, hedge):
        self._u = universe; self._f = filter_primitive; self._s = signal; self._c = constructor; self._sz = sizer; self._e = exit_primitive; self._h = hedge

    def step(self, ctx: Context, portfolio: PortfolioState) -> StrategyDecision:
        trace = []
        candidates = self._u.select(ctx)
        trace.append(f"U:{len(candidates)}")
        filtered = self._f.apply(candidates, ctx)
        trace.append(f"F:{len(filtered)}")
        signals = self._s.evaluate(filtered, ctx)
        trace.append(f"S:{sum(1 for v in signals.values() if v)}")
        orders = self._c.build(signals, filtered, ctx)
        trace.append(f"C:{len(orders)}")
        orders = self._sz.size(orders, ctx, portfolio)
        trace.append(f"Sz:{sum(o.quantity for o in orders)}")
        exits = self._e.evaluate(portfolio.positions, ctx, portfolio)
        trace.append(f"Ex:{len(exits)}")
        hedges = self._h.evaluate(ctx, portfolio)
        trace.append(f"H:{len(hedges)}")
        return StrategyDecision(intent_list=["straddle"] if orders else [], order_proposals=orders, exit_actions=exits, hedge_actions=hedges, reasoning_trace=trace)
