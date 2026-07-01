import json, pandas as pd
from pathlib import Path
from ..domain.models import BacktestResult

def export_trades_csv(result, path):
    pd.DataFrame([{"order_id": f.order_id, "instrument_id": f.instrument_id, "side": f.side, "quantity": f.quantity, "fill_price": f.fill_price, "timestamp": f.timestamp, "fee": f.fee, "slippage": f.slippage} for f in result.trade_log]).to_csv(path, index=False)

def export_portfolio_csv(result, path):
    pd.DataFrame([{"timestamp": p.timestamp, "cash": p.cash, "realized_pnl": p.realized_pnl, "unrealized_pnl": p.unrealized_pnl, "total_equity": p.total_equity, "margin_reserved": p.margin_reserved, "position_count": len(p.positions)} for p in result.portfolio_history]).to_csv(path, index=False)

def export_metrics_json(result, path):
    with open(path, "w") as f: json.dump(result.metrics, f, indent=2, default=str)

def generate_summary_text(result):
    m = result.metrics or {}
    return "="*60 + "
  策略回测结果摘要
" + "="*60 + f"
回测周期数: {len(result.portfolio_history)} ticks
成交笔数: {len(result.trade_log)}
生命周期事件: {len(result.lifecycle_logs)}

--- 业绩 ---
起始权益: ${m.get('start_equity',0):,.2f}
最终权益: ${m.get('end_equity',0):,.2f}
总 PnL: ${m.get('total_pnl',0):,.2f}
总收益率: {m.get('total_return_pct',0):.2f}%
最大回撤: {m.get('max_drawdown_pct',0):.2f}%
夏普比率: {m.get('sharpe_ratio',0):.2f}
年化波动率: {m.get('volatility',0)*100:.2f}%

--- 成本 ---
总手续费: ${m.get('total_fee',0):,.2f}
总滑点: ${m.get('total_slippage',0):,.2f}
" + "="*60
