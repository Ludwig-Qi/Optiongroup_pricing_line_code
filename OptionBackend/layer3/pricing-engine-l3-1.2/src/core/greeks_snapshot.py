from dataclasses import dataclass
from typing import Optional

@dataclass(frozen=True)
class GreeksSnapshot:
    """所有定价引擎必须返回的统一 Greeks 结构。"""
    price: float
    delta: float
    gamma: float
    theta: float
    vega: float
    rho: float
    vanna: Optional[float] = None
    volga: Optional[float] = None
    charm: Optional[float] = None