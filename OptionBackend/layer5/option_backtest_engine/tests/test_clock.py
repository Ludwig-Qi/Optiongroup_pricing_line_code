import pytest
from option_engine.backtest.clock import BacktestClock

class TestClock:
    def test_empty(self): assert BacktestClock([]).next() is None
    def test_advance(self):
        c = BacktestClock(["a","b","c"])
        assert c.next()=="a"; assert c.next()=="b"; assert c.next()=="c"; assert c.next() is None
    def test_iter(self): assert list(BacktestClock(["x","y"])) == ["x","y"]
    def test_remaining(self):
        c = BacktestClock(["a","b","c"]); assert c.remaining()==3; c.next(); assert c.remaining()==2
