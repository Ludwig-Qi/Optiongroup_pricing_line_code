import pandas as pd
import pytest

from option_engine.backtest.engine import BacktestEngine, PortfolioBook
from option_engine.data.market_data import MarketDataPortal, _DataParser
from option_engine.domain.models import (
    Context,
    EngineConfig,
    ExitAction,
    Fill,
    MarketSnapshot,
    OptionQuote,
    OrderSide,
    PortfolioState,
    StrategyDecision,
)
from option_engine.execution.cost_model import CostModel
from option_engine.integrations.layer3_adapter import Layer3AdapterError, SingleExpirySVISurface
from option_engine.reports.metrics import compute_metrics
from option_engine.strategy.engine import StrategyEngine
from option_engine.strategy.primitives import (
    BasicFilter,
    FixedSizer,
    NoHedge,
    SimpleShortPutConstructor,
    SimpleUniverse,
)


def _two_tick_portal():
    fd = pd.DataFrame([
        {"datetime": "2024-01-02 14:30:00+00:00", "instrument_id": 100, "symbol": "GC", "close": 2005, "mid_px": 2005, "volume": 10000, "contract_multiplier": 100},
        {"datetime": "2024-01-03 14:30:00+00:00", "instrument_id": 100, "symbol": "GC", "close": 2006, "mid_px": 2006, "volume": 10000, "contract_multiplier": 100},
    ])
    od = pd.DataFrame([
        {"datetime": "2024-01-02 14:30:00+00:00", "instrument_id": 200, "symbol": "GC-P1950", "underlying_id": 100, "instrument_class": "put", "strike_price": 1950, "expiration": "2024-03-15 21:00:00+00:00", "contract_multiplier": 100, "bid_px": 15, "ask_px": 17, "mid_px": 16, "volume": 500},
        {"datetime": "2024-01-03 14:30:00+00:00", "instrument_id": 200, "symbol": "GC-P1950", "underlying_id": 100, "instrument_class": "put", "strike_price": 1950, "expiration": "2024-03-15 21:00:00+00:00", "contract_multiplier": 100, "bid_px": 14, "ask_px": 16, "mid_px": 15, "volume": 400},
    ])
    return MarketDataPortal(fd, od)


class FirstTickSignal:
    def evaluate(self, filtered, ctx):
        if ctx.timestamp.startswith("2024-01-02"):
            return {str(q.instrument_id): -1.0 for q in filtered}
        return {}


class ExitExisting:
    def evaluate(self, positions, ctx, portfolio):
        if ctx.timestamp.startswith("2024-01-03") and positions:
            p = positions[0]
            return [ExitAction(position_id=p.position_id, instrument_id=p.instrument_id, close_quantity=abs(p.quantity), reason="test_exit")]
        return []


def test_portfolio_state_carries_across_ticks():
    strategy = StrategyEngine(
        universe=SimpleUniverse(),
        filter_primitive=BasicFilter(),
        signal=FirstTickSignal(),
        constructor=SimpleShortPutConstructor(),
        sizer=FixedSizer(1),
        exit_primitive=ExitExisting(),
        hedge=NoHedge(),
    )
    config = EngineConfig(initial_cash=1_000_000, commission_per_contract=0, l3_impl="minimal", l4_impl="minimal")
    result = BacktestEngine(config=config, data_portal=_two_tick_portal(), strategy_engine=strategy).run()

    assert len(result.trade_log) == 2
    assert result.trade_log[0].side == OrderSide.SELL.value
    assert result.trade_log[1].side == OrderSide.BUY.value
    assert len(result.portfolio_history[0].positions) == 1
    assert result.portfolio_history[-1].positions == []
    assert result.portfolio_history[-1].realized_pnl == pytest.approx(-100)


def test_portfolio_book_long_short_reduce_and_flip_pnl():
    book = PortfolioBook()
    q = OptionQuote(instrument_id=200, symbol="GC-P", option_type="put", multiplier=100, bid_px=12, ask_px=13, mid_px=12)
    market = MarketSnapshot("t", options_quotes={200: q})

    p = PortfolioState("t", cash=1_000_000)
    p = book.apply_fills(p, [Fill("b1", 200, OrderSide.BUY.value, 2, 10, "t")], market)
    assert p.positions[0].quantity == 2
    assert p.cash == pytest.approx(998_000)

    p = book.apply_fills(p, [Fill("s1", 200, OrderSide.SELL.value, 1, 12, "t")], market)
    assert p.positions[0].quantity == 1
    assert p.realized_pnl == pytest.approx(200)

    p = book.apply_fills(p, [Fill("s2", 200, OrderSide.SELL.value, 2, 11, "t")], market)
    assert p.positions[0].quantity == -1
    assert p.positions[0].avg_price == pytest.approx(11)
    assert p.realized_pnl == pytest.approx(300)
    assert p.positions[0].asset_type == "put_option"


def test_metrics_use_initial_equity_not_first_snapshot():
    result = BacktestEngine(
        config=EngineConfig(initial_cash=1_000_000, commission_per_contract=0, l3_impl="minimal", l4_impl="minimal"),
        data_portal=_two_tick_portal(),
        strategy_engine=StrategyEngine(SimpleUniverse(), BasicFilter(), FirstTickSignal(), SimpleShortPutConstructor(), FixedSizer(1), ExitExisting(), NoHedge()),
    ).run()
    metrics = compute_metrics(result)
    assert result.initial_equity == pytest.approx(1_000_000)
    assert metrics["start_equity"] == pytest.approx(1_000_000)


def test_cost_model_adjusts_fill_price_and_multiplier_fee():
    fill = Fill(order_id="o", instrument_id=1, side=OrderSide.BUY.value, quantity=2, fill_price=10, timestamp="t")
    adjusted = CostModel(commission_per_contract=1, slippage_bps=100, commission_multiplier=True).apply(fill, multiplier=100)
    assert adjusted.fill_price == pytest.approx(10.1)
    assert adjusted.fee == pytest.approx(200)
    assert adjusted.slippage == pytest.approx(20)


class _FakeSVISlice:
    forward = 100.0

    def vol(self, k):
        return 0.2 + k * 0.0

    def atm_vol(self):
        return 0.2


def test_single_expiry_svi_surface_rejects_other_expiries():
    fitted_expiry = pd.Timestamp("2024-03-15 16:00:00-05:00").to_pydatetime()
    surface = SingleExpirySVISurface(
        underlying="100",
        as_of=pd.Timestamp("2024-01-02 08:30:00-06:00").to_pydatetime(),
        expiry=fitted_expiry,
        slice_svi=_FakeSVISlice(),
    )

    assert surface.health_flag == "SVI_SINGLE_EXPIRY"
    assert surface.vol(100, fitted_expiry) == pytest.approx(0.2)
    with pytest.raises(Layer3AdapterError, match="Single-expiry SVI can only price/query"):
        surface.vol(100, pd.Timestamp("2024-04-15 16:00:00-05:00").to_pydatetime())


def test_parser_replaces_sentinel_contract_multiplier():
    row = pd.Series({
        "instrument_id": 200,
        "symbol": "GC-C",
        "underlying_id": 100,
        "instrument_class": "C",
        "strike_price": 4600,
        "expiration": "2026-05-01 17:30:00+00:00",
        "contract_multiplier": 2_147_483_647,
    })
    quote = _DataParser.parse_option_quote(row)

    assert quote.multiplier == pytest.approx(100.0)
    assert quote.extra["raw_contract_multiplier"] == pytest.approx(2_147_483_647)
