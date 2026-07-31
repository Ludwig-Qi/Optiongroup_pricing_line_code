from src.fitting.fitting_pipeline import CalibrationPipeline
from src.data.forward_calculator import ForwardCalculator
from src.data.parquet_reader import ParquetReader
from datetime import date, datetime, timedelta,timezone
from src.data.rate_provider import RateProvider
from src.data.options_chain import OptionChainExtractor
from src.fitting.surfacefix import SVISurfaceRepairer
from src.core.instrument import VanillaOption
import pandas as pd
from src.core.instrument import OptionType
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
from matplotlib import cm
from datetime import datetime
import pandas as pd
from src.core.instrument import OptionType
from src.models.black76 import Black76AnalyticEngine
reader = ParquetReader()
df_opt = reader.read_day("gc_options", date(2025, 1, 6))
#rint(df_opt.head())
minute_of_chain=datetime(2025,1, 6, 12,30, 0)
minute_of_chain_non_tz=minute_of_chain

# 获取 df_opt 的时区信息
df_tz = df_opt["datetime"].dt.tz

if df_tz is not None:
    # 数据有时区，给 minute_of_chain 也加上
    minute_of_chain = pd.Timestamp(minute_of_chain).tz_localize(df_tz)
    print(f"已添加时区: {df_tz}")
else:
    # 数据无时区，保持无时区
    minute_of_chain = pd.Timestamp(minute_of_chain)
    print("数据无时区，保持无时区")







rateprovide=RateProvider()
rate=rateprovide.get_rate(as_of=minute_of_chain)
#rint(rate)
Optionchainextract=OptionChainExtractor()
Optionchain=Optionchainextract.extract(df_options=df_opt,as_of=minute_of_chain)
df_opt_minute=Optionchain.to_dataframe()



df_opt_minute_call=df_opt_minute[df_opt_minute["option_type"]==1]
df_opt_minute_put=df_opt_minute[df_opt_minute["option_type"]==-1]
forward={}
forwardcalcu=ForwardCalculator()

for expiry in set(df_opt_minute["expiry"]):
    tau = (expiry - minute_of_chain).days/365.25

    forward[expiry]=forwardcalcu.compute_forward_quick(calls=df_opt_minute_call,puts=df_opt_minute_put,tau=tau,rate=rate)



fitting_svi=CalibrationPipeline(minute_of_chain)
df_opt_minute_iv=[]
for _, row in df_opt_minute.iterrows():
        df_opt_minute_iv.append({
            "strike": row['strike'],
            "price": row['mid'],  # 使用中间价
            "expiry": row['expiry'],
            "is_call": row['option_type'] == 1 # 或 1
        })


surface=fitting_svi.calibrate_surface(option_quotes=df_opt_minute_iv,forwards=forward,spot=rate)
print(surface.domain())




# ============ 获取domain ============
(strike_min, strike_max), (expiry_min, expiry_max) = surface.domain()

# ============ 创建网格 ============
n_strikes = 50
n_expiries = 10

strikes = np.linspace(strike_min, strike_max, n_strikes)

# 创建到期日网格
expiry_timestamps = np.linspace(
    expiry_min.timestamp(), 
    expiry_max.timestamp(), 
    n_expiries
)
expiries_dt = [datetime.fromtimestamp(t, tz=timezone.utc) for t in expiry_timestamps]

# ============ 计算IV曲面 ============
iv_grid = surface.vol_grid(strikes, expiries_dt)

# ============ 创建3D图 ============
fig = plt.figure(figsize=(14, 10))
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

# ============ 设置标签 ============
ax.set_xlabel('Strike Price', fontsize=12, labelpad=10)
ax.set_ylabel('Expiry', fontsize=12, labelpad=10)
ax.set_zlabel('Implied Volatility', fontsize=12, labelpad=10)
ax.set_title('SVI Implied Volatility Surface', fontsize=14, pad=20)

# ============ 设置y轴刻度为到期日 ============
n_ticks = min(5, n_expiries)
tick_positions = np.linspace(0, n_expiries-1, n_ticks, dtype=int)
tick_labels = [expiries_dt[i].strftime('%Y-%m-%d') for i in tick_positions]
ax.set_yticks(tick_positions)
ax.set_yticklabels(tick_labels, rotation=30, ha='right', fontsize=9)

# ============ 添加颜色条 ============
fig.colorbar(surf, ax=ax, shrink=0.6, aspect=15, pad=0.1, label='Implied Volatility')

# ============ 调整视角 ============
ax.view_init(elev=25, azim=-60)

plt.tight_layout()
plt.show()

surfacerepair=SVISurfaceRepairer()
surface_repaired=surfacerepair.repair_surface(surface,strikes,expiries_dt)
iv_grid = surface_repaired.vol_grid(strikes, expiries_dt)
fig = plt.figure(figsize=(14, 10))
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

# ============ 设置标签 ============
ax.set_xlabel('Strike Price', fontsize=12, labelpad=10)
ax.set_ylabel('Expiry', fontsize=12, labelpad=10)
ax.set_zlabel('Implied Volatility', fontsize=12, labelpad=10)
ax.set_title('SVI Implied Volatility Surface', fontsize=14, pad=20)

# ============ 设置y轴刻度为到期日 ============
n_ticks = min(5, n_expiries)
tick_positions = np.linspace(0, n_expiries-1, n_ticks, dtype=int)
tick_labels = [expiries_dt[i].strftime('%Y-%m-%d') for i in tick_positions]
ax.set_yticks(tick_positions)
ax.set_yticklabels(tick_labels, rotation=30, ha='right', fontsize=9)

# ============ 添加颜色条 ============
fig.colorbar(surf, ax=ax, shrink=0.6, aspect=15, pad=0.1, label='Implied Volatility')

# ============ 调整视角 ============
ax.view_init(elev=25, azim=-60)

plt.tight_layout()
plt.show()
put_call=OptionType.CALL
pricing_request=VanillaOption(2800,expiries_dt[9],put_call,"testing")
market={"forward":surface_repaired.forward_at(expiries_dt[9]),"rate":0.05}
pricing_engine=Black76AnalyticEngine()
price=pricing_engine.calculate(pricing_request,market,surface_repaired,minute_of_chain)
print(price)