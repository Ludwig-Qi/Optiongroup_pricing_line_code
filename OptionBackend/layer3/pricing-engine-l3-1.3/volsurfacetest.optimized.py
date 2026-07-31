from src.fitting.fitting_pipeline import CalibrationPipeline
from src.data.forward_calculator import ForwardCalculator
from src.data.parquet_reader import ParquetReader
from datetime import date, datetime, timedelta, timezone
from src.data.rate_provider import RateProvider
from src.data.options_chain import OptionChainExtractor
from src.fitting.surfacefix import SVISurfaceRepairer
from src.core.instrument import VanillaOption, OptionType
from src.models.black76 import Black76AnalyticEngine
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
from matplotlib import cm

# ============ 配置参数 ============
CONFIG = {
    'date': date(2025, 1, 6),
    'time': datetime(2025, 1, 6, 12, 30, 0),
    'n_strikes': 50,
    'n_expiries': 10,
    'test_expiry_idx': -1,  # 使用最后一个到期日
    'test_strike': 2800,
    'view_angle': (25, -60)
}

def plot_vol_surface(surface, strikes, expiries_dt, title, figsize=(14, 10)):
    """绘制波动率曲面"""
    iv_grid = surface.vol_grid(strikes, expiries_dt)
    n_expiries = len(expiries_dt)
    
    fig = plt.figure(figsize=figsize)
    ax = fig.add_subplot(111, projection='3d')
    
    # 绘制曲面
    K, T = np.meshgrid(strikes, np.arange(n_expiries))
    surf = ax.plot_surface(
        K, T, iv_grid.T,
        cmap=cm.viridis,
        alpha=0.9,
        linewidth=0,
        antialiased=True,
        rstride=2,
        cstride=2
    )
    
    # 设置标签
    ax.set_xlabel('Strike Price', fontsize=12, labelpad=10)
    ax.set_ylabel('Expiry', fontsize=12, labelpad=10)
    ax.set_zlabel('Implied Volatility', fontsize=12, labelpad=10)
    ax.set_title(title, fontsize=14, pad=20)
    
    # 设置y轴刻度
    n_ticks = min(5, n_expiries)
    tick_positions = np.linspace(0, n_expiries-1, n_ticks, dtype=int)
    tick_labels = [expiries_dt[i].strftime('%Y-%m-%d') for i in tick_positions]
    ax.set_yticks(tick_positions)
    ax.set_yticklabels(tick_labels, rotation=30, ha='right', fontsize=9)
    
    # 添加颜色条
    fig.colorbar(surf, ax=ax, shrink=0.6, aspect=15, pad=0.1, 
                label='Implied Volatility')
    
    # 调整视角
    ax.view_init(elev=CONFIG['view_angle'][0], azim=CONFIG['view_angle'][1])
    
    plt.tight_layout()
    plt.show()
    return fig, ax

def main():
    # ============ 读取数据 ============
    reader = ParquetReader()
    df_opt = reader.read_day("gc_options", CONFIG['date'])
    
    # ============ 处理时区 ============
    minute_of_chain = CONFIG['time']
    df_tz = df_opt["datetime"].dt.tz
    if df_tz is not None:
        minute_of_chain = pd.Timestamp(minute_of_chain).tz_localize(df_tz)
        print(f"已添加时区: {df_tz}")
    else:
        minute_of_chain = pd.Timestamp(minute_of_chain)
        print("数据无时区，保持无时区")
    
    # ============ 获取利率 ============
    rate_provider = RateProvider()
    rate = rate_provider.get_rate(as_of=minute_of_chain)
    print(f"当前利率: {rate}")
    
    # ============ 提取期权链 ============
    chain_extractor = OptionChainExtractor()
    option_chain = chain_extractor.extract(df_options=df_opt, as_of=minute_of_chain)
    df_opt_minute = option_chain.to_dataframe()
    
    # 分离看涨和看跌期权
    df_calls = df_opt_minute[df_opt_minute["option_type"] == 1]
    df_puts = df_opt_minute[df_opt_minute["option_type"] == -1]
    
    # ============ 计算远期价格 ============
    forward_calc = ForwardCalculator()
    forwards = {}
    for expiry in set(df_opt_minute["expiry"]):
        tau = (expiry - minute_of_chain).days / 365.25
        forwards[expiry] = forward_calc.compute_forward_quick(
            calls=df_calls, 
            puts=df_puts, 
            tau=tau, 
            rate=rate
        )
    
    # ============ 准备期权报价 ============
    option_quotes = []
    for _, row in df_opt_minute.iterrows():
        option_quotes.append({
            "strike": row['strike'],
            "price": row['mid'],
            "expiry": row['expiry'],
            "is_call": row['option_type'] == 1
        })
    
    # ============ 校准波动率曲面 ============
    fitting_svi = CalibrationPipeline(minute_of_chain)
    surface = fitting_svi.calibrate_surface(
        option_quotes=option_quotes,
        forwards=forwards,
        spot=rate
    )
    print(f"曲面域: {surface.domain()}")
    
    # ============ 创建网格 ============
    (strike_min, strike_max), (expiry_min, expiry_max) = surface.domain()
    strikes = np.linspace(strike_min, strike_max, CONFIG['n_strikes'])
    
    expiry_timestamps = np.linspace(
        expiry_min.timestamp(),
        expiry_max.timestamp(),
        CONFIG['n_expiries']
    )
    expiries_dt = [datetime.fromtimestamp(t, tz=timezone.utc) 
                   for t in expiry_timestamps]
    
    # ============ 绘制原始曲面 ============
    plot_vol_surface(
        surface, 
        strikes, 
        expiries_dt,
        'SVI Implied Volatility Surface (Original)'
    )
    
    # ============ 曲面修复 ============
    repairer = SVISurfaceRepairer()
    surface_repaired = repairer.repair_surface(surface, strikes, expiries_dt)
    
    # ============ 绘制修复后的曲面 ============
    plot_vol_surface(
        surface_repaired,
        strikes,
        expiries_dt,
        'SVI Implied Volatility Surface (Repaired)'
    )
    
    # ============ 定价示例 ============
    test_expiry = expiries_dt[CONFIG['test_expiry_idx']]
    option_type = OptionType.CALL
    
    pricing_request = VanillaOption(
        CONFIG['test_strike'], 
        test_expiry, 
        option_type, 
        "testing"
    )
    
    market = {
        "forward": surface_repaired._forward_at(test_expiry),
        "rate": rate  # 使用实际利率
    }
    
    pricing_engine = Black76AnalyticEngine()
    price = pricing_engine.calculate(pricing_request, market, surface_repaired)
    
    print(f"\n============ 定价结果 ============")
    print(f"到期日: {test_expiry.strftime('%Y-%m-%d')}")
    print(f"行权价: {CONFIG['test_strike']}")
    print(f"期权类型: {option_type}")
    print(f"远期价格: {market['forward']:.4f}")
    print(f"利率: {market['rate']:.4%}")
    print(f"期权价格: {price.price:.4f}")
    print(f"==================================\n")
    
    return surface, surface_repaired, price

if __name__ == "__main__":
    surface, surface_repaired, price = main()