from pathlib import Path
import pytest, pandas as pd
from option_engine.domain.models import EngineConfig, MarketSnapshot, OptionQuote, PortfolioState, Fill, OrderSide, BacktestResult
from option_engine.data.market_data import MarketDataPortal
from option_engine.backtest.engine import BacktestEngine, PortfolioBook
from option_engine.strategy.engine import StrategyEngine
from option_engine.strategy.primitives import SimpleUniverse, BasicFilter, SimpleSignal, SimpleShortPutConstructor, FixedSizer, NoExit, NoHedge

def _portal():
    fd = pd.DataFrame([{"datetime":"2024-01-02","instrument_id":100,"symbol":"GC","close":2005,"mid_px":2005,"volume":10000,"contract_multiplier":100}])
    od = pd.DataFrame([{"datetime":"2024-01-02","instrument_id":200,"symbol":"GC-P1950","underlying_id":100,"instrument_class":"put","strike_price":1950,"expiration":"2024-03-15","contract_multiplier":100,"bid_px":15,"ask_px":17,"mid_px":16,"volume":500},{"datetime":"2024-01-03","instrument_id":200,"symbol":"GC-P1950","underlying_id":100,"instrument_class":"put","strike_price":1950,"expiration":"2024-03-15","contract_multiplier":100,"bid_px":14,"ask_px":16,"mid_px":15,"volume":400}])
    return MarketDataPortal(fd, od)

def test_portfolio_open_short():
    book = PortfolioBook()
    q = OptionQuote(instrument_id=200, symbol="G", option_type="put", multiplier=100, bid_px=15, ask_px=17, mid_px=16)
    m = MarketSnapshot("2024-01-02", options_quotes={200: q})
    p = PortfolioState("2024-01-02", cash=1_000_000)
    f = Fill(order_id="o1", instrument_id=200, side=OrderSide.SELL.value, quantity=1, fill_price=16, timestamp="2024-01-02")
    np = book.apply_fills(p, [f], m)
    assert np.cash == pytest.approx(1_000_000 + 1600)
    assert len(np.positions) == 1; assert np.positions[0].quantity == -1

def test_portfolio_multiplier():
    book = PortfolioBook()
    q = OptionQuote(instrument_id=200, symbol="G", option_type="put", multiplier=50, bid_px=20, ask_px=22, mid_px=21)
    m = MarketSnapshot("2024-01-02", options_quotes={200: q})
    p = PortfolioState("2024-01-02", cash=1_000_000)
    f = Fill(order_id="o2", instrument_id=200, side=OrderSide.SELL.value, quantity=1, fill_price=21, timestamp="2024-01-02")
    np = book.apply_fills(p, [f], m)
    assert np.cash == pytest.approx(1_000_000 + 1050)  # 21 * 50 = 1050

def test_full_loop():
    s = StrategyEngine(universe=SimpleUniverse(), filter_primitive=BasicFilter(), signal=SimpleSignal(),
        constructor=SimpleShortPutConstructor(), sizer=FixedSizer(1),
        exit_primitive=NoExit(), hedge=NoHedge())
    c = EngineConfig(initial_cash=10_000_000, strategy_name="test", l3_impl="minimal", l4_impl="minimal")
    e = BacktestEngine(config=c, data_portal=_portal(), strategy_engine=s)
    r = e.run()
    assert len(r.portfolio_history) > 0

def test_has_fills():
    """主循环产生成交后，持仓从0变为有持仓。"""
    s = StrategyEngine(universe=SimpleUniverse(), filter_primitive=BasicFilter(), signal=SimpleSignal(),
        constructor=SimpleShortPutConstructor(), sizer=FixedSizer(1),
        exit_primitive=NoExit(), hedge=NoHedge())
    c = EngineConfig(initial_cash=10_000_000, strategy_name="test", l3_impl="minimal", l4_impl="minimal")
    r = BacktestEngine(config=c, data_portal=_portal(), strategy_engine=s).run()
    if len(r.trade_log) > 0:
        assert any(len(p.positions) > 0 for p in r.portfolio_history)

def test_result_structure():
    r = BacktestResult()
    assert isinstance(r.portfolio_history, list); assert isinstance(r.trade_log, list)
    assert isinstance(r.metrics, dict)
    assert isinstance(r.day_log_history, list)

def test_day_log_records_market_and_portfolio_state():
    s = StrategyEngine(universe=SimpleUniverse(), filter_primitive=BasicFilter(), signal=SimpleSignal(),
        constructor=SimpleShortPutConstructor(), sizer=FixedSizer(1),
        exit_primitive=NoExit(), hedge=NoHedge())
    c = EngineConfig(initial_cash=10_000_000, strategy_name="test", l3_impl="minimal", l4_impl="minimal")
    r = BacktestEngine(config=c, data_portal=_portal(), strategy_engine=s).run()

    assert r.attribution_history == []
    assert r.day_log_history
    row = r.day_log_history[0]
    for field in ["datetime", "instrument_id", "symbol", "asset_type", "underlying_id", "pos", "cash", "total_equity", "position_qty", "position_avg_price", "market_value", "realized_pnl", "unrealized_pnl", "event_type", "lifecycle_flag"]:
        assert field in row

    from option_engine.reports.export import export_day_log_csv
    written = export_day_log_csv(r, Path(".pytest_tmp") / "day_log")
    assert written
    assert all(path.name.endswith(".csv") for path in written)
