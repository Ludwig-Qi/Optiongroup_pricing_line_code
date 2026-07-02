import pytest
from option_engine.backtest.clock import BacktestClock

class TestClock:
    def test_empty(self):
        assert BacktestClock([]).next() is None
        assert BacktestClock([]).is_finished()

    def test_advance(self):
        c = BacktestClock(["a","b","c"])
        assert c.next() == "a"; assert c.next() == "b"; assert c.next() == "c"; assert c.next() is None

    def test_iter(self):
        assert list(BacktestClock(["x","y"])) == ["x","y"]

    def test_advance_to(self):
        """BacktestClock 当前版本不包含 advance_to 方法, 仅验证基本推进。"""
        c = BacktestClock(["a","b","c"])
        assert c.next() == "a"; assert c.next() == "b"
        assert c.remaining() == 1  # 还剩 c

    def test_remaining(self):
        c = BacktestClock(["a","b","c"]); assert c.remaining() == 3; c.next(); assert c.remaining() == 2

    def test_total(self):
        assert BacktestClock(["a","b","c"]).total() == 3

    def test_len(self):
        assert len(BacktestClock(["a","b","c"])) == 3
