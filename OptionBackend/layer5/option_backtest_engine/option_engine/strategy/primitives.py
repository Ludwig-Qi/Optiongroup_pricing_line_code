from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Dict, List, Optional
from ..domain.models import (Context, ExitAction, HedgeAction, MarketSnapshot, OptionQuote,
    Order, OrderSide, OrderStatus, OrderType, PortfolioState, Position, StrategyDecision)
from .helpers import find_highest_iv_quote, select_otm_quote

class UniversePrimitive(ABC):
    @abstractmethod
    def select(self, ctx: Context) -> List[OptionQuote]: ...

class FilterPrimitive(ABC):
    @abstractmethod
    def apply(self, candidates: List[OptionQuote], ctx: Context) -> List[OptionQuote]: ...

class SignalPrimitive(ABC):
    @abstractmethod
    def evaluate(self, filtered: List[OptionQuote], ctx: Context) -> Dict[str, float]: ...

class ConstructorPrimitive(ABC):
    @abstractmethod
    def build(self, signals: Dict[str, float], filtered: List[OptionQuote], ctx: Context) -> List[Order]: ...

class SizerPrimitive(ABC):
    @abstractmethod
    def size(self, orders: List[Order], ctx: Context, portfolio: PortfolioState) -> List[Order]: ...

class ExitPrimitive(ABC):
    @abstractmethod
    def evaluate(self, positions: List[Position], ctx: Context, portfolio: PortfolioState) -> List[ExitAction]: ...

class HedgePrimitive(ABC):
    @abstractmethod
    def evaluate(self, ctx: Context, portfolio: PortfolioState) -> List[HedgeAction]: ...

class SimpleUniverse(UniversePrimitive):
    def select(self, ctx): return list(ctx.market_snapshot.options_quotes.values()) if ctx.market_snapshot else []

class BasicFilter(FilterPrimitive):
    def apply(self, candidates, ctx):
        f = []
        for q in candidates:
            if not q.bid_px or q.bid_px<=0 or not q.ask_px or q.ask_px<=0: continue
            if q.mid_px and q.mid_px>0 and (q.ask_px-q.bid_px)/q.mid_px>0.5: continue
            f.append(q)
        return f

class SimpleSignal(SignalPrimitive):
    def evaluate(self, filtered, ctx): return {str(q.instrument_id): -1.0 for q in filtered if q.option_type.lower()=="put"}

class SimpleShortPutConstructor(ConstructorPrimitive):
    def build(self, signals, filtered, ctx):
        ts = ctx.timestamp; orders = []
        for q in filtered:
            if str(q.instrument_id) not in signals or signals[str(q.instrument_id)] >= 0: continue
            orders.append(Order(strategy_id="simple_short_put", instrument_id=q.instrument_id, side=OrderSide.SELL.value, quantity=1, order_type=OrderType.MARKET.value, created_timestamp=ts, order_status=OrderStatus.PENDING.value, reason=f"short_put:{q.instrument_id}"))
        return orders

class FixedSizer(SizerPrimitive):
    def __init__(self, quantity_per_order=1): self.q = quantity_per_order
    def size(self, orders, ctx, portfolio):
        for o in orders: o.quantity = self.q
        return orders

class NoExit(ExitPrimitive):
    def evaluate(self, positions, ctx, portfolio): return []

class NoHedge(HedgePrimitive):
    def evaluate(self, ctx, portfolio): return []

# --- 波动率套利原语 ---
class ATMUniverse(UniversePrimitive):
    def select(self, ctx):
        if not ctx.market_snapshot: return []
        res = []
        for uid, bar in ctx.market_snapshot.futures_bars.items():
            F = next((float(getattr(bar, a, 0)) for a in ("mid_px","close","last_trade_price") if getattr(bar, a) and getattr(bar, a)>0), 0)
            if F <= 0 and bar.bid_px and bar.ask_px: F = (bar.bid_px+bar.ask_px)/2
            if F <= 0: continue
            chain = [q for q in ctx.market_snapshot.options_quotes.values() if q.underlying_id==uid and q.strike and q.strike>0]
            calls = [q for q in chain if q.option_type.lower().startswith("c")]
            puts = [q for q in chain if q.option_type.lower().startswith("p")]
            if calls: res.append(min(calls, key=lambda q: abs(q.strike-F)))
            if puts: res.append(min(puts, key=lambda q: abs(q.strike-F)))
        return res

class LiquidityFilter(FilterPrimitive):
    def __init__(self, max_rel_spread=0.15): self.m = max_rel_spread
    def apply(self, candidates, ctx):
        f = []
        for q in candidates:
            if not q.bid_px or q.bid_px<=0 or not q.ask_px or q.ask_px<=0: continue
            mid = q.mid_px or (q.bid_px+q.ask_px)/2
            if mid <= 0 or (q.ask_px-q.bid_px)/mid > self.m: continue
            f.append(q)
        return f

class StraddleConstructor(ConstructorPrimitive):
    def build(self, signals, filtered, ctx):
        ts = ctx.timestamp; orders = []
        bu = {}; [bu.setdefault(q.underlying_id or 0, []).append(q) for q in filtered]
        sid_str = "vol_arb_straddle"
        for uid, quotes in bu.items():
            sig_info = ctx.signal_snapshot.signals.get(uid, {}) if ctx.signal_snapshot else {}
            sv = sig_info.get("signal", 0.0) if isinstance(sig_info, dict) else float(sig_info)
            if sv == 0: continue
            calls = [q for q in quotes if q.option_type.lower().startswith("c")]
            puts = [q for q in quotes if q.option_type.lower().startswith("p")]
            if not calls or not puts: continue
            side = OrderSide.SELL.value if sv < 0 else OrderSide.BUY.value
            pfx = "sell" if sv < 0 else "buy"; mlid = f"straddle-{uid}-{ts}"
            orders.append(Order(strategy_id=sid_str, instrument_id=calls[0].instrument_id, side=side, quantity=1, order_type=OrderType.MARKET.value, created_timestamp=ts, order_status=OrderStatus.PENDING.value, multi_leg_order_id=mlid, leg_id=f"{pfx}_call", reason=f"straddle {side} call"))
            orders.append(Order(strategy_id=sid_str, instrument_id=puts[0].instrument_id, side=side, quantity=1, order_type=OrderType.MARKET.value, created_timestamp=ts, order_status=OrderStatus.PENDING.value, multi_leg_order_id=mlid, leg_id=f"{pfx}_put", reason=f"straddle {side} put"))
        return orders

class VegaSizer(SizerPrimitive):
    def __init__(self, target_vega=1000.0): self.tv = target_vega
    def size(self, orders, ctx, portfolio):
        gs = ctx.greeks_snapshot
        for o in orders:
            pv = 1.0
            if gs and gs.by_instrument: pv = abs(gs.by_instrument.get(o.instrument_id, {}).get("vega", 1.0))
            o.quantity = max(1, int(self.tv/max(pv, 1e-4)))
        return orders

class IVRevertExit(ExitPrimitive):
    def __init__(self, exit_spread=0.01, min_dte=3, take_profit_pct=0.50, stop_loss_pct=-1.00):
        self.es = exit_spread; self.md = min_dte; self.tp = take_profit_pct; self.sl = stop_loss_pct
    def evaluate(self, positions, ctx, portfolio):
        acts = []
        for pos in positions:
            close, reason = False, ""
            if ctx.factor_snapshot:
                q = ctx.market_snapshot.options_quotes.get(pos.instrument_id) if ctx.market_snapshot else None
                f = ctx.factor_snapshot.factors.get(q.underlying_id if q else 0, {})
                if abs(f.get("iv_rv_spread", 1)) < self.es: close, reason = True, f"iv_reverted:{f.get('iv_rv_spread',0):.4f}"
            if not close and ctx.market_snapshot:
                q = ctx.market_snapshot.options_quotes.get(pos.instrument_id)
                if q and q.expiration:
                    try:
                        import pandas as pd
                        if (pd.Timestamp(q.expiration)-pd.Timestamp(ctx.timestamp)).days <= self.md: close, reason = True, "near_expiry"
                    except: pass
            if not close and pos.avg_price > 0 and ctx.market_snapshot:
                q = ctx.market_snapshot.options_quotes.get(pos.instrument_id)
                if q:
                    mid = q.mid_px or ((q.bid_px+q.ask_px)/2 if q.bid_px and q.ask_px else 0)
                    if mid > 0:
                        pp = (mid-pos.avg_price)/pos.avg_price
                        if pp >= self.tp: close, reason = True, f"tp:{pp:.1%}"
                        elif pp <= self.sl: close, reason = True, f"sl:{pp:.1%}"
            if close: acts.append(ExitAction(position_id=pos.position_id, instrument_id=pos.instrument_id, close_quantity=abs(pos.quantity), reason=reason))
        return acts
