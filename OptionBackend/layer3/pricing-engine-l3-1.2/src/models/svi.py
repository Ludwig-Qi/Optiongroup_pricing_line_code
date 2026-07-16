"""
SVI 波动率曲面实现。

支持两种构造方式：
1. 直接给定参数
2. 从市场数据拟合（由 calibration 模块调用）

所有核心计算使用 NumPy 向量化，支持逐点和批量查询。
"""

from datetime import datetime
from typing import Dict, Optional, Tuple

import numpy as np
from scipy.interpolate import PchipInterpolator, interp1d

from src.core.surface import VolSurface


# ═══════════════════════════════════════════════
# SVI 单切片：某一到期日上的微笑曲线
# ═══════════════════════════════════════════════

class SVISlice:
    """
    单个到期日的 SVI 微笑曲线。

    参数化：w(k) = a + b * (rho * (k - m) + sqrt((k - m)^2 + sigma^2))
    """

    def __init__(
        self,
        a: float,
        b: float,
        rho: float,
        m: float,
        sigma: float,
        tau: float,         # 年化剩余到期时间
        forward: float,     # 该到期日对应的远期价格
    ):
        self.a = a
        self.b = b
        self.rho = rho
        self.m = m
        self.sigma = sigma
        self.tau = tau
        self.forward = forward

        self._validate()

    def _validate(self):
        """SVI 参数约束检查。"""
        if self.b < 0:
            raise ValueError(f"b must be >= 0, got {self.b}")
        if not -1 <= self.rho <= 1:
            raise ValueError(f"rho must be in [-1, 1], got {self.rho}")
        if self.sigma <= 0:
            raise ValueError(f"sigma must be > 0, got {self.sigma}")
        if self.tau <= 0:
            raise ValueError(f"tau must be > 0, got {self.tau}")

    # ── 核心计算 ──

    def total_variance(self, k: np.ndarray) -> np.ndarray:
        """
        计算对数在值程度 k 处的总方差 w(k)。

        Args:
            k: 对数在值程度，k = log(K/F)，标量或数组

        Returns:
            总方差 w(k)
        """
        k = np.asarray(k, dtype=float)
        k_minus_m = k - self.m
        sqrt_term = np.sqrt(k_minus_m ** 2 + self.sigma ** 2)
        return self.a + self.b * (self.rho * k_minus_m + sqrt_term)

    def vol(self, k: float) -> float:
        """
        给定对数在值程度，返回 Black 隐含波动率。

        Args:
            k: 对数在值程度

        Returns:
            隐含波动率 σ_BS = sqrt(w(k) / tau)
        """
        w = self.total_variance(np.array([k]))[0]
        if w <= 0:
            return 0.0
        return float(np.sqrt(w / self.tau))

    def vol_vectorized(self, k: np.ndarray) -> np.ndarray:
        """向量化版本。"""
        w = self.total_variance(k)
        w = np.maximum(w, 0.0)  # 防御性截断
        return np.sqrt(w / self.tau)

    def atm_vol(self) -> float:
        """ATM 波动率（k=0 处）。"""
        return self.vol(0.0)


# ═══════════════════════════════════════════════
# SVI 曲面：多个切片在 τ 维度上的组合
# ═══════════════════════════════════════════════

class SVIVolSurface(VolSurface):
    """
    SVI 波动率曲面。

    内部持有一组 SVISlice，分别对应不同的到期日。
    到期日之间的查询通过对切片参数插值实现。
    到期日之外的查询使用最近切片外推（或由 domain 限制）。
    """

    def __init__(
        self,
        underlying: str,
        as_of: datetime,
        slices: Dict[datetime, SVISlice],
        extrapolate: str = "flat",  # "flat" | "linear" | "none"
    ):
        """
        Args:
            underlying: 底层代码
            as_of: 快照时刻
            slices: {到期日: SVISlice} 映射
            extrapolate: 域外外推策略
                - "flat": 使用最近切片恒定外推
                - "linear": 线性外推切片参数
                - "none": 域外抛错
        """
        if not slices:
            raise ValueError("slices must be non-empty")

        super().__init__(underlying, as_of)
        self._slices = slices
        self._extrapolate = extrapolate

        # 到期日按时间排序，建立查询索引
        self._sorted_expiries = sorted(slices.keys())
        self._sorted_taus = np.array([
            slices[t].tau for t in self._sorted_expiries
        ])
        self._sorted_forwards = np.array([
            slices[t].forward for t in self._sorted_expiries
        ])

        # 为每个 SVI 参数建立插值器（用于 τ 维度连续化）
        self._interpolators = self._build_interpolators()

    def _build_interpolators(self) -> Dict[str, PchipInterpolator]:
        """
        对五个 SVI 参数 (a,b,rho,m,sigma) 各建一个 PCHIP 插值器。

        PCHIP 保持单调性，避免插值引入额外振荡。
        """
        params = {
            'a': np.array([self._slices[t].a for t in self._sorted_expiries]),
            'b': np.array([self._slices[t].b for t in self._sorted_expiries]),
            'rho': np.array([self._slices[t].rho for t in self._sorted_expiries]),
            'm': np.array([self._slices[t].m for t in self._sorted_expiries]),
            'sigma': np.array([self._slices[t].sigma for t in self._sorted_expiries]),
        }

        interpolators = {}
        for name, values in params.items():
            if len(self._sorted_taus) >= 3:
                # 3 个点及以上用 PCHIP（保单调的三次插值）
                interpolators[name] = PchipInterpolator(
                    self._sorted_taus, values, extrapolate=False
                )
            else:
                # 2 个点用线性插值
                interpolators[name] = interp1d(
                    self._sorted_taus, values,
                    kind='linear', fill_value='extrapolate'
                )

        return interpolators

    def _tau(self, expiry: datetime) -> float:
        """计算从 as_of 到 expiry 的年化时间。"""
        days = (expiry - self._as_of).total_seconds() / 86400.0
        return max(days / 365.25, 1e-6)

    def _interpolate_slice(self, tau: float) -> SVISlice:
        """
        在 SVI 参数空间中插值，返回目标 τ 处的虚拟切片。
        """
        params = {}
        for name, interp in self._interpolators.items():
            try:
                val = float(interp(tau))
                if np.isnan(val):
                    raise ValueError
            except ValueError:
                # 超出插值域 → 用最近边界值
                if tau <= self._sorted_taus[0]:
                    val = float(self._slices[self._sorted_expiries[0]].__getattribute__(name))
                else:
                    val = float(self._slices[self._sorted_expiries[-1]].__getattribute__(name))
            params[name] = val

        # τ 维度的远期价格同样插值
        fwd_interp = interp1d(
            self._sorted_taus, self._sorted_forwards,
            kind='linear', fill_value='extrapolate'
        )
        forward = float(fwd_interp(tau))

        return SVISlice(
            a=params['a'], b=params['b'], rho=params['rho'],
            m=params['m'], sigma=params['sigma'],
            tau=tau, forward=forward,
        )

    # ── VolSurface 接口实现 ──

    def vol(self, strike: float, expiry: datetime) -> float:
        tau = self._tau(expiry)
        forward = self.forward_at(expiry)
        k = np.log(strike / forward)

        # 检查是否精确命中某个已有切片
        for exp, slc in self._slices.items():
            if abs((exp - expiry).days) < 1:  # 同日视为命中
                return slc.vol(k)

        # 否则插值
        virtual_slice = self._interpolate_slice(tau)
        return virtual_slice.vol(k)

    def vol_vectorized(
        self, strikes: np.ndarray, expiries: np.ndarray
    ) -> np.ndarray:
        """
        向量化查询。策略：
        1. 按到期日分组
        2. 同组内对数在值程度批量计算
        3. 拼接结果
        """
        strikes = np.asarray(strikes, dtype=float)
        expiries = np.asarray(expiries)

        results = np.empty(len(strikes), dtype=float)

        # 按唯一到期日分组
        unique_expiries = sorted(set(expiries))
        for expiry in unique_expiries:
            mask = expiries == expiry
            tau = self._tau(expiry)
            forward = self.forward_at(expiry)
            ks = np.log(strikes[mask] / forward)

            # 查找或插值切片
            slice_matched = None
            for exp, slc in self._slices.items():
                if abs((exp - expiry).days) < 1:
                    slice_matched = slc
                    break

            if slice_matched is not None:
                results[mask] = slice_matched.vol_vectorized(ks)
            else:
                virtual = self._interpolate_slice(tau)
                results[mask] = virtual.vol_vectorized(ks)

        return results

    def vol_grid(
        self,
        strikes: np.ndarray,
        expiries: np.ndarray,
    ) -> np.ndarray:
        strikes = np.asarray(strikes, dtype=float)
        expiries = np.asarray(expiries)
        grid = np.empty((len(strikes), len(expiries)), dtype=float)

        for j, expiry in enumerate(expiries):
            tau = self._tau(expiry)
            forward = self.forward_at(expiry)
            ks = np.log(strikes / forward)

            slice_matched = None
            for exp, slc in self._slices.items():
                if abs((exp - expiry).days) < 1:
                    slice_matched = slc
                    break

            if slice_matched is not None:
                grid[:, j] = slice_matched.vol_vectorized(ks)
            else:
                virtual = self._interpolate_slice(tau)
                grid[:, j] = virtual.vol_vectorized(ks)

        return grid

    def domain(self) -> Tuple[Tuple[float, float], Tuple[datetime, datetime]]:
        k_min = float('inf')
        k_max = float('-inf')
        for slc in self._slices.values():
            f = slc.forward
            # 用 ±3σ 估计合理的 K 范围
            vol_atm = slc.atm_vol()
            k_min = min(k_min, f * np.exp(-3 * vol_atm * np.sqrt(slc.tau)))
            k_max = max(k_max, f * np.exp(+3 * vol_atm * np.sqrt(slc.tau)))
        return (
            (k_min, k_max),
            (self._sorted_expiries[0], self._sorted_expiries[-1]),
        )

    def atm_vol(self, forward: float, expiry: datetime) -> float:
        tau = self._tau(expiry)
        for exp, slc in self._slices.items():
            if abs((exp - expiry).days) < 1:
                return slc.atm_vol()
        virtual = self._interpolate_slice(tau)
        return virtual.atm_vol()

    def forward_at(self, expiry: datetime) -> float:
        """查询某个到期日的远期价格（线性插值）。"""
        tau = self._tau(expiry)
        if tau <= self._sorted_taus[0]:
            return self._sorted_forwards[0]
        if tau >= self._sorted_taus[-1]:
            return self._sorted_forwards[-1]
        fwd_interp = interp1d(
            self._sorted_taus, self._sorted_forwards, kind='linear'
        )
        return float(fwd_interp(tau))

    # ── 工厂方法：从校准参数数组构建 ──

    @classmethod
    def from_params_grid(
        cls,
        underlying: str,
        as_of: datetime,
        expiries: list[datetime],
        taus: list[float],
        forwards: list[float],
        params_matrix: np.ndarray,  # shape (n_expiries, 5)
    ) -> "SVIVolSurface":
        """
        从校准参数矩阵直接构建曲面。

        Args:
            params_matrix: 每行 [a, b, rho, m, sigma]
        """
        slices = {}
        for i, expiry in enumerate(expiries):
            a, b, rho, m, sigma = params_matrix[i]
            slices[expiry] = SVISlice(
                a=a, b=b, rho=rho, m=m, sigma=sigma,
                tau=taus[i], forward=forwards[i],
            )
        return cls(underlying, as_of, slices)

    def to_params_matrix(self) -> np.ndarray:
        """将当前曲面导出为参数矩阵，便于持久化。"""
        n = len(self._sorted_expiries)
        mat = np.empty((n, 5), dtype=float)
        for i, t in enumerate(self._sorted_expiries):
            slc = self._slices[t]
            mat[i] = [slc.a, slc.b, slc.rho, slc.m, slc.sigma]
        return mat
    

    @property
    def expiry_list(self) -> list[datetime]:
        return self._sorted_expiries.copy()

    @property
    def tau_list(self) -> np.ndarray:
        return self._sorted_taus.copy()

    @property
    def forward_list(self) -> np.ndarray:
        return self._sorted_forwards.copy()
