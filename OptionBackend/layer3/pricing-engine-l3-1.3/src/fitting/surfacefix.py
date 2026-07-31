"""
SVI曲面套利修复器 - 使用Black-76定价
"""

import numpy as np
from typing import Tuple, List, Dict, Optional
from datetime import datetime
import logging

from arbitragerepair import constraints, repair
from scipy.stats import norm

from src.models.svi import SVIVolSurface, SVISlice

logger = logging.getLogger(__name__)


class SVISurfaceRepairer:
    """
    使用 arbitragerepair 库修复 SVI 曲面中的套利。
    
    使用 Black-76 模型（期货期权定价），
    因为黄金期权是标的为期货的期权。
    """

    def __init__(
        self,
        use_bid_ask: bool = False,
        verbose: bool = True,
        max_iterations: int = 100,
    ):
        self.use_bid_ask = use_bid_ask
        self.verbose = verbose
        self.max_iterations = max_iterations
        self.normaliser = None
        self.repair_stats = {}

    def repair_surface(
        self,
        surface: SVIVolSurface,
        strikes: np.ndarray,
        expiries: List[datetime],
        rate: float = 0.05,  # 仅用于折现
        bid_spread_pct: float = 0.01,
        ask_spread_pct: float = 0.01,
    ) -> SVIVolSurface:
        """
        修复 SVI 曲面中的套利。
        """
        # 1. 从曲面生成价格数据（使用Black-76）
        logger.info("步骤1: 从SVI曲面生成价格数据 (Black-76)...")
        expiry_list,T, K, C, F, bid, ask = self._prepare_data(
            surface, strikes, expiries, rate,
            bid_spread_pct, ask_spread_pct
        )

        logger.info(f"  生成了 {len(C)} 个期权价格")
        logger.info(f"  到期日: {len(np.unique(T))} 个")
        logger.info(f"  行权价范围: [{K.min():.2f}, {K.max():.2f}]")
        logger.info(f"  远期价格范围: [{F.min():.2f}, {F.max():.2f}]")

        # 2. 检测并修复套利
        logger.info("步骤2: 检测并修复套利...")
        C_fixed, epsilon, repair_info = self._repair_prices(T, K, C, bid, ask, F)

        # 统计修复效果
        n_perturbed = np.sum(np.abs(epsilon) > 1e-8)
        n_effective = np.sum(
            (epsilon > ask_spread_pct * C) | (epsilon < -bid_spread_pct * C)
        )
        logger.info(f"  扰动价格: {n_perturbed} / {len(C)} ({n_perturbed/len(C)*100:.1f}%)")
        logger.info(f"  有效扰动: {n_effective} / {len(C)} ({n_effective/len(C)*100:.1f}%)")
        logger.info(f"  最大调整量: {np.max(np.abs(epsilon)):.4f}")
        forward={}
        for expiry in expiries:
            forward[expiry]=self._get_forward(surface,expiry)
        # 3. 用修复后的价格重新校准SVI
        logger.info("步骤3: 用修复后的价格重新校准SVI曲面...")
        repaired_surface = self._recalibrate_surface(
            surface, K, T, C_fixed, F,forward,rate,expiry_list)

        self.repair_stats = {
            'n_prices': len(C),
            'n_perturbed': n_perturbed,
            'n_effective': n_effective,
            'max_epsilon': np.max(np.abs(epsilon)),
            'mean_epsilon': np.mean(np.abs(epsilon)),
            'repair_info': repair_info,
            'original_surface_as_of': surface.as_of,
        }

        return repaired_surface

    def _prepare_data(
        self,
        surface: SVIVolSurface,
        strikes: np.ndarray,
        expiries: List[datetime],
        rate: float,
        bid_spread_pct: float,
        ask_spread_pct: float,
    ) -> Tuple[np.ndarray,np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        从SVI曲面生成价格数据（使用Black-76模型）。

        对于期货期权，Black-76公式为：
            d1 = [ln(F/K) + 0.5 * σ² * T] / (σ * √T)
            d2 = d1 - σ * √T
            Call = e^(-r*T) * [F * N(d1) - K * N(d2)]

        Args:
            surface: SVI曲面
            strikes: 行权价网格
            expiries: 到期日列表
            rate: 无风险利率（仅用于折现）
            bid_spread_pct: 买价偏移
            ask_spread_pct: 卖价偏移

        Returns:
            expiry:具体到期时间
            T: 年化到期时间
            K: 行权价
            C: 看涨期权价格（已折现）
            F: 远期价格
            bid: 买价
            ask: 卖价
        """
        expiry_list=[]
        T_list = []
        K_list = []
        C_list = []
        F_list = []
        bid_list = []
        ask_list = []

        as_of = surface.as_of

        for expiry in expiries:
            # 计算年化到期时间
            tau = (expiry - as_of).days / 365.25
            if tau <= 0:
                continue

            # 获取该到期日的远期价格
            forward = self._get_forward(surface, expiry)

            # 获取该到期日的SVI切片
            slice_svi = surface._slices.get(expiry)
            if slice_svi is None:
                # 如果不在切片中，尝试插值
                try:
                    slice_svi = surface._interpolate_slice(tau)
                except Exception as e:
                    logger.debug(f"无法插值到期日 {expiry}: {e}")
                    continue

            for strike in strikes:
                # 计算对数在值程度
                k = np.log(strike / forward)

                # 计算隐含波动率
                iv = slice_svi.vol(k)
                if iv <= 0 or iv > 2.0:
                    continue

                # ─── Black-76 定价 ───
                # d1 = [ln(F/K) + 0.5 * σ² * T] / (σ * √T)
                # d2 = d1 - σ * √T
                # Call = e^(-r*T) * [F * N(d1) - K * N(d2)]

                sqrt_tau = np.sqrt(tau)
                d1 = (np.log(forward / strike) + 0.5 * iv**2 * tau) / (iv * sqrt_tau)
                d2 = d1 - iv * sqrt_tau

                # 未折现的期货期权价格（Black-76）
                call_price_undiscounted = forward * norm.cdf(d1) - strike * norm.cdf(d2)

                # 折现到现值（匹配 arbitragerepair 的输入要求）
                discount_factor = np.exp(-rate * tau)
                call_price = call_price_undiscounted * discount_factor

                # 跳过不合理价格
                if call_price <= 0 or call_price > forward * discount_factor:
                    continue

                # 价格合理性检查：不应低于内在价值（折现后）
                intrinsic_value = max(0, forward - strike) * discount_factor
                if call_price < intrinsic_value - 1e-6:
                    # 价格低于内在价值，可能是数值问题，跳过
                    continue
                expiry_list.append(expiry)
                T_list.append(tau)
                K_list.append(strike)
                C_list.append(call_price)
                F_list.append(forward)

                # 生成模拟的bid/ask（基于中间价）
                bid_price = call_price * (1 - bid_spread_pct)
                ask_price = call_price * (1 + ask_spread_pct)
                bid_list.append(max(0, bid_price))
                ask_list.append(ask_price)

        if len(C_list) == 0:
            raise ValueError("未能生成任何有效价格，请检查输入参数")

        return (
            np.array(expiry_list),
            np.array(T_list),
            np.array(K_list),
            np.array(C_list),
            np.array(F_list),
            np.array(bid_list),
            np.array(ask_list),
        )

    def _repair_prices(
        self,
        T: np.ndarray,
        K: np.ndarray,
        C: np.ndarray,
        bid: Optional[np.ndarray],
        ask: Optional[np.ndarray],
        rate:float,
        F: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, np.ndarray, Dict]:
        """
        
        调用 arbitragerepair 检测并修复套利。

        arbitragerepair 的 Normalise 需要 F（远期价格）。
        对于 Black-76，F 就是期货价格。
        """
        # 1. 归一化
        self.normaliser = constraints.Normalise()

        # 如果 F 未提供，从 K 和 C 估算
        if F is None:
            F = self._estimate_forward_from_prices(K, C)

        self.normaliser.fit(T, K, C, F)
        T1, K1, C1 = self.normaliser.transform(T, K, C)

        # 2. 检测套利并构建约束矩阵
        mat_A, vec_b, _, _ = constraints.detect(
            T1, K1, C1,
            verbose=self.verbose
        )

        logger.info(f"  检测到 {mat_A.shape[0]} 个约束条件")

        # 3. 执行修复
        if self.use_bid_ask and bid is not None and ask is not None:
            # 使用bid-ask软约束
            # 注意：bid/ask 也需要归一化到与 C1 相同的尺度
            # 归一化因子：C_norm = C / (F * D)，所以 bid_norm = bid / (F * D)
            D = np.exp(-rate * T)  # 折现因子
            bid1 = bid / (F * D)
            ask1 = ask / (F * D)
            epsilon = repair.l1ba(mat_A, vec_b, C1, bid1, ask1)
        else:
            epsilon = repair.l1(mat_A, vec_b, C1)

        # 4. 反归一化
        _, C_fixed = self.normaliser.inverse_transform(K1, C1 + epsilon)

        # 5. 验证修复结果
        T1_new, K1_new, C1_new = self.normaliser.transform(T, K, C_fixed)
        violations = self._check_constraints(mat_A, vec_b, C1_new)

        info = {
            'n_constraints': mat_A.shape[0],
            'n_violations_after_repair': len(violations),
            'constraints_violated': violations,
            'max_violation': max(
                [vec_b[i] - np.dot(mat_A[i], C1_new) for i in violations]
            ) if violations else 0.0,
        }

        return C_fixed, epsilon, info

    def _check_constraints(
        self,
        mat_A: np.ndarray,
        vec_b: np.ndarray,
        C: np.ndarray,
        tol: float = 1e-6,
    ) -> List[int]:
        """检查哪些约束被违反。"""
        violations = []
        for i in range(mat_A.shape[0]):
            if np.dot(mat_A[i], C) < vec_b[i] - tol:
                violations.append(i)
        return violations

    def _estimate_forward_from_prices(
        self,
        K: np.ndarray,
        C: np.ndarray,
        rate: float = 0.05,
    ) -> np.ndarray:
        """
        从价格估计远期价格（简化方法）。

        实际应用中，应该从市场数据获取。
        """
        # 找到 ATM 附近的行权价（价格约为 K 的中间值）
        # 使用 put-call parity: F ≈ K + (C - P) * e^(r*T)
        # 这里简化：返回接近 K 中值的常数
        median_K = np.median(K)
        
        # 如果 C 中有一个接近 0.5 * median_K 的价格，用它来估计
        # 这里简化处理，实际应该从市场获取
        return np.ones_like(K) * median_K

    def _get_forward(self, surface: SVIVolSurface, expiry: datetime) -> float:
        """从曲面获取远期价格。"""
        if expiry in surface._slices:
            return surface._slices[expiry].forward
        else:
            # 插值
            tau = (expiry - surface.as_of).days / 365.25
            return surface.forward_at(expiry)

    def _recalibrate_surface(
        self,
        original_surface: SVIVolSurface,
        K: np.ndarray,
        T: np.ndarray,
        C_fixed: np.ndarray,
        F: np.ndarray,
        forward:Dict[datetime, float],
        rate:float,
        expiries: List[datetime],
    ) -> SVIVolSurface:
        """
        用修复后的价格重新校准SVI曲面。

        
        """
        from src.fitting.fitting_pipeline import CalibrationPipeline

        calibrator=CalibrationPipeline(original_surface.as_of)
        option_quote=[]
        for k,c,expiry in zip(K,C_fixed,expiries):
            option_quote.append({
            "strike": k,
            "price": c, # 使用中间价
            "expiry": expiry,
            "is_call": True
        })

        print(len(K))
        print(len(C_fixed))
        print(len(expiries))

        print(len(option_quote))

        return calibrator.calibrate_surface(option_quotes=option_quote,forwards=forward,spot=rate)

    def _price_to_iv_black76(
        self,
        K: np.ndarray,
        C: np.ndarray,
        F: np.ndarray,
        tau: float,
        max_iter: int = 100,
    ) -> np.ndarray:
        """
        使用 Black-76 模型从价格反算隐含波动率。

        Black-76 的 IV 求解比 Black-Scholes 更简单，
        因为公式中不包含利率项。
        """
        ivs = np.zeros_like(K, dtype=float)
        
        for i, (k, c, f) in enumerate(zip(K, C, F)):
            if c <= 0:
                ivs[i] = 0.0
                continue

            # 内在价值（折现后，但 Black-76 中折现因子在外部）
            # 由于 C 是折现后的价格，内在价值 = max(F - K, 0) * D
            # 但我们用未折现价格算 IV 更方便
            # 假设 D 已知，但这里我们不知道，所以用近似
            
            # 使用二分法
            low = 0.001
            high = 3.0

            for _ in range(max_iter):
                mid = (low + high) / 2
                sqrt_tau = np.sqrt(tau)
                d1 = (np.log(f / k) + 0.5 * mid**2 * tau) / (mid * sqrt_tau)
                d2 = d1 - mid * sqrt_tau
                price = f * norm.cdf(d1) - k * norm.cdf(d2)

                if abs(price - c) < 1e-6:
                    ivs[i] = mid
                    break
                elif price < c:
                    low = mid
                else:
                    high = mid
            else:
                ivs[i] = (low + high) / 2

        return ivs

    def _calc_mae(
        self,
        slice_svi: SVISlice,
        ks: np.ndarray,
        ivs: np.ndarray,
    ) -> float:
        """计算平均绝对误差。"""
        model_ivs = slice_svi.vol_vectorized(ks)
        return float(np.mean(np.abs(model_ivs - ivs)))