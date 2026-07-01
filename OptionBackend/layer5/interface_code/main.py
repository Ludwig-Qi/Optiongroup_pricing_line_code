from __future__ import annotations

from pathlib import Path

from .backtest_engine import BacktestEngine
from .contracts import PortfolioState
from .datastore import MergedDataStore, OptionChainBuilder, load_parquet_folder
from .l3 import GreeksEngine, L3EngineFacade, ScenarioEngine, VolSurfaceEngine
from .l4 import FactorEngine, L4EngineFacade, SignalEngine
from .l5 import (
    AttributionEngine,
    ExecutionEngine,
    LifecycleHandlerChain,
    PortfolioBook,
    RiskEngine,
    Strategy,
)


def build_engine(futures_dir: str | Path, options_dir: str | Path) -> BacktestEngine:
    futures_df = load_parquet_folder(futures_dir)
    options_df = load_parquet_folder(options_dir)

    datastore = MergedDataStore(futures_df=futures_df, options_df=options_df)

    chain_builder = OptionChainBuilder()
    l3_facade = L3EngineFacade(
        vol_surface_engine=VolSurfaceEngine(),
        greeks_engine=GreeksEngine(),
        scenario_engine=ScenarioEngine(),
        chain_builder=chain_builder,
    )

    l4_facade = L4EngineFacade(
        factor_engine=FactorEngine(),
        signal_engine=SignalEngine(signal_source=None),
    )

    return BacktestEngine(
        datastore=datastore,
        l3_facade=l3_facade,
        l4_facade=l4_facade,
        lifecycle_chain=LifecycleHandlerChain(handlers=[]),
        risk_engine=RiskEngine(),
        strategy=Strategy(name="noop_strategy"),
        execution_engine=ExecutionEngine(),
        portfolio_book=PortfolioBook(),
        attribution_engine=AttributionEngine(),
    )


def run_minimal_backtest(
    futures_dir: str | Path,
    options_dir: str | Path,
    initial_cash: float = 10_000_000.0,
):
    engine = build_engine(futures_dir=futures_dir, options_dir=options_dir)
    initial_portfolio = PortfolioState(timestamp="", cash=initial_cash, positions=[])
    return engine.run(initial_portfolio=initial_portfolio)


def main() -> int:
    futures_dir = Path("/srv/quant/shared_data/options/merged/gc_futures/")
    options_dir = Path("/srv/quant/shared_data/options/merged/gc_options/")

    result = run_minimal_backtest(
        futures_dir=futures_dir,
        options_dir=options_dir,
    )

    print(f"portfolio snapshots: {len(result.portfolio_history)}")
    print(f"risk snapshots: {len(result.risk_history)}")
    print(f"fills: {len(result.trade_log)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
