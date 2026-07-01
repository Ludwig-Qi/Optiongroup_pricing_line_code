import pytest
from option_engine.domain.models import Context, MarketSnapshot, OptionQuote, PortfolioState
from option_engine.strategy.primitives import SimpleUniverse, BasicFilter, SimpleSignal, SimpleShortPutConstructor, FixedSizer, NoExit, NoHedge
from option_engine.strategy.engine import StrategyEngine

def test_universe():
    m = MarketSnapshot(timestamp="2024-01-02", options_quotes={1: OptionQuote(instrument_id=1, symbol="A", option_type="put")})
    assert len(SimpleUniverse().select(Context(timestamp="t", market_snapshot=m))) == 1

def test_filter():
    qs = [OptionQuote(instrument_id=1, symbol="A", option_type="put", bid_px=3, ask_px=4, mid_px=3.5), OptionQuote(instrument_id=2, symbol="B", option_type="put", bid_px=0, ask_px=5)]
    assert len(BasicFilter().apply(qs, Context(timestamp="t"))) == 1

def test_pipeline():
    e = StrategyEngine(universe=SimpleUniverse(), filter_primitive=BasicFilter(), signal=SimpleSignal(), constructor=SimpleShortPutConstructor(), sizer=FixedSizer(1), exit_primitive=NoExit(), hedge=NoHedge())
    d = e.step(Context(timestamp="t"), PortfolioState(timestamp="t", cash=1e7))
    assert len(d.reasoning_trace) == 7
