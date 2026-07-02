from __future__ import annotations
import math
from typing import Dict, Optional

_SQRT2 = math.sqrt(2.0); _SQRT2PI = math.sqrt(2.0 * math.pi)
_pdf = lambda x: math.exp(-0.5*x*x)/_SQRT2PI
_cdf = lambda x: 0.5*(1.0+math.erf(x/_SQRT2))

def black76_price(forward, strike, tau, r, sigma, is_call=True):
    if tau <= 0 or sigma <= 0:
        iv = max((forward-strike if is_call else strike-forward), 0.0)
        return math.exp(-r*tau)*iv
    vt = sigma*math.sqrt(tau); d1 = (math.log(forward/strike)+0.5*sigma*sigma*tau)/vt; d2 = d1-vt
    df = math.exp(-r*tau)
    return df*(forward*_cdf(d1)-strike*_cdf(d2)) if is_call else df*(strike*_cdf(-d2)-forward*_cdf(-d1))

def black76_greeks(forward, strike, tau, r, sigma, is_call=True):
    if tau <= 0 or sigma <= 0: return dict(delta=0,gamma=0,vega=0,theta=0,rho=0)
    vt = sigma*math.sqrt(tau); d1 = (math.log(forward/strike)+0.5*sigma*sigma*tau)/vt; d2 = d1-vt
    df = math.exp(-r*tau); np = _pdf(d1)
    delta = df*(_cdf(d1) if is_call else -_cdf(-d1))
    gamma = df*np/(forward*vt)
    vega = forward*df*np*math.sqrt(tau)*0.01
    term1 = -forward*df*np*sigma/(2*math.sqrt(tau))
    term2 = r*forward*df*(_cdf(d1) if is_call else -_cdf(-d1))
    term3 = -r*strike*df*(_cdf(d2) if is_call else -_cdf(-d2))
    theta = term1+term2+term3
    rho = tau*(strike*df*(_cdf(d2) if is_call else -_cdf(-d2))-forward*df*(_cdf(d1) if is_call else -_cdf(-d1)))
    return dict(delta=delta, gamma=gamma, vega=vega, theta=theta, rho=rho)

def implied_vol(price, forward, strike, tau, r, is_call=True, tol=1e-6, max_iter=60):
    df = math.exp(-r*tau)
    iv_alt = max((forward-strike if is_call else strike-forward), 0.0)
    if price <= df*iv_alt+tol: return None
    sigma = 0.3
    for _ in range(max_iter):
        mp = black76_price(forward, strike, tau, r, sigma, is_call)
        diff = mp-price
        if abs(diff) < tol: return sigma
        vega = black76_greeks(forward, strike, tau, r, sigma, is_call)["vega"]/0.01
        if abs(vega) < 1e-10: break
        sigma -= diff/vega
        if sigma <= 0: sigma = 1e-4
    lo, hi = 1e-4, 5.0
    for _ in range(100):
        mid = 0.5*(lo+hi)
        if black76_price(forward, strike, tau, r, mid, is_call) > price: hi = mid
        else: lo = mid
    return 0.5*(lo+hi)

class VolSurfaceMinimal:
    def __init__(self, risk_free_rate=0.03, strike_band=0.05): 
        self.r = risk_free_rate
        self.strike_band = strike_band

    def _get_forward(self, uid, market):
        b = market.futures_bars.get(uid)
        if b is None: return 0
        for a in ("mid_px","close","last_trade_price"):
            v = getattr(b, a, None)
            if v and v > 0: return float(v)
        return float((b.bid_px+b.ask_px)/2) if b.bid_px and b.ask_px else 0

    def _mid(self, q):
        if q.mid_px and q.mid_px > 0: return q.mid_px
        if q.bid_px and q.ask_px: return (q.bid_px+q.ask_px)/2
        return None

    def _tau(self, ts, exp):
        import pandas as pd
        try: return max((pd.Timestamp(exp)-pd.Timestamp(ts)).total_seconds()/(365.25*86400), 0)
        except: return 0

    def run(self, timestamp, option_chain, market):
        from ..domain.models import VolSurfaceSnapshot
        ivm = {}
        for uid, quotes in option_chain.by_underlier.items():
            F = self._get_forward(uid, market)
            if F <= 0: continue
            for q in quotes:
                if not q.strike or q.strike <= 0 or not q.expiration: continue
                # 期权链裁剪: 只保留 |strike - F|/F < strike_band 的合约
                if self.strike_band < 1.0 and abs(q.strike - F) / F > self.strike_band:
                    continue
                tau = self._tau(timestamp, q.expiration)
                if tau <= 0: continue
                mid = self._mid(q)
                if mid is None or mid <= 0: continue
                is_c = q.option_type.lower().startswith("c")
                iv = implied_vol(mid, F, q.strike, tau, self.r, is_c)
                if iv and math.isfinite(iv) and iv > 0: ivm[q.instrument_id] = iv
        return VolSurfaceSnapshot(timestamp=timestamp, surface_id=f"surf-{timestamp}", surfaces=ivm, health_flag="MINIMAL_BS")

class GreeksMinimal:
    def __init__(self, risk_free_rate=0.03): self.r = risk_free_rate

    def run(self, timestamp, portfolio, market, surface):
        from ..domain.models import PortfolioGreeksSnapshot
        ivm = surface.surfaces if isinstance(surface.surfaces, dict) else {}
        bi, bu = {}, {}
        for pos in portfolio.positions:
            sigma = ivm.get(pos.instrument_id, 0)
            q = market.options_quotes.get(pos.instrument_id)
            if q is None or not q.strike: continue
            F = VolSurfaceMinimal(self.r)._get_forward(q.underlying_id or 0, market)
            tau = VolSurfaceMinimal(self.r)._tau(timestamp, q.expiration or timestamp)
            is_c = q.option_type.lower().startswith("c")
            if F <= 0 or tau <= 0:
                continue
            if sigma <= 0:
                sigma = 0.20
            g = black76_greeks(F, q.strike, tau, self.r, sigma, is_c)
            qty = pos.quantity
            pi = {k: v*qty for k, v in g.items()}
            bi[pos.instrument_id] = pi
            uid = q.underlying_id or 0
            if uid not in bu: bu[uid] = dict(delta=0, gamma=0, vega=0, theta=0, rho=0)
            for k in bu[uid]: bu[uid][k] += pi.get(k, 0)
        return PortfolioGreeksSnapshot(timestamp=timestamp, by_instrument=bi, by_underlier=bu, health_flag="MINIMAL_BS")

class ScenarioMinimal:
    SPOTS = [-0.01, 0, 0.01]; VOLS = [-0.01, 0, 0.01]
    def __init__(self, risk_free_rate=0.03): self.r = risk_free_rate

    def run(self, timestamp, portfolio, market, surface):
        from ..domain.models import ScenarioCube
        ivm = surface.surfaces if isinstance(surface.surfaces, dict) else {}
        sc = {}
        for ds in self.SPOTS:
            for dv in self.VOLS:
                k = f"spot{'p' if ds>=0 else ''}{int(ds*100)}pct_vol{'p' if dv>=0 else ''}{int(dv*100)}pct"
                pnl = 0.0
                for pos in portfolio.positions:
                    q = market.options_quotes.get(pos.instrument_id)
                    if q is None or not q.strike: continue
                    F = VolSurfaceMinimal(self.r)._get_forward(q.underlying_id or 0, market)
                    tau = VolSurfaceMinimal(self.r)._tau(timestamp, q.expiration or timestamp)
                    is_c = q.option_type.lower().startswith("c")
                    if F <= 0 or tau <= 0: continue
                    sigma = ivm.get(pos.instrument_id, 0.20)
                    p0 = black76_price(F, q.strike, tau, self.r, sigma, is_c)
                    p1 = black76_price(F*(1+ds), q.strike, tau, self.r, max(sigma+dv, 0.01), is_c)
                    pnl += (p1-p0)*pos.quantity*(pos.multiplier or 100)
                sc[k] = {"portfolio_pnl": pnl}
        return ScenarioCube(timestamp=timestamp, by_scenario=sc, health_flag="MINIMAL_BS")
