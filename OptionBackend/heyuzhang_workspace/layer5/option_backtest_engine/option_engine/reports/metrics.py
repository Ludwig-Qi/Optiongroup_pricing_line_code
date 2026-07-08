from typing import Any, Dict, List
from ..domain.models import BacktestResult

def compute_metrics(result):
    if not result.portfolio_history: return {}
    first = result.initial_equity or result.portfolio_history[0].total_equity
    last = result.portfolio_history[-1].total_equity
    eq = [p.total_equity for p in result.portfolio_history]
    ret = (last-first)/first if first > 0 else 0
    md = _maxdd(eq)
    m = {"start_equity": first, "end_equity": last, "total_return": ret, "total_return_pct": ret*100, "total_pnl": last-first, "max_drawdown": md, "max_drawdown_pct": md/max(eq)*100 if max(eq)>0 else 100, "total_ticks": len(result.portfolio_history), "total_fills": len(result.trade_log), "total_fee": sum(f.fee for f in result.trade_log), "total_slippage": sum(f.slippage for f in result.trade_log)}
    rs = _rets(eq)
    import numpy as np
    if len(rs) >= 2:
        mu = np.mean(rs); std = np.std(rs, ddof=1)
        m["sharpe_ratio"] = mu/std*(252**0.5) if std else 0
        m["volatility"] = std*(252**0.5)
        m["annualized_return"] = (1+mu)**252-1
    else: m["sharpe_ratio"] = m["volatility"] = m["annualized_return"] = 0
    return m

def _maxdd(eq):
    peak = eq[0]; dd = 0
    for v in eq:
        if v > peak: peak = v
        dd = max(dd, peak-v)
    return dd

def _rets(eq):
    return [(eq[i]-eq[i-1])/eq[i-1] for i in range(1, len(eq)) if eq[i-1] > 0]
