"""
数值差分 Greeks

这个方法不依赖任何公式，只用“价格变化 / 参数变化”来估算 Greeks。
它独立于引擎的实现，可以用来验证引擎的解析 Greeks 是否正确。
"""

def delta_bump(engine, instrument, market, bump=0.0001):
    """
    用中心差分法计算 Delta
    
    数学原理：
    Delta = ∂V/∂F ≈ (V(F+Δ) - V(F-Δ)) / (2Δ)
    
    为什么用中心差分？
    → 比向前差分（只用 F+Δ）或向后差分（只用 F-Δ）更精确。
    → 误差是 O(Δ²)，而向前/向后差分的误差是 O(Δ)。
    
    参数：
        engine: 定价引擎（必须有 calculate 方法）
        instrument: 期权合约
        market: 市场数据字典（必须包含 "forward"）
        bump: 微小变化量，默认 0.0001（万分之一）
    
    返回：
        Delta 的数值估计值
    """
    # 向上微调远期价格
    up = market.copy()
    up["forward"] += bump
    
    # 向下微调远期价格
    down = market.copy()
    down["forward"] -= bump
    
    # 计算两个价格
    price_up = engine.calculate(instrument, up).price
    price_down = engine.calculate(instrument, down).price
    
    # 中心差分公式
    return (price_up - price_down) / (2 * bump)


def gamma_bump(engine, instrument, market, bump=0.0001):
    """
    用中心差分法计算 Gamma
    
    数学原理：
    Gamma = ∂²V/∂F² ≈ (V(F+Δ) - 2V(F) + V(F-Δ)) / Δ²
    
    Gamma 衡量 Delta 对标的资产价格的敏感度。
    如果 Gamma 很大，Delta 会随着价格变化快速改变。
    """
    up = market.copy()
    up["forward"] += bump
    
    down = market.copy()
    down["forward"] -= bump
    
    # 当前价格（中间值）
    mid = engine.calculate(instrument, market).price
    
    price_up = engine.calculate(instrument, up).price
    price_down = engine.calculate(instrument, down).price
    
    return (price_up - 2 * mid + price_down) / (bump ** 2)


def vega_bump(engine, instrument, market, bump=0.0001):
    """
    用中心差分法计算 Vega
    
    数学原理：
    Vega = ∂V/∂σ ≈ (V(σ+Δ) - V(σ-Δ)) / (2Δ)
    
    注意：Vega 是对波动率的一阶导数。
    """
    up = market.copy()
    up["volatility"] += bump
    
    down = market.copy()
    down["volatility"] -= bump
    
    price_up = engine.calculate(instrument, up).price
    price_down = engine.calculate(instrument, down).price
    
    return (price_up - price_down) / (2 * bump)


def theta_bump(engine, instrument, market, days_step=1):
    """
    用向后差分法计算 Theta
    
    数学原理：
    Theta = ∂V/∂t ≈ (V(t) - V(t-Δt)) / Δt
    
    注意：
    - 这里使用向后差分（而不是中心差分），因为时间只能向前不能向后。
    - Theta 通常是负数（时间流逝导致期权价值下降）。
    
    参数：
        days_step: 时间步长（天数），默认 1 天
    """
    import copy
    from datetime import timedelta
    
    # 创建一个新的期权，到期时间提前 days_step 天
    earlier_instrument = copy.deepcopy(instrument)
    earlier_instrument.expiry -= timedelta(days=days_step)
    
    # 当前价格
    current_price = engine.calculate(instrument, market).price
    
    # 提前到期的价格（时间更短）
    earlier_price = engine.calculate(earlier_instrument, market).price
    
    # 向后差分
    # 注意：Theta = (earlier_price - current_price) / (天数/365)
    # 因为 earlier_price 对应更短的到期时间，所以通常是更小的价格
    #return (earlier_price - current_price) / (days_step / 365.0)
    return (earlier_price - current_price) / (days_step)