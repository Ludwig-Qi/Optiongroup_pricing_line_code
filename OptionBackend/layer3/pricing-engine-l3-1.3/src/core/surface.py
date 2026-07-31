"""
波动率曲面抽象接口。

定义 L3 层对波动率曲面的统一查询契约。所有具体实现
（SVI, SSVI, 网格插值等）必须实现此接口。
"""

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional, Tuple

import numpy as np


class VolSurface(ABC):
    """
    波动率曲面抽象基类。

    一个曲面代表某一底层资产在某一时刻的完整波动率信息。
    查询接口接受 (行权价, 到期日) → 返回隐含波动率。

    设计决定：
    - 到期日使用 datetime 而非年化 τ，避免调用方自己折算日期计数惯例
    - 行权价使用绝对价格而非对数在值程度，由实现层决定内部归一化方式
    - 支持逐点和批量两种查询模式
    """

    def __init__(self, underlying: str, as_of: datetime):
        """
        Args:
            underlying: 底层资产代码，如 "510050"
            as_of: 曲面快照时刻
        """
        self._underlying = underlying
        self._as_of = as_of

    # ── 只读属性 ──
    @property
    def underlying(self) -> str:
        return self._underlying

    @property
    def as_of(self) -> datetime:
        return self._as_of

    # ── 核心查询接口 ──

    @abstractmethod
    def vol(self, strike: float, expiry: datetime) -> float:
        """
        逐点查询：给定 (K, T)，返回 Black 隐含波动率。

        Args:
            strike: 行权价（绝对价格）
            expiry: 到期日

        Returns:
            隐含波动率（小数，如 0.20 表示 20%）

        Raises:
            ValueError: 若 (K, T) 超出曲面定义域
        """
        ...

    @abstractmethod
    def vol_vectorized(
        self, strikes: np.ndarray, expiries: np.ndarray
    ) -> np.ndarray:
        """
        向量化批量查询。

        Args:
            strikes: 行权价数组，shape (N,)
            expiries: 到期日数组，shape (N,)，逐元素对应

        Returns:
            隐含波动率数组，shape (N,)
        """
        ...

    @abstractmethod
    def vol_grid(
        self,
        strikes: np.ndarray,
        expiries: np.ndarray,
    ) -> np.ndarray:
        """
        网格查询：返回完整的 strikes × expiries 矩阵。

        Args:
            strikes: 行权价网格，shape (M,)
            expiries: 到期日网格，shape (N,)

        Returns:
            波动率矩阵，shape (M, N)
        """
        ...

    # ── 曲面元信息 ──

    @abstractmethod
    def domain(self) -> Tuple[Tuple[float, float], Tuple[datetime, datetime]]:
        """
        返回曲面有效定义域。

        Returns:
            ((K_min, K_max), (T_min, T_max))
        """
        ...

    @abstractmethod
    def atm_vol(self, forward: float, expiry: datetime) -> float:
        """
        给定远期价格和到期日，返回 ATM 波动率。

        Args:
            forward: 远期价格
            expiry: 到期日

        Returns:
            ATM 隐含波动率
        """
        ...

    @abstractmethod
    def forward_at(self, expiry: datetime) -> float:
        """
        查询某到期日对应的远期价格。

        Args:
            expiry: 到期日

        Returns:
            远期价格
        """
        ...
