import pytest
from option_engine.domain.models import Position, PortfolioState, MarketSnapshot, OptionQuote, InstrumentBar
from option_engine.backtest.lifecycle import ExpirationHandler

def _mp(instrument_id=1, qty=-1, asset="put_option"):
    return PortfolioState("2024-01-15", cash=1_000_000,
        positions=[Position(instrument_id=instrument_id, symbol="O1", quantity=qty,
                             avg_price=16, multiplier=100, asset_type=asset)])

def _mk(exp="2024-01-15", upx=1900.0, strike=1950.0, opt="put"):
    bar = InstrumentBar(instrument_id=100, symbol="GC", datetime="2024-01-15", close=upx, mid_px=upx)
    quote = OptionQuote(instrument_id=1, symbol="O1", underlying_id=100, option_type=opt,
                        strike=strike, expiration=exp, multiplier=100)
    return MarketSnapshot("2024-01-15", futures_bars={100: bar}, options_quotes={1: quote})

def test_no_exp():
    h = ExpirationHandler(); p = _mp(); m = _mk(exp="2024-06-21")
    evs = h.handle("2024-01-15", p, m)
    assert len(evs) == 0; assert len(p.positions) == 1

def test_itm_short_put():
    h = ExpirationHandler(); p = _mp(); m = _mk(exp="2024-01-15", upx=1900)
    evs = h.handle("2024-01-15", p, m)
    assert len(evs) == 1; assert evs[0].cash_flow == pytest.approx(-5000)

def test_otm():
    h = ExpirationHandler(); p = _mp(); m = _mk(exp="2024-01-15", upx=2000)
    evs = h.handle("2024-01-15", p, m)
    assert len(evs) == 1; assert evs[0].cash_flow == 0; assert len(p.positions) == 0

def test_long_call_itm():
    h = ExpirationHandler()
    p = _mp(instrument_id=1, qty=1, asset="call_option")
    m = _mk(exp="2024-01-15", upx=2000, strike=1950, opt="call")
    evs = h.handle("2024-01-15", p, m)
    assert len(evs) == 1; assert evs[0].cash_flow == pytest.approx(5000)

def test_no_market():
    h = ExpirationHandler(); p = _mp()
    evs = h.handle("2024-01-15", p, None)
    assert len(evs) == 0
