# Option Backtest Engine (M0) —— 波动率套利 Straddle 策略

## 版本概述

本版本 (M0) 实现了从真实行情数据到策略回测的完整端到端链路。

**核心特性：**
1. L3 定价层：纯 math 库 Black-76 + Newton 反解 IV + 3x3 情景（minimal 模式）; `l3_impl="real"` 切换为同事 CalibrationPipeline（SVI 拟合 + Jackel IV）
2. L3 期权链裁剪：只对 strike 在 forward x(1+-5%) 范围内的合约反解 IV，大幅减少算力
3. L4 因子层：IV 因子 + RV 因子 + IV-RV 套利信号
4. 策略层：IV 偏离 RV 时卖/买 ATM 跨式期权（Straddle）
5. 生命周期：欧式+ITM 自动行权+现金结算
6. 多腿支持：Straddle 两腿共享 multi_leg_order_id，执行层支持 atomic/leg_by_leg
7. RiskEngine 跨 bar 风控：pre_trade_check 检查已有仓位+新订单的 delta/vega 总暴露

---

## 文件结构

```
option_backtest_engine/
├── run.py                             # 唯一入口 (Straddle 策略，含 StraddleSignalBridge)
├── README.md                          # 本文件
├── pyproject.toml
│
├── option_engine/
│   ├── domain/models.py               # 数据契约 (含 l3_strike_band 配置)
│   ├── data/market_data.py            # MarketDataPortal (直接透传原始 multiplier)
│   ├── pricing/                       # 定价引擎
│   │   ├── l3_minimal.py              # Black-76 + Greeks + IV反解 + 3x3情景(含期权链裁剪)
│   │   └── l4_minimal.py              # IV因子 + RV + IV-RV信号
│   ├── strategy/
│   │   ├── engine.py                  # StrategyEngine 管道
│   │   ├── primitives.py              # 7原语 + Straddle 专用原语
│   │   └── helpers.py
│   ├── backtest/
│   │   ├── engine.py                  # 总调度器 (L3Facade双模式 + PortfolioBook)
│   │   ├── clock.py
│   │   ├── lifecycle.py              # 欧式+ITM+现金结算
│   │   └── state.py
│   ├── execution/
│   │   ├── engine.py                  # multi_leg_fill (atomic/leg_by_leg)
│   │   ├── fill_model.py
│   │   └── cost_model.py
│   ├── risk/engine.py                 # RiskEngine: 跨bar风控(现金+delta+vega+仓位上限)
│   ├── attribution/engine.py
│   └── reports/{metrics,export}.py
│
├── tests/
│   ├── test_clock.py                  # 7 tests
│   ├── test_lifecycle.py              # 5 tests
│   ├── test_strategy_primitives.py    # 8 tests
│   └── test_backtest_flow.py          # 5 tests
│
└── output/                            # 回测结果 CSV 导出
```

---

## 全链路设计

### 每个 tick 的执行顺序

```
1. 读 parquet -> MarketSnapshot

2. 生命周期检查 -> LifecycleLog (欧式+ITM+现金结算)

3. 期权链聚合 -> OptionChainSnapshot

4. L3 定价 (minimal: Black-76 | real: 同事 CalibrationPipeline)
   ├─ 期权链裁剪: 只对 |strike-F|/F < 5% 的合约反解 IV
   ├─ 解析 Greeks: delta, gamma, vega, theta, rho
   └─ 情景分析: 3x3 grid (spot +/-1% x vol +/-1%)

5. L4 因子信号: IV因子 + RV + IV-RV信号

6. 盘后风控快照 (post_trade_refresh: 记录当前敞口)

7. 策略决策 (7原语管道)
   ├─ ATMUniverse: 每标的取最接近平值的 call + put
   ├─ LiquidityFilter: 剔除价差 > 15%
   ├─ StraddleSignalBridge: 从 SignalSnapshot 读信号 (定义在 run.py)
   ├─ StraddleConstructor: 生成2条腿 (同 multi_leg_order_id)
   ├─ VegaSizer: target_vega=10
   ├─ IVRevertExit: IV回复/止盈/止损/到期 -> 平仓
   └─ NoHedge

8. 盘前风控审批 (pre_trade_check: 已有敞口+新订单 delta/vega/cash 检查)

9. 执行撮合 (ExecutionEngine, multi_leg_fill 可选)

10. 组合更新 (PortfolioBook)

11. 归因记录 + 快照归档
```

---

## 快速运行

```bash
cd layer5/option_backtest_engine
python3 -m pytest tests/ -v   # 25 passed
```

---

## 数据来源

COMEX 黄金期货(GC)和期货期权(OG)，分钟级行情，2025全年。

## 已实现功能一览

| 功能 | 状态 |
|---|---|
| Black-76 解析定价 (零依赖) | ✅ |
| Newton 反解 IV + 二分法回退 | ✅ |
| 解析 Greeks (delta/gamma/vega/theta/rho) | ✅ |
| 3x3 情景分析 | ✅ |
| L3 期权链裁剪 (strike_band=5%) | ✅ |
| L3 real 模式 (同事 CalibrationPipeline) | ✅ |
| L4 IV因子 + RV + 信号 | ✅ |
| StraddleConstructor (multi_leg_order_id) | ✅ |
| VegaSizer | ✅ |
| IVRevertExit | ✅ |
| multi_leg_fill (leg_by_leg + atomic) | ✅ |
| 欧式+ITM+现金结算 | ✅ |
| RiskEngine 跨bar风控 (delta+vega+pos限制) | ✅ |
| 25 单元测试全部通过 | ✅ |

## 从 minimal 切到 real 引擎

```python
config = EngineConfig(l3_impl="real")  # 从 "minimal" 改为 "real"
```

所有回测/风控/归因代码零改动。

---

## 本轮改动记录 (2025-07-02)

### 1. 删除 multiplier 溢出修复
- **问题**：之前检测 `contract_multiplier > 1_000_000` 后强制设为 None，回退到默认 100
- **原因**：经同事确认，这是上游数据管道 bug，数据方会修复源文件
- **修改**：
  - `data/market_data.py`：`_float_or_none()` 删除 `>1_000_000` 判断，直接透传原始值
  - `backtest/engine.py`：`PortfolioBook._mult()` 默认值从 100 恢复为 1.0
  - README 删除整个 multiplier 异常修复章节

### 2. L3 期权链裁剪
- **问题**：策略只做 ATM straddle（最接近平值的 2 条合约），但 L3 对全链条几千条合约逐个做 Newton IV 反解，99%+ 算力浪费
- **修复**：`VolSurfaceMinimal` 新增 `strike_band` 参数（默认 0.05），只对 `|strike - forward|/forward < 5%` 的合约反解 IV
- **修改**：`pricing/l3_minimal.py`、`backtest/engine.py`、`domain/models.py`（新增 `l3_strike_band` 配置项）

### 3. L3 接通同事 CalibrationPipeline (real 模式)
- **问题**：L3 minimal 是自己用纯 math 算的 Black-76 + Newton IV；同事 L3 提供了 SVI 曲面拟合 + Jackel 反解 IV，更快更准
- **如何调用**：

```
EngineConfig(l3_impl="real")
  -> BacktestEngine.__init__()
    -> L3Facade(impl="real")
      -> _init_real(): 延迟导入 layer3/pricing-engine-l3-1.1/src/fitting/fitting_pipeline.py
        -> CalibrationPipeline.calibrate_surface(option_quotes, forwards, spot)
          -> SVIVolSurface 对象（继承自 surface.py 的 VolSurface 抽象接口）
            -> .vol(strike, expiry) / .atm_vol(forward, expiry)
```

- **关键代码路径**：
  - `L3Facade._option_quote_to_dict()`：将 `OptionQuote` 转为 pipeline 需要的 `{strike, price, expiry, is_call, underlying}` 格式
  - `L3Facade._init_real()`：动态添加 `layer3/` 到 sys.path，延迟导入避免 lets_be_rational/scipy 依赖缺失
  - pipeline 返回的 `SVIVolSurface` 存入 `VolSurfaceSnapshot.surfaces`，后续模块通过 `.surfaces` 访问

### 4. RiskEngine 跨 bar 风控
- **问题**：旧版 RiskEngine 只做现金检查，没利用已有仓位的 Greeks 暴露
- **修复**：`pre_trade_check()` 新增：
  - 从 `portfolio.positions` 读取已有 delta/vega 敞口
  - 新订单敞口 + 已有敞口 不超过 `max_delta_exposure` / `max_vega_exposure`
  - 每标的持仓数不超过 `max_position_per_underlying`
  - 买方现金检查

### 5. README 对齐
- 修正 `metrircs` -> `metrics` 拼写
- 修正 `VegaSizer=1000` -> `VegaSizer=10`
- 补充 `StraddleSignalBridge` 位置说明（在 `run.py` 中定义）
- 补充 L3 双模式、期权链裁剪、跨 bar 风控说明
- 删除 multiplier 修复章节
