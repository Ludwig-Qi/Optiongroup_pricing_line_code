"""
IV 分析引擎。

基于已有的 VolSurface 和 Black76AnalyticEngine，计算 6 个 IV 分析指标：

1. 30D ATM IV          — 整体波动率温度计
2. IV Rank / Percentile — 当前 IV 在历史中的位置（引擎内部自动积累历史）
3. ATM Term Structure  — 不同期限的 ATM IV 曲线
4. Smile / Skew        — 25Δ Risk Reversal + 25Δ Butterfly
5. IV vs Realized Vol  — 隐含波动率与已实现波动率对比
6. Volatility Cone     — 当前 IV 在历史 RV 分位锥上的位置

支持 streaming（update_surface + analyze）和历史批量分析。
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import numpy as np

from src.core.surface import VolSurface
from src.core.instrument import VanillaOption, OptionType
from src.models.black76 import Black76AnalyticEngine


# ═══════════════════════════════════════════════
# 输出数据结构
# ═══════════════════════════════════════════════

@dataclass(frozen=True)
class IVAnalysisSnapshot:
    """
    一次 IV 分析的全部指标结果（不可变）。

    指标 1/3/4 仅依赖 VolSurface，总是可用。
    指标 2 依赖引擎内部累积的历史 30D ATM IV，冷启动时返回 None。
    指标 5/6 依赖外部传入的 log_returns，为 None 时对应字段也为 None。
    """

    underlying: str
    as_of: datetime

    # 指标1: 30天 ATM IV
    atm_iv_30d: float

    # 指标2: IV Rank / Percentile / Z-score（冷启动时 None）
    iv_rank: Optional[float] = None
    iv_percentile: Optional[float] = None
    iv_zscore: Optional[float] = None

    # 指标3: ATM Term Structure {tenor_days: iv}
    atm_term_structure: Dict[int, float] = field(default_factory=dict)

    # 指标4: Smile / Skew（对 30D 到期日）
    rr_25: Optional[float] = None
    bf_25: Optional[float] = None
    smile_curve: Optional[Dict[str, List[float]]] = None  # {"log_moneyness": [...], "iv": [...]}

    # 指标5: IV vs RV {window_days: spread_or_ratio}
    iv_rv_spreads: Optional[Dict[int, float]] = None
    iv_rv_ratios: Optional[Dict[int, float]] = None

    # 指标6: Volatility Cone {horizon_days: {"10%": ..., "25%": ..., ...}}
    vol_cone: Optional[Dict[int, Dict[str, float]]] = None
    cone_position: Optional[str] = None


# ═══════════════════════════════════════════════
# IV 分析引擎
# ═══════════════════════════════════════════════

class IVAnalysisEngine:
    """
    IV 分析引擎。

    依赖于一个 VolSurface 和一个 Black76AnalyticEngine（内部创建）。
    支持通过 update_surface() 更新曲面引用。

    内部自动累积每次 analyze() 产出的 30D ATM IV 到 _iv_history，
    用于指标 2 的计算。历史长度通过 max_history 控制（默认 252）。

    指标 5/6 需要的 log_returns 由调用方外部维护并通过 analyze() 传入。
    """

    _TENORS_DAYS = (7, 14, 21, 30, 45, 60, 90, 180)
    _RV_WINDOWS = (5, 10, 20, 30, 60)
    _CONE_HORIZONS = (5, 10, 20, 30, 60, 90)
    _MIN_HISTORY = 5
    _IV_MIN = 0.001   # 低于 0.1% 的 IV 视为异常
    _IV_MAX = 5.0     # 高于 500% 的 IV 视为异常

    def __init__(
        self,
        surface: VolSurface,
        rate: float = 0.03,
        max_history: int = 252,
        annual_factor: float = 252.0,
    ):
        """
        Args:
            surface: 初始波动率曲面
            rate: 无风险利率（默认 3%）
            max_history: 内部 IV 历史最大保留长度（默认 252）
            annual_factor: 年化因子（日度数据=252，周度=52，月度=12，小时=(交易小时×252)）
        """
        self._surface = surface
        self._rate = rate
        self._max_history = max_history
        self._annual_factor = annual_factor
        self._pricing_engine = Black76AnalyticEngine(rate=rate)
        self._iv_history: List[float] = []

    # ── 公开接口 ──

    def update_surface(self, surface: VolSurface) -> None:
        """更新曲面引用。"""
        self._surface = surface

    @property
    def surface(self) -> VolSurface:
        return self._surface

    @property
    def iv_history(self) -> List[float]:
        """返回内部 IV 历史的只读副本。"""
        return self._iv_history.copy()

    def analyze(
        self,
        log_returns: Optional[np.ndarray] = None,
        force_partial: bool = False,
    ) -> IVAnalysisSnapshot:
        """
        计算全部 6 个 IV 分析指标。

        调用后自动将本次 30D ATM IV 追加到内部历史缓冲区（在指标 2 计算之后）。

        Args:
            log_returns: 标的对数收益率 r_t = ln(P_t/P_{t-1})，shape (N,)。
                         为 None 时指标5/6 返回 None。
            force_partial: 历史数据不足时是否强制用已有数据部分计算。

        Returns:
            IVAnalysisSnapshot（frozen，不可变）
        """
        surface = self._surface

        # 指标1: 30D ATM IV
        atm_iv_30d = self._atm_iv_at_tenor(surface, 30)

        # NaN 拦截：曲面异常返回 NaN 时直接报错，防止污染下游
        if np.isnan(atm_iv_30d):
            raise ValueError(
                f"30D ATM IV 为 NaN，曲面可能异常 "
                f"(underlying={surface.underlying}, as_of={surface.as_of})"
            )

        # 指标2: IV Rank / Percentile / Z-score（基于入库前的历史，不含当前值）
        rank, pct, z = self._compute_iv_rank(atm_iv_30d, force_partial)

        # 计算完 rank 后再入库，避免"自己跟自己比"导致冷启动百分位恒为 100%
        if self._IV_MIN <= atm_iv_30d <= self._IV_MAX:
            self._iv_history.append(atm_iv_30d)
            if len(self._iv_history) > self._max_history:
                self._iv_history = self._iv_history[-self._max_history:]

        # 指标3: ATM Term Structure
        term = self._compute_atm_term_structure(surface)

        # 指标4: Smile / Skew
        rr, bf, smile = self._compute_smile_skew(surface)

        # 指标5: IV vs RV
        spreads, ratios = None, None
        if log_returns is not None and len(log_returns) > 0:
            spreads, ratios = self._compute_iv_vs_rv(atm_iv_30d, log_returns, force_partial)

        # 指标6: Volatility Cone
        cone, position = None, None
        if log_returns is not None and len(log_returns) > 0:
            cone, position = self._compute_vol_cone(atm_iv_30d, log_returns, force_partial)

        return IVAnalysisSnapshot(
            underlying=surface.underlying,
            as_of=surface.as_of,
            atm_iv_30d=atm_iv_30d,
            iv_rank=rank,
            iv_percentile=pct,
            iv_zscore=z,
            atm_term_structure=term,
            rr_25=rr,
            bf_25=bf,
            smile_curve=smile,
            iv_rv_spreads=spreads,
            iv_rv_ratios=ratios,
            vol_cone=cone,
            cone_position=position,
        )

    # ═══════════════════════════════════════════════
    # 指标1 & 指标3: ATM IV at Target Tenor
    # 复用 SVIVolSurface.atm_vol() 已有的 SVI 参数插值（≥3切片 PCHIP，2切片线性）
    # ═══════════════════════════════════════════════

    def _atm_iv_at_tenor(self, surface: VolSurface, tenor_days: int) -> float:
        """
        获取目标期限（天）处的 ATM IV。

        复用 VolSurface.atm_vol() 内部插值——不需要自己写线性插值。
        forward 参数传 0.0：ATM 定义 k=0，SVISlice.atm_vol() 不依赖 forward。

        Raises:
            ValueError: 目标到期日超出曲面范围，无法插值。
        """
        target_expiry = surface.as_of + timedelta(days=tenor_days)
        try:
            return surface.atm_vol(forward=0.0, expiry=target_expiry)
        except Exception as e:
            raise ValueError(
                f"无法计算 tenor={tenor_days}d 的 ATM IV "
                f"(as_of={surface.as_of.date()}, target={target_expiry.date()})"
            ) from e

    # ═══════════════════════════════════════════════
    # 指标2: IV Rank / Percentile / Z-score
    # ═══════════════════════════════════════════════

    def _compute_iv_rank(
        self, iv_now: float, force_partial: bool
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        """基于内部 _iv_history（30D ATM IV 序列）计算 iv_now（当前 30D ATM IV）的位置指标。"""
        history = np.array(self._iv_history, dtype=float)

        if len(history) < self._MIN_HISTORY and not (force_partial and len(history) >= 2):
            return None, None, None

        iv_min = float(np.min(history))
        iv_max = float(np.max(history))
        iv_mean = float(np.mean(history))
        iv_std = float(np.std(history, ddof=1))

        rank = ((iv_now - iv_min) / (iv_max - iv_min) * 100.0) if iv_max > iv_min else 50.0
        pct = (float(np.mean(history < iv_now)) + 0.5 * float(np.mean(history == iv_now))) * 100.0
        z = ((iv_now - iv_mean) / iv_std) if iv_std > 1e-12 else 0.0

        return rank, pct, z

    # ═══════════════════════════════════════════════
    # 指标3: ATM Term Structure
    # ═══════════════════════════════════════════════

    def _compute_atm_term_structure(
        self, surface: VolSurface, tenors: Tuple[int, ...] = None
    ) -> Dict[int, float]:
        if tenors is None:
            tenors = self._TENORS_DAYS
        return {d: self._atm_iv_at_tenor(surface, d) for d in tenors}

    # ═══════════════════════════════════════════════
    # 指标4: Smile / Skew (RR25 & BF25)
    # ═══════════════════════════════════════════════

    def _compute_smile_skew(
        self, surface: VolSurface, delta_target: float = 0.25
    ) -> Tuple[Optional[float], Optional[float], Optional[Dict[str, List[float]]]]:
        """
        对 30D 到期日计算：
        1. Smile 曲线（IV vs log-moneyness）
        2. RR25（25Δ Risk Reversal）
        3. BF25（25Δ Butterfly）
        """
        target_expiry = surface.as_of + timedelta(days=30)
        F = surface.forward_at(target_expiry)

        # Smile 曲线：在 forward 周围采样 100 个 strike
        K_min, K_max = F * 0.7, F * 1.3
        Ks = np.linspace(K_min, K_max, 100)
        xs = np.log(Ks / F)
        ivs = np.array([surface.vol(K, target_expiry) for K in Ks])
        smile_curve = {"log_moneyness": xs.tolist(), "iv": ivs.tolist()}

        # RR25 & BF25
        iv_25d_call = self._find_strike_for_delta(
            surface, target_expiry, F, delta_target, is_call=True
        )
        iv_25d_put = self._find_strike_for_delta(
            surface, target_expiry, F, delta_target, is_call=False
        )

        if iv_25d_call is None or iv_25d_put is None:
            return None, None, smile_curve

        atm_iv = surface.atm_vol(0.0, target_expiry)
        rr = iv_25d_call - iv_25d_put
        bf = (iv_25d_call + iv_25d_put) / 2.0 - atm_iv

        return rr, bf, smile_curve

    def _find_strike_for_delta(
        self,
        surface: VolSurface,
        expiry: datetime,
        forward: float,
        target_delta: float,
        is_call: bool,
        max_iter: int = 50,
        tol: float = 1e-4,
    ) -> Optional[float]:
        """
        二分法反解：找到 Black-76 delta == target_delta 的 strike，
        返回该 strike 处的曲面 IV。

        Black-76 delta 关于 K 严格单调：
        - Call:  K↑ → delta↓
        - Put:   K↑ → delta↓（数值更负，|delta|↑）

        每次迭代 sigma 从 surface.vol(K_mid, expiry) 动态获取，
        保证曲面 smile 曲率被正确纳入。
        """
        K_low = forward * 0.3
        K_high = forward * 3.0

        for _ in range(max_iter):
            K_mid = (K_low + K_high) / 2.0

            try:
                sigma = surface.vol(K_mid, expiry)
            except (ValueError, Exception):
                # 曲面在 K_mid 处无法插值，缩小区间继续搜索而非直接放弃
                shrink = (K_high - K_low) * 0.01
                K_low += shrink
                K_high -= shrink
                if K_low >= K_high:
                    return None
                continue

            if sigma <= 0:
                return None

            opt_type = OptionType.CALL if is_call else OptionType.PUT
            instrument = VanillaOption(
                strike=K_mid,
                expiry=expiry,
                option_type=opt_type,
                underlying=surface.underlying,
            )
            market_data = {
                "forward": forward,
                "volatility": sigma,
                "rate": self._rate,
            }
            try:
                greeks = self._pricing_engine.calculate(instrument, market_data, surface)
            except Exception:
                return None

            computed_delta = greeks.delta

            if abs(abs(computed_delta) - target_delta) < tol:
                return sigma

            if is_call:
                if computed_delta > target_delta:
                    K_low = K_mid
                else:
                    K_high = K_mid
            else:
                # put delta 为负数，用绝对值与 target_delta 比较
                if abs(computed_delta) > target_delta:
                    K_high = K_mid
                else:
                    K_low = K_mid

        K_final = (K_low + K_high) / 2.0
        try:
            sigma_final = surface.vol(K_final, expiry)
        except (ValueError, Exception):
            return None

        # 末段校验：确保 K_final 处的 delta 确实收敛到目标附近
        opt_type = OptionType.CALL if is_call else OptionType.PUT
        instrument = VanillaOption(
            strike=K_final, expiry=expiry, option_type=opt_type,
            underlying=surface.underlying,
        )
        market_data = {"forward": forward, "volatility": sigma_final, "rate": self._rate}
        try:
            final_greeks = self._pricing_engine.calculate(instrument, market_data, surface)
        except Exception:
            return None
        if abs(abs(final_greeks.delta) - target_delta) > tol * 10:
            return None  # 迭代未收敛，拒绝返回错误数据
        return sigma_final

    # ═══════════════════════════════════════════════
    # 指标5: IV vs Realized Vol
    # ═══════════════════════════════════════════════

    def _compute_iv_vs_rv(
        self,
        iv_30d: float,
        log_returns: np.ndarray,
        force_partial: bool,
        windows: Tuple[int, ...] = None,
    ) -> Tuple[Dict[int, Optional[float]], Dict[int, Optional[float]]]:
        """计算 IV vs RV 的 Spread 和 Ratio。iv_30d 通常为 30D ATM IV（调用方传入 atm_iv_30d）。"""
        if windows is None:
            windows = self._RV_WINDOWS

        spreads: Dict[int, Optional[float]] = {}
        ratios: Dict[int, Optional[float]] = {}

        for w in windows:
            rv = self._realized_vol(log_returns, w, force_partial)
            if rv is None:
                spreads[w] = None
                ratios[w] = None
            else:
                spreads[w] = iv_30d - rv
                ratios[w] = (iv_30d / rv) if rv > 1e-12 else None

        return spreads, ratios

    # ═══════════════════════════════════════════════
    # 指标6: Volatility Cone
    # ═══════════════════════════════════════════════

    def _compute_vol_cone(
        self,
        iv_30d: float,
        log_returns: np.ndarray,
        force_partial: bool,
        horizons: Tuple[int, ...] = None,
        percentiles: Tuple[float, ...] = (10, 25, 50, 75, 90),
    ) -> Tuple[Optional[Dict[int, Dict[str, float]]], Optional[str]]:
        """构建波动率锥。iv_30d 通常为 30D ATM IV（调用方传入 atm_iv_30d）。"""
        if horizons is None:
            horizons = self._CONE_HORIZONS

        cone: Dict[int, Dict[str, float]] = {}

        for h in horizons:
            rv_series = self._rolling_rv_series(log_returns, h)
            if rv_series is None or len(rv_series) < 2:
                continue  # 数据不够 → 跳过该 horizon，不在 cone 中留 NaN 占位
            cone[h] = {}
            for p in percentiles:
                cone[h][f"{int(p)}%"] = float(np.percentile(rv_series, p))

        position = self._describe_cone_position(iv_30d, cone.get(30, {}))
        return cone, position

    # ═══════════════════════════════════════════════
    # 辅助：已实现波动率计算
    # ═══════════════════════════════════════════════

    def _realized_vol(
        self, log_returns: np.ndarray, window: int, force_partial: bool
    ) -> Optional[float]:
        n = len(log_returns)
        if n < window:
            if force_partial and n >= 2:
                return float(np.std(log_returns, ddof=1) * np.sqrt(self._annual_factor))
            return None
        recent = log_returns[-window:]
        return float(np.std(recent, ddof=1) * np.sqrt(self._annual_factor))

    def _rolling_rv_series(
        self, log_returns: np.ndarray, window: int
    ) -> Optional[np.ndarray]:
        """用滑动窗口向量化计算滚动已实现波动率序列。"""
        n = len(log_returns)
        if n < window:
            return None
        # sliding_window_view 创建 (n-window+1, window) 视图，不复制数据
        from numpy.lib.stride_tricks import sliding_window_view
        windows = sliding_window_view(log_returns, window_shape=window)
        rv = np.std(windows, axis=1, ddof=1) * np.sqrt(self._annual_factor)
        return rv

    def _describe_cone_position(
        self, iv: float, cone_30d: Dict[str, float]
    ) -> Optional[str]:
        """判断当前 IV 在 30D horizon 锥上的位置。"""
        thresholds = []
        for key, val in cone_30d.items():
            if not np.isnan(val):
                thresholds.append((float(key.rstrip("%")), val))
        if not thresholds:
            return None

        thresholds.sort(key=lambda x: x[0])  # 按分位数标签排序（天然单调，与按值排序等价）

        if iv < thresholds[0][1]:
            return f"低于{int(thresholds[0][0])}%分位，极低位"

        for i in range(len(thresholds) - 1):
            pct_low, val_low = thresholds[i]
            pct_high, val_high = thresholds[i + 1]
            if val_low <= iv < val_high:
                return f"{int(pct_low)}%-{int(pct_high)}%分位之间"

        return f"高于{int(thresholds[-1][0])}%分位，极高位"
