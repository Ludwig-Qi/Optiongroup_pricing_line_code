import time
from src.fitting.fitting_pipeline import CalibrationPipeline
from src.data.forward_calculator import ForwardCalculator
from src.data.parquet_reader import ParquetReader
from datetime import date, datetime, timedelta, timezone
from src.data.rate_provider import RateProvider
from src.data.options_chain import OptionChainExtractor
import pandas as pd
from src.core.instrument import OptionType
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
from matplotlib import cm
import pandas as pd

# ============ 计时器工具 ============
class Timer:
    def __init__(self):
        self.start_time = None
        self.step_times = {}
    
    def start(self):
        self.start_time = time.time()
        print("=" * 60)
        print("开始执行...")
        print("=" * 60)
    
    def step(self, name: str):
        elapsed = time.time() - self.start_time
        self.step_times[name] = elapsed
        print(f"✅ {name}: {elapsed:.3f} 秒")
        print("-" * 40)
    
    def finish(self):
        total = time.time() - self.start_time
        print("=" * 60)
        print(f"🏁 总耗时: {total:.3f} 秒")
        print("=" * 60)
        print("\n详细步骤耗时:")
        for name, t in self.step_times.items():
            print(f"  {name}: {t:.3f} 秒")
        print("=" * 60)

# 创建计时器
timer = Timer()
timer.start()

# ============ 步骤1: 读取数据 ============
reader = ParquetReader()
df_opt = reader.read_day("gc_options", date(2025, 1, 6))
timer.step("读取 Parquet 数据")

# ============ 步骤2: 时区处理 ============
minute_of_chain = datetime(2025, 1, 6, 12, 30, 0)
minute_of_chain_non_tz = minute_of_chain

df_tz = df_opt["datetime"].dt.tz
if df_tz is not None:
    minute_of_chain = pd.Timestamp(minute_of_chain).tz_localize(df_tz)
    print(f"已添加时区: {df_tz}")
else:
    minute_of_chain = pd.Timestamp(minute_of_chain)
    print("数据无时区，保持无时区")
timer.step("时区处理")

# ============ 步骤3: 获取利率 ============
rateprovide = RateProvider()
rate = rateprovide.get_rate(as_of=minute_of_chain)
timer.step("获取利率")




# ============ 步骤4: 提取期权链 ============
Optionchainextract = OptionChainExtractor()
Optionchain = Optionchainextract.extract(df_options=df_opt, as_of=minute_of_chain)
df_opt_minute = Optionchain.to_dataframe()
timer.step("提取期权链")

# ============ 步骤5: 筛选 Call 和 Put ============
df_opt_minute_call = df_opt_minute[df_opt_minute["option_type"] == 1]
df_opt_minute_put = df_opt_minute[df_opt_minute["option_type"] == -1]
timer.step("筛选 Call/Put")

# ============ 步骤6: 计算远期价格 ============
forward = {}
forwardcalcu = ForwardCalculator()

for expiry in set(df_opt_minute["expiry"]):
    tau = (expiry - minute_of_chain).days / 365.25
    forward[expiry] = forwardcalcu.compute_forward_quick(
        calls=df_opt_minute_call,
        puts=df_opt_minute_put,
        tau=tau,
        rate=rate
    )
timer.step("计算远期价格")

# ============ 步骤7: 准备期权报价 ============
fitting_svi = CalibrationPipeline(minute_of_chain)
df_opt_minute_iv = []
for _, row in df_opt_minute.iterrows():
    df_opt_minute_iv.append({
        "strike": row['strike'],
        "price": row['mid'],
        "expiry": row['expiry'],
        "is_call": row['option_type'] == 1
    })
timer.step("准备期权报价数据")

# ============ 步骤8: SVI 曲面校准 ============
surface = fitting_svi.calibrate_surface(
    option_quotes=df_opt_minute_iv,
    forwards=forward,
    spot=rate
)
timer.step("SVI 曲面校准")

# ============ 步骤9: 获取 domain ============
(strike_min, strike_max), (expiry_min, expiry_max) = surface.domain()
timer.step("获取 Domain")

# ============ 步骤10: 创建网格 ============
n_strikes = 100
n_expiries = 50

strikes = np.linspace(strike_min, strike_max, n_strikes)

expiry_timestamps = np.linspace(
    expiry_min.timestamp(),
    expiry_max.timestamp(),
    n_expiries
)
expiries_dt = [datetime.fromtimestamp(t, tz=timezone.utc) for t in expiry_timestamps]
timer.step("创建网格")

# ============ 步骤11: 计算 IV 曲面 ============
iv_grid = surface.vol_grid(strikes, expiries_dt)
timer.step("计算 IV 曲面")

# ============ 步骤12: 可视化 ============
fig = plt.figure(figsize=(14, 10))
ax = fig.add_subplot(111, projection='3d')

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

ax.set_xlabel('Strike Price', fontsize=12, labelpad=10)
ax.set_ylabel('Expiry', fontsize=12, labelpad=10)
ax.set_zlabel('Implied Volatility', fontsize=12, labelpad=10)
ax.set_title('SVI Implied Volatility Surface', fontsize=14, pad=20)

n_ticks = min(5, n_expiries)
tick_positions = np.linspace(0, n_expiries-1, n_ticks, dtype=int)
tick_labels = [expiries_dt[i].strftime('%Y-%m-%d') for i in tick_positions]
ax.set_yticks(tick_positions)
ax.set_yticklabels(tick_labels, rotation=30, ha='right', fontsize=9)

fig.colorbar(surf, ax=ax, shrink=0.6, aspect=15, pad=0.1, label='Implied Volatility')
ax.view_init(elev=25, azim=-60)

plt.tight_layout()
plt.show()
timer.step("可视化渲染")

# ============ 完成 ============
timer.finish()