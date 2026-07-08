from __future__ import annotations
import math
from collections import deque
from typing import Any, Dict, Optional
from ..domain.models import FactorSnapshot, SignalSnapshot, MarketSnapshot, VolSurfaceSnapshot, PortfolioGreeksSnapshot

class FactorEngineMinimal:
    def __init__(self, rv_window=20):
        self.rv_window = rv_window; self._lr = {}; self._lp = {}

    def _update(self, uid, px):
        if uid in self._lp:
            p = self._lp[uid]
            if p > 0 and px > 0:
                r = math.log(px/p)
                self._lr.setdefault(uid, deque(maxlen=self.rv_window)).append(r)
        self._lp[uid] = px

    def _rv(self, uid):
        h = self._lr.get(uid)
        if not h or len(h) < 5: return None
        n = len(h); mu = sum(h)/n
        var = sum((x-mu)**2 for x in h)/(n-1)
        return math.sqrt(var*252)

    def _atm_iv(self, uid, surface, market):
        """取 ATM IV。支持两种 surface 格式:
          - dict (minimal 模式: iv_by_instrument)
          - SVIVolSurface 对象 (real 模式: 调用 .atm_vol(forward, expiry))
        """
        # real 模式: SVIVolSurface
        if hasattr(surface.surfaces, 'atm_vol'):
            import pandas as pd
            b = market.futures_bars.get(uid)
            if b is None: return None
            F = next((float(getattr(b, a, 0)) for a in ("mid_px","close","last_trade_price") if getattr(b, a) and getattr(b, a)>0), 0)
            if F <= 0 and b.bid_px and b.ask_px: F = (b.bid_px+b.ask_px)/2
            if F <= 0: return None
            # 找到该标的下最近到期的合约获取 expiry
            best_q = None; best_tau = float("inf")
            for iid, q in market.options_quotes.items():
                if q.underlying_id != uid or not q.expiration: continue
                try:
                    t0 = pd.Timestamp(surface.timestamp)
                    t1 = pd.Timestamp(q.expiration)
                    if t0.tz is None: t0 = t0.tz_localize('UTC')
                    if t1.tz is None: t1 = t1.tz_localize('UTC')
                    t0 = t0.tz_convert('UTC') if t0.tz else t0
                    t1 = t1.tz_convert('UTC') if t1.tz else t1
                    tau = (t1 - t0).total_seconds() / (365.25 * 86400)
                    if 0 < tau < best_tau: best_tau = tau; best_q = q
                except: continue
            if best_q is None: return None
            try:
                expiry_dt = pd.Timestamp(best_q.expiration).to_pydatetime()
                return surface.surfaces.atm_vol(F, expiry_dt)
            except Exception: return None
        # minimal 模式: dict
        ivm = surface.surfaces if isinstance(surface.surfaces, dict) else {}
        if not ivm: return None
        b = market.futures_bars.get(uid)
        if b is None: return None
        F = next((float(getattr(b, a, 0)) for a in ("mid_px","close","last_trade_price") if getattr(b, a) and getattr(b, a) > 0), 0)
        if F <= 0 and b.bid_px and b.ask_px: F = (b.bid_px+b.ask_px)/2
        if F <= 0: return None
        best_id, best_d = None, float("inf")
        for iid, q in market.options_quotes.items():
            if q.underlying_id != uid or not q.strike: continue
            d = abs(q.strike-F)
            if d < best_d and iid in ivm: best_d = d; best_id = iid
        return ivm[best_id] if best_id else None

    def run(self, timestamp, surface, market, greeks):
        factors = {}
        for uid, bar in market.futures_bars.items():
            F = next((float(getattr(bar, a, 0)) for a in ("mid_px","close","last_trade_price") if getattr(bar, a) and getattr(bar, a) > 0), 0)
            if F <= 0 and bar.bid_px and bar.ask_px: F = (bar.bid_px+bar.ask_px)/2
            if F <= 0: continue
            self._update(uid, F)
            atm = self._atm_iv(uid, surface, market)
            rv = self._rv(uid)
            if atm is not None and rv is not None and rv > 0:
                spread = atm-rv
                factors[uid] = dict(atm_iv=atm, rv=rv, iv_rv_spread=spread, forward=F)
        return FactorSnapshot(timestamp=timestamp, factors=factors, health_flag="MINIMAL_IV")

class SignalEngineMinimal:
    def __init__(self, enter=0.03, exit=0.01): self.enter = enter; self.exit = exit

    def run(self, timestamp, factors, market):
        signals = {}
        for uid, f in factors.factors.items():
            sp = f.get("iv_rv_spread", 0)
            if sp > self.enter: sv, rs = -1.0, f"sell_vol:{sp:.4f}>{self.enter}"
            elif sp < -self.enter: sv, rs = 1.0, f"buy_vol:{sp:.4f}<-{self.enter}"
            else: sv, rs = 0.0, f"neutral:{abs(sp):.4f}<{self.enter}"
            signals[uid] = dict(signal=sv, reason=rs)
        return SignalSnapshot(timestamp=timestamp, signals=signals, health_flag="MINIMAL_IV")
