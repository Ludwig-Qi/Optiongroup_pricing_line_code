import json
from pathlib import Path
import pandas as pd
from ..domain.models import BacktestResult

def export_trades_csv(result, path):
    df = pd.DataFrame([{"order_id": f.order_id, "instrument_id": f.instrument_id,
        "side": f.side, "quantity": f.quantity, "fill_price": f.fill_price,
        "timestamp": f.timestamp, "fee": f.fee, "slippage": f.slippage}
        for f in result.trade_log])
    df.to_csv(path, index=False)

def export_portfolio_csv(result, path):
    df = pd.DataFrame([{"timestamp": p.timestamp, "cash": p.cash,
        "realized_pnl": p.realized_pnl, "unrealized_pnl": p.unrealized_pnl,
        "total_equity": p.total_equity, "margin_reserved": p.margin_reserved,
        "position_count": len(p.positions)}
        for p in result.portfolio_history])
    df.to_csv(path, index=False)

def export_day_log_csv(result, output_dir):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(result.day_log_history)
    if df.empty:
        return []
    datetimes = pd.to_datetime(df["datetime"], errors="coerce")
    df["_day"] = datetimes.dt.strftime("%Y-%m-%d").fillna(df["datetime"].astype(str).str.slice(0, 10))
    written = []
    for day, day_df in df.groupby("_day", sort=True):
        path = output_dir / f"{day}.csv"
        day_df.drop(columns=["_day"]).to_csv(path, index=False)
        written.append(path)
    return written

def export_metrics_json(result, path):
    with open(path, "w") as f:
        json.dump(result.metrics, f, indent=2, default=str)

def generate_summary_text(result):
    m = result.metrics or {}
    lines = ["=" * 60, "  策略回测结果摘要", "=" * 60]
    lines.append(f"回测周期数: {len(result.portfolio_history)} ticks")
    lines.append(f"成交笔数: {len(result.trade_log)}")
    lines.append("")
    lines.append("--- 业绩 ---")
    lines.append(f"起始权益: ${m.get('start_equity', 0):,.2f}")
    lines.append(f"最终权益: ${m.get('end_equity', 0):,.2f}")
    lines.append(f"总 PnL: ${m.get('total_pnl', 0):,.2f}")
    lines.append(f"总收益率: {m.get('total_return_pct', 0):.2f}%")
    try:
        lines.append(f"最大回撤: {m.get('max_drawdown_pct', 0):.2f}%")
    except:
        pass
    lines.append(f"夏普比率: {m.get('sharpe_ratio', 0):.2f}")
    vol = m.get('volatility', 0) or 0
    lines.append(f"年化波动率: {vol * 100:.2f}%")
    lines.append("")
    lines.append("--- 成本 ---")
    lines.append(f"总手续费: ${m.get('total_fee', 0):,.2f}")
    lines.append(f"总滑点: ${m.get('total_slippage', 0):,.2f}")
    lines.append("=" * 60)
    return "\n".join(lines)
