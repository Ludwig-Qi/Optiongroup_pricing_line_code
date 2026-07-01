from __future__ import annotations
import logging, sys
from pathlib import Path
_LAYER5 = Path(__file__).resolve().parent
if str(_LAYER5) not in sys.path: sys.path.insert(0, str(_LAYER5))
from option_engine.domain.models import EngineConfig
from option_engine.data.market_data import MarketDataPortal, load_parquet_folder
from option_engine.backtest.engine import BacktestEngine
from option_engine.strategy.engine import StrategyEngine
from option_engine.strategy.primitives import (ATMUniverse, LiquidityFilter, StraddleConstructor, VegaSizer, IVRevertExit, NoHedge)
from option_engine.reports.metrics import compute_metrics
from option_engine.reports.export import generate_summary_text, export_trades_csv, export_portfolio_csv

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

FUTURES_DIR = Path("/srv/quant/shared_data/options/merged/gc_futures/")
OPTIONS_DIR = Path("/srv/quant/shared_data/options/merged/gc_options/")

def main():
    print("Loading data...")
    f_df = load_parquet_folder(str(FUTURES_DIR))
    o_df = load_parquet_folder(str(OPTIONS_DIR))
    # daily downsample
    import pandas as pd
    f_df["date"] = pd.to_datetime(f_df["datetime"]).dt.date
    o_df["date"] = pd.to_datetime(o_df["datetime"]).dt.date
    f_df = f_df.sort_values("datetime").groupby(["date","instrument_id"], as_index=False).last()
    o_df = o_df.sort_values("datetime").groupby(["date","instrument_id"], as_index=False).last()
    f_df["datetime"] = f_df["date"].astype(str); o_df["datetime"] = o_df["date"].astype(str)
    portal = MarketDataPortal(f_df, o_df)

    class Bridge:
        def evaluate(self, filtered, ctx):
            sigs = {}
            if ctx.signal_snapshot is None: return sigs
            for uid, info in ctx.signal_snapshot.signals.items():
                val = info.get("signal",0) if isinstance(info, dict) else float(info)
                if val == 0: continue
                for q in filtered:
                    if q.underlying_id == uid: sigs[str(q.instrument_id)] = val
            return sigs

    strategy = StrategyEngine(universe=ATMUniverse(), filter_primitive=LiquidityFilter(0.15), signal=Bridge(), constructor=StraddleConstructor(), sizer=VegaSizer(10), exit_primitive=IVRevertExit(0.01, 3, 0.5, -1.0), hedge=NoHedge())
    config = EngineConfig(initial_cash=1_000_000, strategy_name="vol_arb", risk_free_rate=0.03, commission_per_contract=1.0, multi_leg_fill="leg_by_leg", l3_impl="minimal", l4_impl="minimal")
    engine = BacktestEngine(config=config, data_portal=portal, strategy_engine=strategy)
    print("Running...")
    result = engine.run()
    result.metrics.update(compute_metrics(result))
    print(generate_summary_text(result))
    out = Path(__file__).resolve().parent / "output"; out.mkdir(exist_ok=True)
    export_trades_csv(result, out/"trades.csv"); export_portfolio_csv(result, out/"portfolio.csv")
    print(f"CSV -> {out}/")
    return 0

if __name__ == "__main__": raise SystemExit(main())
