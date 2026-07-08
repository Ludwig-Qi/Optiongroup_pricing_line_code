from typing import Any, Dict, List
from ..domain.models import Fill, LifecycleLog, PortfolioState

class AttributionEngine:
    def record(self, ts, pb, pa, fills, ll):
        fee = sum(f.fee for f in fills); slip = sum(f.slippage for f in fills)
        lpnl = ll.total_cash_flow
        uc = pa.unrealized_pnl - pb.unrealized_pnl
        rc = pa.realized_pnl - pb.realized_pnl
        tpnl = rc - lpnl
        return {"timestamp": ts, "total_pnl": pa.total_equity-pb.total_equity, "trade_pnl": tpnl, "lifecycle_pnl": lpnl, "unrealized_change": uc, "fee_and_slippage": -(fee+slip), "total_fee": fee, "total_slippage": slip, "fill_count": len(fills)}

    def finalize(self, ah):
        if not ah: return {}
        tp = sum(r["trade_pnl"] for r in ah)
        lp = sum(r["lifecycle_pnl"] for r in ah)
        tf = sum(r["total_fee"] for r in ah)
        tp_ = sum(r["total_pnl"] for r in ah)
        return {"total_pnl": tp_, "total_trade_pnl": tp, "total_lifecycle_pnl": lp, "total_fee": tf}
