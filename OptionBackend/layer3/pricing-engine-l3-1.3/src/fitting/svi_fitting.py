
import numpy as np
from scipy.optimize import minimize, differential_evolution
from scipy.optimize import Bounds
from typing import List, Tuple, Optional
from src.models.svi import SVISlice

class SVICalibrator:
    """从市场IV散点拟合SVI参数"""
    
    def __init__(self, 
                 verbose: bool = False,
                 max_iterations: int = 1000,
                 use_global_opt: bool = True):
        self.verbose = verbose
        self.max_iterations = max_iterations
        self.use_global_opt = use_global_opt
    
    def calibrate_slice(
        self,
        market_ivs: List[Tuple[float, float]],  # [(k, iv), ...]
        tau: float,
        forward: float,
        initial_guess: Optional[np.ndarray] = None
    ) -> SVISlice:
        """
        从市场IV散点拟合单个到期日的SVI参数
        
        Args:
            market_ivs: 市场IV点，每个点为 (log_strike, iv)
            tau: 年化到期时间
            forward: 远期价格
            initial_guess: 初始参数 [a, b, rho, m, sigma]
        
        Returns:
            拟合好的SVISlice
        """
        if len(market_ivs) < 5:
            raise ValueError(f"Need at least 5 market IV points, got {len(market_ivs)}")
        
        # 分离k和iv
        ks = np.array([point[0] for point in market_ivs])
        ivs = np.array([point[1] for point in market_ivs])
        
        # 总方差：w = iv^2 * tau
        ws = ivs ** 2 * tau
        
        # 设置参数边界（防止无套利约束）
        bounds = self._get_parameter_bounds(ks, ws)
        
        # 初始猜测
        if initial_guess is None:
            initial_guess = self._get_initial_guess(ks, ws)
        
        # 优化
        if self.use_global_opt:
            # 先用全局优化找到好的起点
            result_global = differential_evolution(
                self._objective,
                bounds=bounds,
                args=(ks, ws),
                maxiter=100,
                seed=42
            )
            initial_guess = result_global.x
        
        # 再用局部优化精细调整
        result = minimize(
            self._objective,
            initial_guess,
            args=(ks, ws),
            method='L-BFGS-B',
            bounds=bounds,
            options={'maxiter': self.max_iterations, 'disp': self.verbose}
        )
        
        if not result.success:
            print(f"Warning: Optimization did not converge: {result.message}")
        
        a, b, rho, m, sigma = result.x
        
        # 创建SVI切片
        return SVISlice(
            a=a, b=b, rho=rho, m=m, sigma=sigma,
            tau=tau, forward=forward
        )
    
    def _objective(self, params: np.ndarray, ks: np.ndarray, ws: np.ndarray) -> float:
        """
        目标函数：加权最小二乘误差
        
        SVI公式: w(k) = a + b * (rho * (k-m) + sqrt((k-m)^2 + sigma^2))
        """
        a, b, rho, m, sigma = params
        
        # SVI总方差
        k_minus_m = ks - m
        sqrt_term = np.sqrt(k_minus_m ** 2 + sigma ** 2)
        w_svi = a + b * (rho * k_minus_m + sqrt_term)
        
        # 确保总方差为正
        w_svi = np.maximum(w_svi, 1e-8)
        
        # 加权误差（ATM附近权重更高）
        weights = self._compute_weights(ks)
        error = weights * (w_svi - ws) ** 2
        
        # 添加惩罚项：防止参数超出合理范围
        penalty = self._penalty_function(a, b, rho, m, sigma)
        
        return np.sum(error) + penalty
    
    def _compute_weights(self, ks: np.ndarray) -> np.ndarray:
        """计算权重：ATM附近权重更高"""
        # 使用高斯权重，中心在0附近
        weights = np.exp(-ks ** 2 / (2 * 0.1 ** 2))
        return weights / np.sum(weights)
    
    def _penalty_function(self, a: float, b: float, rho: float, m: float, sigma: float) -> float:
        """参数惩罚项，防止极端值"""
        penalty = 0.0
        
        # a应该为正且合理
        if a < 0:
            penalty += 10 * (-a) ** 2
        
        # b应该为正
        if b < 0:
            penalty += 100 * (-b) ** 2
        
        # rho应该在[-1, 1]
        if rho < -1:
            penalty += 100 * (-1 - rho) ** 2
        elif rho > 1:
            penalty += 100 * (rho - 1) ** 2
        
        # sigma应该为正
        if sigma < 0.01:
            penalty += 100 * (0.01 - sigma) ** 2
        
        return penalty
    
    def _get_parameter_bounds(self, ks: np.ndarray, ws: np.ndarray) -> List[Tuple[float, float]]:
        """根据数据自动估计参数边界"""
        # a: 大致在最小总方差附近
        a_min = max(0.0, min(ws) * 0.5)
        a_max = max(ws) * 2.0
        
        # b: 估计微笑斜率
        b_min = 0.0
        b_max = max(ws) * 3.0
        
        # rho: 严格在[-1, 1]
        rho_min, rho_max = -0.999, 0.999
        
        # m: 大约在ks的均值附近
        m_min = min(ks) - 0.5
        m_max = max(ks) + 0.5
        
        # sigma: 大约在ks的范围
        sigma_min = 0.01
        sigma_max = max(abs(ks)) * 2.0 + 0.5
        
        return [(a_min, a_max), (b_min, b_max), (rho_min, rho_max), (m_min, m_max), (sigma_min, sigma_max)]
    
    def _get_initial_guess(self, ks: np.ndarray, ws: np.ndarray) -> np.ndarray:
        """基于数据估计初始参数"""
        # a: 最小总方差
        a = min(ws) * 0.8
        
        # b: 基于微笑曲率估计
        k_range = max(ks) - min(ks)
        w_range = max(ws) - min(ws)
        b = max(0.1, w_range / (k_range + 0.1))
        
        # rho: 初始为0（对称）
        rho = 0.0
        
        # m: ks的中位数
        m = np.median(ks)
        
        # sigma: ks的标准差
        sigma = max(0.1, np.std(ks))
        
        return np.array([a, b, rho, m, sigma])