"""共享的测试数据(fixtures)"""
import pytest
from datetime import datetime, timedelta,date
from src.core.instrument import VanillaOption, OptionType


# ============================================================================
# 1. 期权合约 fixtures
# ============================================================================

@pytest.fixture
def basic_call():
    """
    创建一个基础的看涨期权，用于大多数测试。
    
    为什么需要这个？
    → 很多测试都需要一个“标准”的看涨期权，每次都重新创建很麻烦。
    → 这个 fixture 就像一个“模板”，所有测试都可以直接使用。
    """
    return VanillaOption(
        strike=100.0,                              # 行权价 100
        expiry=datetime(2026, 12, 31),            # 2025年底到期
        option_type=OptionType.CALL,              # 看涨
        underlying="TEST"                         # 标的资产代码
    )

@pytest.fixture
def basic_call_today():
    """
    0到期时间基础测试用于test_zero_time_to_expiry
    """
    return VanillaOption(
        strike=100.0,                              # 行权价 100
        expiry=datetime.now().date(),            # 
        option_type=OptionType.CALL,              # 看涨
        underlying="TEST"                         # 标的资产代码
    )


@pytest.fixture
def basic_put():
    """创建一个基础的看跌期权"""
    return VanillaOption(
        strike=100.0,
        expiry=datetime(2026, 12, 31),
        option_type=OptionType.PUT,
        underlying="TEST"
    )


@pytest.fixture
def itm_call():
    """
    价内看涨期权（行权价 < 远期价格）
    
    为什么需要价内期权？
    → 测试引擎在不同“价内/价外”状态下的表现是否合理。
    → 价内期权价格应该高于价外期权。
    """
    return VanillaOption(
        strike=80.0,      # 行权价 80，低于远期价格 100 → 价内
        expiry=datetime(2026, 12, 31),
        option_type=OptionType.CALL,
        underlying="TEST"
    )


@pytest.fixture
def otm_call():
    """
    价外看涨期权（行权价 > 远期价格）
    """
    return VanillaOption(
        strike=120.0,     # 行权价 120，高于远期价格 100 → 价外
        expiry=datetime(2026, 12, 31),
        option_type=OptionType.CALL,
        underlying="TEST"
    )


@pytest.fixture
def very_short_expiry():
    """
    极短到期时间的期权（用于测试 Theta）
    
    为什么需要这个？
    → Theta 是时间衰减，到期时间越短，Theta 的绝对值应该越大。
    → 用这个 fixture 可以测试 Theta 的行为是否合理。
    """
    return VanillaOption(
        strike=100.0,
        expiry=datetime.now().date()+timedelta(days=2),      # 2天后到期
        option_type=OptionType.CALL,
        underlying="TEST"
    )


# ============================================================================
# 2. 市场数据 fixtures
# ============================================================================

@pytest.fixture
def basic_market():
    """
    标准市场数据，用于大多数测试。
    
    注意:Black 76 模型的核心参数是远期价格 F,不是现货价格 S。
    """
    return {
        "forward": 100.0,      # 远期价格（Black 76 的核心）
        "volatility": 0.20,    # 波动率 20%
        "rate": 0.05,          # 无风险利率 5%
    }


@pytest.fixture
def high_vol_market():
    """
    高波动率的市场数据（用于测试波动率敏感性）。
    
    为什么需要这个？
    → Vega 是期权价格对波动率的敏感度。
    → 波动率越高,Vega 通常越大。
    → 用这个 fixture 可以测试 Vega 的行为。
    """
    return {
        "forward": 100.0,
        "volatility": 0.40,    # 高波动率 40%
        "rate": 0.05
    }
