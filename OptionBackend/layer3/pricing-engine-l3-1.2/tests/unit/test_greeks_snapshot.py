"""
测试数值 Greeks 与解析 Greeks 的一致性

这个测试的核心思想：
1. 引擎提供解析 Greeks（通过公式直接计算）
2. 我们用数值差分方法估算 Greeks（不依赖公式）
3. 两者应该非常接近
4. 如果接近 → 引擎的 Greeks 是正确的
5. 如果不接近 → 引擎的 Greeks 可能有 bug
"""
import pytest
from src.models.black76 import Black76AnalyticEngine
from src.greeks.numerical import delta_bump, gamma_bump, vega_bump, theta_bump


class TestNumericalGreeks:
    """
    验证解析 Greeks 与数值 Greeks 的一致性
    """

    def test_delta_consistency(self, basic_call, basic_market):
        """
        测试：解析 Delta 应与数值 Delta 一致
        
        为什么需要这个测试？
        → Delta 是期权最重要的 Greeks 之一。
        → 如果解析 Delta 和数值 Delta 不一致，说明引擎的 Delta 公式有误。
        
        测试逻辑：
        1. 从引擎获得解析 Delta
        2. 用数值差分方法计算数值 Delta
        3. 两者差异应小于 0.001
        """
        engine = Black76AnalyticEngine()
        
        # 解析 Delta（引擎直接给出）
        result = engine.calculate(basic_call, basic_market)
        analytic_delta = result.delta
        
        # 数值 Delta（用差分法计算）
        numerical_delta = delta_bump(engine, basic_call, basic_market)
        
        # 比较
        diff = abs(analytic_delta - numerical_delta)
        assert diff < 0.001, \
            f"Delta 不一致:\n" \
            f"  解析 Delta = {analytic_delta:.8f}\n" \
            f"  数值 Delta = {numerical_delta:.8f}\n" \
            f"  差值 = {diff:.8f}"

    def test_gamma_consistency(self, basic_call, basic_market):
        """
        测试：解析 Gamma 应与数值 Gamma 一致
        
        Gamma 是二阶导数，对精度要求更高。
        数值 Gamma 的误差通常比 Delta 大，所以允许稍大的容差。
        """
        engine = Black76AnalyticEngine()
        
        result = engine.calculate(basic_call, basic_market)
        analytic_gamma = result.gamma
        
        numerical_gamma = gamma_bump(engine, basic_call, basic_market)
        
        # Gamma 允许稍大一些的误差（0.005）
        diff = abs(analytic_gamma - numerical_gamma)
        assert diff < 0.005, \
            f"Gamma 不一致:\n" \
            f"  解析 Gamma = {analytic_gamma:.8f}\n" \
            f"  数值 Gamma = {numerical_gamma:.8f}\n" \
            f"  差值 = {diff:.8f}"

    def test_vega_consistency(self, basic_call, basic_market):
        """
        测试：解析 Vega 应与数值 Vega 一致
        """
        engine = Black76AnalyticEngine()
        
        result = engine.calculate(basic_call, basic_market)
        analytic_vega = result.vega
        
        numerical_vega = vega_bump(engine, basic_call, basic_market)
        
        diff = abs(analytic_vega - numerical_vega)
        assert diff < 0.001, \
            f"Vega 不一致:\n" \
            f"  解析 Vega = {analytic_vega:.8f}\n" \
            f"  数值 Vega = {numerical_vega:.8f}\n" \
            f"  差值 = {diff:.8f}"

    def test_theta_consistency(self, basic_call, basic_market):
        """
        测试：解析 Theta 应与数值 Theta 一致
        
        Theta 的数值计算比较特殊：
        - 我们使用向后差分（因为时间只能向前）
        - 时间步长选择 1/365 年（1天）
        - 允许稍大的容差（因为时间步长本身就是近似）
        """
        engine = Black76AnalyticEngine()
        
        result = engine.calculate(basic_call, basic_market)
        analytic_theta = result.theta
        
        # 数值 Theta（用 1 天作为步长）
        numerical_theta = theta_bump(engine, basic_call, basic_market, days_step=1)
        
        # Theta 通常较小，允许 0.001 的容差
        diff = abs(analytic_theta - numerical_theta)
        assert diff < 0.001, \
            f"Theta 不一致:\n" \
            f"  解析 Theta = {analytic_theta:.8f}\n" \
            f"  数值 Theta = {numerical_theta:.8f}\n" \
            f"  差值 = {diff:.8f}"

    def test_greeks_at_boundary(self, basic_call, basic_market):
        """
        测试：在边界条件下，Greeks 的行为是否合理
        
        当期权深度价外时：
        - Delta 应该接近 0
        - Gamma 应该接近 0
        - Vega 应该接近 0
        """
        engine = Black76AnalyticEngine()
        
        # 深度价外：远期价格远低于行权价
        market = basic_market.copy()
        market["forward"] = 10.0  # 行权价是 100
        
        result = engine.calculate(basic_call, market)
        
        # 深度价外看涨期权的 Greeks 应该都接近 0
        assert abs(result.delta) < 0.01, f"深度价外 Delta 应接近 0，实际为 {result.delta}"
        assert abs(result.gamma) < 0.01, f"深度价外 Gamma 应接近 0，实际为 {result.gamma}"
        assert abs(result.vega) < 0.01, f"深度价外 Vega 应接近 0，实际为 {result.vega}"