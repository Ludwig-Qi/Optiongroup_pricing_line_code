"""
Black-76 定价 + 解析 Greeks + 组合 Greeks 汇总 + 3x3 情景分析。

IV 反解和曲面拟合已交给同事 CalibrationPipeline (l3_impl="real")。
本文件保留:
  - black76_price / black76_greeks: 数学工具函数 (被 GreeksMinimal 和 ScenarioMinimal 消费)
  - GreeksMinimal: 从 surface 读取 IV，逐合约算 Greeks，按标的汇总
  - ScenarioMinimal: 3x3 spot/vol bump 全估值重定价

注意: 不要在本文件 import VolSurfaceMinimal 或 implied_vol——它们已被废弃，
同事的 pipeline 替代了 Newton IV 反解和 SVI 曲面拟合。
"""
from __future__ import annotations
import math
from typing import Dict

_SQRT2 = math.sqrt(2.0); _SQRT2PI = math.sqrt(2.0 * math.pi)
_pdf = lambda x: math.exp(-0.5*x*x)/_SQRT2PI
_cdf = lambda x: 0.5*(1.0+math.erf(x/_SQRT2))

# ---------------------------------------------------------------------------
# 数学工具函数 (标量, 被 GreeksMinimal / ScenarioMinimal 调用)
# ---------------------------------------------------------------------------

def black76_price(forward, strike, tau, r, sigma, is_call=True):
    """Black-76 期权定价。"""
    if tau <= 0 or sigma <= 0:
        iv = max((forward-strike if is_call else strike-forward), 0.0)
        return math.exp(-r*tau)*iv
    vt = sigma*math.sqrt(tau); d1 = (math.log(forward/strike)+0.5*sigma*sigma*tau)/vt; d2 = d1-vt
    df = math.exp(-r*tau)
    return df*(forward*_cdf(d1)-strike*_cdf(d2)) if is_call else df*(strike*_cdf(-d2)-forward*_cdf(-d1))

def black76_greeks(forward, strike, tau, r, sigma, is_call=True):
    """解析 Greeks: delta/gamma/vega/theta/rho。vega 单位: dPrice/d(0.01σ)。"""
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

# ---------------------------------------------------------------------------
# 组合 Greeks (从 surface 读取 IV, 逐持仓计算, 按标的汇总)
# ---------------------------------------------------------------------------

class GreeksMinimal:
    """组合 Greeks: 优先使用同事 QuantLib Black76AnalyticEngine,
    回退纯 math black76_greeks。

    设计合同对齐同事 src/core/pricing_engine.py:
      - VanillaOption(strike, expiry, OptionType, underlying)
      - market_data = {"forward": F, "vol_surface": SVIVolSurface}
      - 引擎内 vol_surface.vol(strike, expiry) → sigma → QuantLib 定价 + Greeks
    """
    def __init__(self, risk_free_rate=0.03, ql_engine=None, ql_VO=None, ql_OT=None):
        self.r = risk_free_rate
        self._ql = ql_engine      # 同事 Black76AnalyticEngine, None=纯 math
        self._VO = ql_VO          # VanillaOption 类, None=纯 math
        self._OT = ql_OT          # OptionType 枚举, None=纯 math

    def run(self, timestamp, portfolio, market, surface):
        from ..domain.models import PortfolioGreeksSnapshot
        from datetime import datetime
        bi, bu = {}, {}
        sf = surface.surfaces
        for pos in portfolio.positions:
            q = market.options_quotes.get(pos.instrument_id)
            if q is None or not q.strike: continue
            F = self._get_forward(q.underlying_id or 0, market)
            tau = self._tau(timestamp, q.expiration or timestamp)
            is_c = q.option_type.lower().startswith("c")
            if F <= 0 or tau <= 0: continue
            # --- 优先: 同事 QuantLib 引擎 ---
            if self._ql is not None and self._VO is not None:
                try:
                    import pandas as pd
                    expiry_dt = pd.Timestamp(q.expiration).to_pydatetime()
                    inst = self._VO(
                        strike=q.strike, expiry=expiry_dt,
                        option_type=self._OT.CALL if is_c else self._OT.PUT,
                        underlying=str(q.underlying_id or ""))
                    md = {"forward": F, "vol_surface": sf}
                    gs = self._ql.calculate(inst, md)
                    g = {"delta": gs.delta, "gamma": gs.gamma, "vega": gs.vega * 0.01,
                         "theta": gs.theta, "rho": gs.rho}
                except Exception:
                    g = black76_greeks(F, q.strike, tau, self.r, 0.20, is_c)
            else:
                g = black76_greeks(F, q.strike, tau, self.r, 0.20, is_c)
            qty = pos.quantity
            pi = {k: v*qty for k, v in g.items()}
            bi[pos.instrument_id] = pi
            uid = q.underlying_id or 0
            if uid not in bu: bu[uid] = dict(delta=0, gamma=0, vega=0, theta=0, rho=0)
            for k in bu[uid]: bu[uid][k] += pi.get(k, 0)
        return PortfolioGreeksSnapshot(timestamp=timestamp, by_instrument=bi, by_underlier=bu, health_flag="QL_GREEKS" if self._ql else "MATH_GREEKS")

    @staticmethod
    def _iv(q, surface, forward):
        """从 surface 读取 IV。支持: ① SVIVolSurface.vol(K,T)  ② dict(legacy)"""
        sf = surface.surfaces
        import pandas as pd
        # ① 同于 SVIVolSurface (real 模式)
        if hasattr(sf, 'vol'):
            try:
                expiry = pd.Timestamp(q.expiration).to_pydatetime()
                iv = sf.vol(q.strike, expiry)
                if iv is not None and iv > 0:
                    return iv
            except Exception:
                pass
        # ② 回退 dict
        if isinstance(sf, dict):
            return sf.get(q.instrument_id, 0)
        return 0

    @staticmethod
    def _get_forward(uid, market):
        b = market.futures_bars.get(uid)
        if b is None: return 0
        for a in ("mid_px","close","last_trade_price"):
            v = getattr(b, a, None)
            if v and v>0: return float(v)
        return float((b.bid_px+b.ask_px)/2) if b.bid_px and b.ask_px else 0

    @staticmethod
    def _tau(ts, exp):
        import pandas as pd
        try:
            t0 = pd.Timestamp(ts); t1 = pd.Timestamp(exp)
            if t0.tz is None: t0 = t0.tz_localize('UTC')
            if t1.tz is None: t1 = t1.tz_localize('UTC')
            t0 = t0.tz_convert('UTC') if t0.tz else t0
            t1 = t1.tz_convert('UTC') if t1.tz else t1
            return max((t1-t0).total_seconds()/(365.25*86400), 0)
        except: return 0

# ---------------------------------------------------------------------------
# 情景分析 (3x3 spot/vol bump 全估值)
# ---------------------------------------------------------------------------

class ScenarioMinimal:
    SPOTS = [-0.01, 0, 0.01]; VOLS = [-0.01, 0, 0.01]
    def __init__(self, risk_free_rate=0.03): self.r = risk_free_rate

    @staticmethod
    def _iv(q, surface, forward):
        sf = surface.surfaces
        import pandas as pd
        if hasattr(sf, 'vol'):
            try:
                expiry = pd.Timestamp(q.expiration).to_pydatetime()
                iv = sf.vol(q.strike, expiry)
                if iv is not None and iv > 0: return iv
            except: pass
        if isinstance(sf, dict): return sf.get(q.instrument_id, 0)
        return 0

    def run(self, timestamp, portfolio, market, surface):
        from ..domain.models import ScenarioCube
        sc = {}
        for ds in self.SPOTS:
            for dv in self.VOLS:
                k = f"spot{'p' if ds>=0 else ''}{int(ds*100)}pct_vol{'p' if dv>=0 else ''}{int(dv*100)}pct"
                pnl = 0.0
                for pos in portfolio.positions:
                    q = market.options_quotes.get(pos.instrument_id)
                    if q is None or not q.strike: continue
                    F = GreeksMinimal._get_forward(q.underlying_id or 0, market)
                    tau = GreeksMinimal._tau(timestamp, q.expiration or timestamp)
                    is_c = q.option_type.lower().startswith("c")
                    if F <= 0 or tau <= 0: continue
                    sigma = self._iv(q, surface, F)
                    if sigma <= 0: sigma = 0.20
                    p0 = black76_price(F, q.strike, tau, self.r, sigma, is_c)
                    p1 = black76_price(F*(1+ds), q.strike, tau, self.r, max(sigma+dv, 0.01), is_c)
                    pnl += (p1-p0)*pos.quantity*(pos.multiplier or 1)
                sc[k] = {"portfolio_pnl": pnl}
        return ScenarioCube(timestamp=timestamp, by_scenario=sc, health_flag="SVI_SCENARIO")
