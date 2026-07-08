import pytest
from option_engine.domain.models import Context, MarketSnapshot, OptionQuote, PortfolioState
from option_engine.strategy.primitives import SimpleUniverse, BasicFilter, SimpleSignal, SimpleShortPutConstructor, FixedSizer, NoExit, NoHedge
from option_engine.strategy.engine import StrategyEngine

def test_universe_select():
    m = MarketSnapshot("2024-01-02", options_quotes={
        1: OptionQuote(instrument_id=1, symbol="A", option_type="call"),
        2: OptionQuote(instrument_id=2, symbol="B", option_type="put"),
    })
    assert len(SimpleUniverse().select(Context(timestamp="t", market_snapshot=m))) == 2

def test_universe_empty():
    assert SimpleUniverse().select(Context(timestamp="t")) == []

def test_filter_zero_bid():
    qs = [OptionQuote(instrument_id=1, symbol="A", option_type="put", bid_px=0, ask_px=5, mid_px=2.5),
          OptionQuote(instrument_id=2, symbol="B", option_type="put", bid_px=3, ask_px=4, mid_px=3.5)]
    r = BasicFilter().apply(qs, Context(timestamp="t"))
    assert len(r) == 1; assert r[0].instrument_id == 2

def test_filter_none_bid():
    qs = [OptionQuote(instrument_id=1, symbol="A", option_type="put", ask_px=5),
          OptionQuote(instrument_id=2, symbol="B", option_type="put", bid_px=3, ask_px=4)]
    r = BasicFilter().apply(qs, Context(timestamp="t"))
    assert len(r) == 1; assert r[0].instrument_id == 2

def test_signal_put():
    qs = [OptionQuote(instrument_id=1, symbol="A", option_type="put")]
    s = SimpleSignal().evaluate(qs, Context(timestamp="t"))
    assert s["1"] == -1.0

def test_constructor():
    qs = [OptionQuote(instrument_id=1, symbol="A", option_type="put", strike=4500)]
    orders = SimpleShortPutConstructor().build({"1": -1.0}, qs, Context(timestamp="t"))
    assert len(orders) == 1; assert orders[0].side == "SELL"

def test_sizer():
    from option_engine.domain.models import Order
    orders = [Order(instrument_id=1, side="SELL", quantity=0)]
    FixedSizer(3).size(orders, Context(timestamp="t"), PortfolioState("t", cash=1e7))
    assert orders[0].quantity == 3

def test_pipeline():
    e = StrategyEngine(universe=SimpleUniverse(), filter_primitive=BasicFilter(), signal=SimpleSignal(),
        constructor=SimpleShortPutConstructor(), sizer=FixedSizer(1),
        exit_primitive=NoExit(), hedge=NoHedge())
    d = e.step(Context(timestamp="t"), PortfolioState("t", cash=1e7))
    assert len(d.reasoning_trace) == 7
