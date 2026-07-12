from __future__ import annotations
import copy
from typing import Any, Dict, List
from ..domain.models import BacktestResult, Fill, LifecycleLog, Order, PortfolioState, RiskSnapshot

class BacktestState:
    def __init__(self, initial_equity=0.0):
        self._ph = []; self._rh = []; self._tl = []; self._ah = []; self._ll = []; self._dl = []
        self.initial_equity = initial_equity
    def save_snapshot(self, portfolio, risk, fills, attribution, lifecycle_log, day_log_rows=None, decision=None, orders=None):
        self._ph.append(copy.deepcopy(portfolio)); self._rh.append(risk); self._tl.extend(copy.deepcopy(fills)); self._ll.append(copy.deepcopy(lifecycle_log)); self._dl.extend(copy.deepcopy(day_log_rows or []))
        if attribution is not None: self._ah.append(copy.deepcopy(attribution))
    def to_result(self, metrics=None):
        return BacktestResult(portfolio_history=self._ph, risk_history=self._rh, trade_log=self._tl, attribution_history=self._ah, lifecycle_logs=self._ll, day_log_history=self._dl, metrics=metrics or {}, initial_equity=self.initial_equity)
    @property
    def total_ticks(self): return len(self._ph)
    @property
    def total_fills(self): return len(self._tl)
