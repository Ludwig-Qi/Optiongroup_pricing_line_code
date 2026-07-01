from __future__ import annotations
from typing import Iterator, List, Optional

class BacktestClock:
    def __init__(self, timestamps: List[str]):
        self._ts = timestamps; self._i = -1; self._cur = None; self._mx = len(timestamps)-1
    def now(self): return self._cur
    def next(self):
        self._i += 1
        if self._i > self._mx: self._cur = None; return None
        self._cur = self._ts[self._i]; return self._cur
    def is_finished(self): return self._i >= self._mx
    def remaining(self): return max(0, self._mx-self._i)
    def total(self): return len(self._ts)
    def __iter__(self): return self
    def __next__(self):
        ns = self.next()
        if ns is None: raise StopIteration
        return ns
    def __len__(self): return len(self._ts)
