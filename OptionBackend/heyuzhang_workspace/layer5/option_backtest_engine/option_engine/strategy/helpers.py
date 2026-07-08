from __future__ import annotations
import pandas as pd
from typing import List, Optional, Tuple
from ..domain.models import OptionQuote

def select_expiry(quotes, min_dte=0, max_dte=365, target_dte=None, current_ts=None):
    exps = sorted({q.expiration for q in quotes if q.expiration})
    if target_dte and current_ts:
        exps.sort(key=lambda e: abs((pd.Timestamp(e)-pd.Timestamp(current_ts)).days-target_dte))
    return exps

def select_strike(quotes, otm_pct=0.0, delta_range=None):
    return [q for q in quotes if q.strike and q.strike > 0]

def find_highest_iv_quote(quotes, option_type="put"):
    cs = [q for q in quotes if q.option_type.lower()==option_type.lower()]
    if not cs: return None
    return max(cs, key=lambda q: (q.mid_px or 0)/(q.strike or 1))

def select_otm_quote(quotes, option_type="put", otm_threshold=0.05, underlying_price=None):
    if not underlying_price or underlying_price <= 0: return find_highest_iv_quote(quotes, option_type)
    cs = [q for q in quotes if q.option_type.lower()==option_type.lower() and q.strike]
    if not cs: return None
    if option_type.lower()=="put": cs = [q for q in cs if q.strike < underlying_price*(1-otm_threshold)]
    else: cs = [q for q in cs if q.strike > underlying_price*(1+otm_threshold)]
    return max(cs, key=lambda q: q.mid_px or 0) if cs else None

def should_roll(current_dte, min_dte=7): return current_dte < min_dte
def hedge_triggered(delta_exposure, max_delta=100): return abs(delta_exposure) > max_delta

def budget_by_margin(available_cash, margin_per_contract, margin_buffer=0.2):
    if margin_per_contract <= 0: return 0
    return max(0, int(available_cash/(margin_per_contract*(1+margin_buffer))))
