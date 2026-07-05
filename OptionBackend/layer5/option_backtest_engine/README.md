# L5 回测引擎文件架构说明书

## 版本概述

L5 回测引擎实现波动率套利 Straddle 策略端到端链路。
L3 调用同事 CalibrationPipeline v1.2 (Jackel IV + SVI) → SVIVolSurface，
Greeks 使用同事 QuantLib Black76AnalyticEngine (QuantLib 1.42.1)。

---

## 逐文件: 做什么 / 怎么实现 / 调用同事的 import 路径

### 1. domain/models.py — 自算
17 dataclass + 8 枚举。

### 2. data/market_data.py — 自算
逐文件 pd.read_parquet → groupby(date).last() 日线降采样。

### 3. L3 定价链 — 调用同事

#### backtest/engine.py → L3Facade (l3_impl=real)

同事 import 路径:
  layer3/pricing-engine-l3-1.2/src/fitting/fitting_pipeline.py::CalibrationPipeline
  layer3/pricing-engine-l3-1.2/src/fitting/market_iv_processor.py::MarketIVProcessor
  layer3/pricing-engine-l3-1.2/src/models/svi.py::SVIVolSurface
  layer3/pricing-engine-l3-1.2/src/models/black76.py::Black76AnalyticEngine ← QuantLib Greeks
  layer3/pricing-engine-l3-1.2/src/core/instrument.py::VanillaOption, OptionType

每 tick 链路:
  1. pipeline = CalibrationPipeline(as_of)
     → calibrate_surface(option_quotes, forwards, spot)
       ① MarketIVProcessor → lets_be_rational::Jackel (C库)
       ② SVICalibrator → scipy.optimize (L-BFGS-B)
       ③ → SVIVolSurface (.vol(K,T) / .atm_vol(F,T))

  2. surface_obj 存入 VolSurfaceSnapshot.surfaces

  3. Greeks (同事 QuantLib 引擎):
     GreeksMinimal.run(ts, portfolio, market, sf)
       → VanillaOption(strike, expiry, OptionType, underlying)
       → market_data = {forward: F, vol_surface: surface_obj}
       → Black76AnalyticEngine.calculate(inst, md)
            → bridges.py::black76_analytic_price
                 → QuantLib.AnalyticEuropeanEngine (C++)

  4. 情景 (自算, 同事未提供):
     ScenarioMinimal: surface_obj.vol(K,T) → sigma → black76_price 重定价

| 子步骤 | 来源 | 文件 |
|---|---|---|
| IV 反解 | ✅ 同事 | src/fitting/market_iv_processor.py → lets_be_rational |
| 曲面拟合 | ✅ 同事 | src/fitting/svi_fitting.py → scipy |
| 曲面查询 | ✅ 同事 | src/models/svi.py::SVIVolSurface.vol(K,T) |
| Greeks | ✅ 同事 | src/models/black76.py::Black76AnalyticEngine → bridges.py → QuantLib |
| 情景分析 | ❌ 自算 | pricing/l3_minimal.py::ScenarioMinimal |

#### pricing/l3_minimal.py
| 函数/类 | 状态 |
|---|---|
| black76_price/greeks | 回退 (QuantLib不可用时) |
| GreeksMinimal | 优先QuantLib, 回退math |
| ScenarioMinimal | 自算 (同事未提供) |

### 4. pricing/l4_minimal.py — 自算
FactorEngineMinimal: deque(20) 滚动 RV + surface 查询 ATM IV。
SignalEngineMinimal: IV-RV > 3% → -1。

### 5. 策略/回测/执行/风控/归因/报告 — 全部自算

## 依赖总图

parquet → MarketDataPortal (自算)
  ↓
L3Facade
  ├→ 同事 CalibrationPipeline (Jackel+SVI) ✅
  ├→ 同事 Black76AnalyticEngine (QuantLib) ✅
  └→ ScenarioMinimal (自算) ❌
  ↓
L4Facade → StrategyEngine → RiskEngine → ExecutionEngine
  (全部自算) ❌

## 外部依赖

| 库 | 用途 |
|---|---|
| QuantLib 1.42.1 | Greeks (同事 bridges.py 调用) |
| lets_be_rational | Jackel IV (同事 pipeline 调用) |
| scipy | SVI 拟合 (同事 pipeline 调用) |
| CalibrationPipeline v1.2 | 完整 L3 流水线 (layer3/pricing-engine-l3-1.2/) |
