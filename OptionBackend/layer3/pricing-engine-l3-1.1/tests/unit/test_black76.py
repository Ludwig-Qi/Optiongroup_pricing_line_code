import pytest
import math
from datetime import datetime, timedelta
from src.models.black76 import Black76AnalyticEngine
from src.core.instrument import VanillaOption, OptionType

"""
Black 76 引擎单元测试

测试策略：从简单到复杂
1. 先测试最基本的东西（价格是否为正）
2. 再测试边界条件（价内/价外）
3. 最后测试数学关系（Put-Call 平价）
"""


# ============================================================================
# 测试类：按功能分组
# ============================================================================

class TestBlack76Engine:
    """
    将相关的测试组织在一起。
    
    为什么用类？
    → 方便管理，所有 Black 76 相关的测试都在这个类里。
    → 可以共享一些辅助方法。
    """

    # ========================================================================
    # 第一组：基础正确性测试
    # ========================================================================

    def test_call_price_positive(self, basic_call, basic_market):
        """
        测试1：看涨期权价格应该为正数
        
        为什么这个测试很重要？
        → 这是最基础的合理性检查。期权价格不可能为负。
        → 如果这个测试失败，说明引擎有严重 bug。
        
        测试逻辑：
        1. 创建引擎
        2. 用引擎计算期权价格
        3. 断言价格 > 0
        """
        engine = Black76AnalyticEngine()
        result = engine.calculate(basic_call, basic_market)
        
        assert result.price > 0, \
            f"看涨期权价格应该为正数，但实际为 {result.price}"

    def test_put_price_positive(self, basic_put, basic_market):
        """
        测试2：看跌期权价格应该为正数
        
        同样的逻辑，验证看跌期权。
        """
        engine = Black76AnalyticEngine()
        result = engine.calculate(basic_put, basic_market)
        
        assert result.price > 0, \
            f"看跌期权价格应该为正数，但实际为 {result.price}"

    def test_price_increases_with_forward(self, basic_call, basic_market):
        """
        测试3：远期价格上升 → 看涨期权价格上升
        
        为什么这个测试很重要？
        → 这是期权最基本的性质：看涨期权从标的资产上涨中获利。
        → 如果远期价格上升，看涨期权价格应该上升。
        
        测试逻辑：
        1. 用 low_forward 计算价格
        2. 用 high_forward 计算价格
        3. 断言 high_forward 的价格 > low_forward 的价格
        """
        engine = Black76AnalyticEngine()
        
        # 低远期价格
        low_market = basic_market.copy()
        low_market["forward"] = 90.0
        low_price = engine.calculate(basic_call, low_market).price
        
        # 高远期价格
        high_market = basic_market.copy()
        high_market["forward"] = 110.0
        high_price = engine.calculate(basic_call, high_market).price
        
        assert high_price > low_price, \
            f"远期价格上升，看涨期权价格应该上升: " \
            f"low={low_price:.4f}, high={high_price:.4f}"

    def test_put_decreases_with_forward(self, basic_put, basic_market):
        """
        测试4：远期价格上升 → 看跌期权价格下降
        
        看跌期权从标的资产下跌中获利，所以远期价格上升时，看跌期权价格下降。
        """
        engine = Black76AnalyticEngine()
        
        low_market = basic_market.copy()
        low_market["forward"] = 90.0
        low_price = engine.calculate(basic_put, low_market).price
        
        high_market = basic_market.copy()
        high_market["forward"] = 110.0
        high_price = engine.calculate(basic_put, high_market).price
        
        assert high_price < low_price, \
            f"远期价格上升，看跌期权价格应该下降: " \
            f"low={low_price:.4f}, high={high_price:.4f}"

    # ========================================================================
    # 第二组：价内/价外测试
    # ========================================================================

    def test_itm_call_higher_than_otm_call(self, itm_call, otm_call, basic_market):
        """
        测试5：价内看涨期权价格 > 价外看涨期权价格
        
        为什么这个测试很重要？
        → 这是期权定价的基本直觉：行权价越低（越价内），期权越贵。
        → 这个测试验证引擎是否遵循这个基本逻辑。
        
        测试逻辑：
        1. 计算价内期权价格
        2. 计算价外期权价格
        3. 断言价内 > 价外
        """
        engine = Black76AnalyticEngine()
        
        itm_price = engine.calculate(itm_call, basic_market).price
        otm_price = engine.calculate(otm_call, basic_market).price
        
        assert itm_price > otm_price, \
            f"价内期权({itm_price:.4f})应该比价外期权({otm_price:.4f})更贵"

    def test_atm_call_value_approx_bs(self, basic_call, basic_market):
        """
        测试6：平价期权的价格近似值
        
        当远期价格 F = 行权价 K 时（平价期权），
        看涨期权价格 ≈ 0.4 × σ × F × √T
        
        这是一个经验法则，用于快速验证。
        """
        engine = Black76AnalyticEngine()
        
        # 调整远期价格 = 行权价（平价状态）
        market = basic_market.copy()
        market["forward"] = basic_call.strike  # F = K
        
        result = engine.calculate(basic_call, market)
        F = market["forward"]
        sigma = market["volatility"]
        T = market["days_to_expiry"] / 365.0
        
        # 平价近似公式
        approx_price = 0.4 * sigma * F * math.sqrt(T)
        
        # 允许 10% 的误差（近似公式本身就有误差）
        assert abs(result.price - approx_price) / approx_price < 0.10, \
            f"平价期权价格应接近近似值: " \
            f"计算值={result.price:.4f}, 近似值={approx_price:.4f}"

    # ========================================================================
    # 第三组：数学关系测试（最重要的测试）
    # ========================================================================

    def test_put_call_parity(self, basic_call, basic_put, basic_market, time_to_expiry):
        """
        测试7：Put-Call 平价关系
        
        这是期权定价中最基本的数学关系：
        C - P = e^(-rT) × (F - K)
        
        其中：
        C = 看涨期权价格
        P = 看跌期权价格
        F = 远期价格
        K = 行权价
        r = 利率
        T = 到期时间
        
        为什么这个测试如此重要？
        → 这是一个精确的数学恒等式（不是近似）。
        → 如果引擎通过这个测试，说明核心计算是正确的。
        → 这是验证引擎最有力的测试。
        
        测试逻辑：
        1. 计算看涨价格 C
        2. 计算看跌价格 P
        3. 计算左边：C - P
        4. 计算右边：e^(-rT) × (F - K)
        5. 断言左边 ≈ 右边（允许极小误差）
        """
        engine = Black76AnalyticEngine()
        
        # 计算价格
        call_price = engine.calculate(basic_call, basic_market).price
        put_price = engine.calculate(basic_put, basic_market).price
        
        # 右边
        F = basic_market["forward"]
        K = basic_call.strike
        r = basic_market["rate"]
        T = time_to_expiry
        
        right_side = math.exp(-r * T) * (F - K)
        left_side = call_price - put_price
        
        # 允许 1e-6 的误差
        assert abs(left_side - right_side) < 1e-6, \
            f"Put-Call 平价不成立:\n" \
            f"  C - P = {left_side:.10f}\n" \
            f"  e^(-rT)(F-K) = {right_side:.10f}\n" \
            f"  差值 = {abs(left_side - right_side):.10f}"

    # ========================================================================
    # 第四组：边界条件测试
    # ========================================================================

    def test_zero_volatility(self, basic_call, basic_market):
        """
        测试8：零波动率的情况
        
        当波动率为 0 时，期权价格应该等于其内在价值：
        - 看涨期权：max(F - K, 0)
        - 看跌期权：max(K - F, 0)
        
        为什么这个测试很重要？
        → 这是一个极端边界条件。
        → 如果引擎在极端条件下也能正确处理，说明逻辑稳健。
        """
        engine = Black76AnalyticEngine()
        
        # 设置波动率为 0
        market = basic_market.copy()
        market["volatility"] = 0.0
        
        result = engine.calculate(basic_call, market)
        
        # 内在价值
        F = market["forward"]
        K = basic_call.strike
        intrinsic_value = max(F - K, 0)
        
        assert abs(result.price - intrinsic_value) < 1e-6, \
            f"零波动率时，看涨期权价格应等于内在价值: " \
            f"计算值={result.price:.6f}, 内在价值={intrinsic_value:.6f}"

    def test_zero_time_to_expiry(self, basic_call, basic_market):
        """
        测试9：零到期时间（立即到期）
        
        当 T = 0 时，期权价格应该等于其内在价值。
        """
        engine = Black76AnalyticEngine()
        
        market = basic_market.copy()
        market["days_to_expiry"] = 0
        
        result = engine.calculate(basic_call, market)
        
        F = market["forward"]
        K = basic_call.strike
        intrinsic_value = max(F - K, 0)
        
        assert abs(result.price - intrinsic_value) < 1e-6, \
            f"零到期时间时，看涨期权价格应等于内在价值: " \
            f"计算值={result.price:.6f}, 内在价值={intrinsic_value:.6f}"

    # ========================================================================
    # 第五组：Greeks 合理性测试
    # ========================================================================

    def test_call_delta_range(self, basic_call, basic_market):
        """
        测试10：看涨期权 Delta 在 0 到 1 之间
        
        Delta 是期权价格对标的价格的敏感度。
        对于看涨期权，Delta 应该在 0 到 1 之间。
        
        - 价外期权：Delta 接近 0
        - 价内期权：Delta 接近 1
        - 平价期权：Delta 接近 0.5
        """
        engine = Black76AnalyticEngine()
        result = engine.calculate(basic_call, basic_market)
        
        assert 0 < result.delta < 1, \
            f"看涨期权 Delta 应在 (0,1) 范围内，实际为 {result.delta}"

    def test_put_delta_range(self, basic_put, basic_market):
        """
        测试11：看跌期权 Delta 在 -1 到 0 之间
        """
        engine = Black76AnalyticEngine()
        result = engine.calculate(basic_put, basic_market)
        
        assert -1 < result.delta < 0, \
            f"看跌期权 Delta 应在 (-1,0) 范围内，实际为 {result.delta}"

    def test_vega_positive(self, basic_call, basic_market):
        """
        测试12：Vega 应该为正数
        
        Vega 是期权价格对波动率的敏感度。
        波动率上升 → 期权价格上升 → Vega > 0。
        """
        engine = Black76AnalyticEngine()
        result = engine.calculate(basic_call, basic_market)
        
        assert result.vega > 0, f"Vega 应该为正数，实际为 {result.vega}"

    def test_theta_negative(self, basic_call, basic_market):
        """
        测试13：Theta 应该为负数
        
        Theta 是期权价格对时间的敏感度。
        时间流逝 → 期权价值下降（对于多头期权）→ Theta < 0。
        这是期权的“时间衰减”特性。
        """
        engine = Black76AnalyticEngine()
        result = engine.calculate(basic_call, basic_market)
        
        assert result.theta < 0, f"Theta 应该为负数，实际为 {result.theta}"

    def test_theta_more_negative_for_short_expiry(self, basic_call, very_short_expiry, basic_market):
        """
        测试14：到期时间越短，Theta 的绝对值应该越大
        
        临近到期时，时间衰减加速，Theta 的绝对值变大。
        """
        engine = Black76AnalyticEngine()
        
        # 长期期权的 Theta
        long_theta = engine.calculate(basic_call, basic_market).theta
        
        # 短期期权的 Theta
        short_market = basic_market.copy()
        short_market["days_to_expiry"] = 2
        short_theta = engine.calculate(very_short_expiry, short_market).theta
        
        # 短期 Theta 的绝对值应该更大（更负）
        assert short_theta < long_theta, \
            f"短期期权的 Theta ({short_theta:.6f}) 应该比长期 ({long_theta:.6f}) 更负"