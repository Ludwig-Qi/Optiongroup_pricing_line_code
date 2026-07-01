# Option Backtest Engine (M0) —— 波动率套利 Straddle 策略

## 版本概述

本版本 (M0) 实现了从真实行情数据到策略回测的完整端到端链路。

**核心改进（相比上一版 PLACEHOLDER 骨架）：**
1. L3 定价层：不再返回空占位，用纯 math 库实现 Black-76 解析定价 + Newton 反解 IV + 3×3 情景分析
2. L4 因子层：实现 IV 因子 + RV (已实现波动率) 因子 + IV-RV 套利信号
3. 策略层：从简单的 "对所有 put 卖 1 张" 升级为 "当 IV 显著偏离 RV 时卖/买 ATM 跨式期权"
4. 生命周期：从 "按 mid 价结算" 升级为 "欧式+ITM 自动行权+现金结算"  可升级为选择
5. 多腿支持：Straddle 两腿共享 multi_leg_order_id，执行层支持 atomic/leg_by_leg 模式
6. **multiplier 异常修复**：详见下方独立章节

---

## 重要修复：multiplier int32 溢出问题

### 问题

parquet 数据中 `contract_multiplier` 列的值全部为 `2,147,483,648`（≈ 2³¹），这是 int32 符号位溢出的结果。GC 黄金期货的真实乘数是 **100**（每张合约 = 100 金衡盎司）。

如果不修复，所有现金计算会使用 2³¹ 作为乘数：
```
cash_change = fill_price × 2,147,483,648 × quantity  → 完全错误
```

### 修复方式（两处）

**1. `data/market_data.py` — 读取时过滤异常值**

在 `_DataParser._float_or_none()` 中增加溢出检测：

```python
# 合约乘数不可能超过 1,000,000，超过此值判断为 int32 overflow
if attr == "contract_multiplier" and result > 1_000_000:
    return None  # 返回 None，后续由默认值 100 替代
```

**2. `backtest/engine.py` — 默认值回退为 100**

在 `PortfolioBook._get_multiplier()` 中：

```python
def _get_multiplier(self, instrument_id, market) -> float:
    quote = market.options_quotes.get(instrument_id)
    if quote is not None and quote.multiplier is not None:
        return quote.multiplier
    bar = market.futures_bars.get(instrument_id)
    if bar is not None:
        return bar.extra.get("contract_multiplier", 100.0)
    return 100.0  # 默认 GC 乘数 (之前是 1.0)
```

### 为什么 default 是 100

| 理由 | 说明 |
|---|---|
| GC 黄金期货标准 | COMEX 黄金期货每张合约 = 100 金衡盎司，这是行业标准 |
| 数据中已确认 | `raw_symbol` 为 `GCG5`、`GCM5` 等标准 COMEX 黄金合约 |
| 期权价格单位 | mid_px 约 $10~$100 级别 — 说明单位是每盎司美元价，不是每合约价 |

### 可扩展性

后续如果支持非 GC 标的（如 ES 标普期货 multiplier=50），可以在 `EngineConfig` 中增加 `default_multiplier` 字段，按标的映射。

---

## 数据粒度说明

### 原始数据

- parquet 中 `datetime` 列的精度为**分钟级**（如 `2025-01-02 23:30:00+00:00`）
- 一天内有数百到数千行数据（同一合约每 30 分钟的行情快照）

### 策略运行粒度

- 当前策略 `run_quick.py` 在加载数据后做了**日线降采样**：
  ```python
  futures_df = futures_df.groupby(["date", "instrument_id"], as_index=False).last()
  ```
- 即：每天只取最后一条行情的**日终截面**，策略每天触发一次决策

### 是否有不匹配

| 场景 | 处理方式 |
|---|---|
| 策略需要分钟级 | 不做降采样，按原始 `datetime` 推进；`BacktestClock` 逐分钟 tick |
| 策略只需要日线 | 做 `groupby("date").last()` 降采样（当前做法） |
| IV 反解需要买卖价 | 降采样后 bid/ask/mid 仍保留，不影响 Black-76 计算 |

**当前没有不匹配**：数据是分钟级，但我们显式降采样到日线，策略每天做一次决策。如果需要分钟级策略（比如 intraday 止损），只需去掉降采样步骤、增加分钟 parquet 的 tick 推进即可。

---

## 文件结构

```
option_backtest_engine/
├── run.py                             # 唯一入口 (Straddle 策略)
├── run_quick.py                       # 轻量测试入口 (日线降采样 + 全量数据)
├── README.md                          # 本文件
├── pyproject.toml
│
├── option_engine/
│   ├── domain/models.py               # 数据契约 (含 multi_leg_fill/l3_impl/l4_impl)
│   ├── data/market_data.py            # MarketDataPortal (含 multiplier 溢出修复)
│   ├── pricing/                       # 定价引擎
│   │   ├── l3_minimal.py              # Black-76 + Greeks + IV反解 + 3×3 情景
│   │   └── l4_minimal.py              # IV因子 + RV + IV-RV信号
│   ├── strategy/
│   │   ├── engine.py                  # StrategyEngine 管道
│   │   ├── primitives.py              # 7原语 + Straddle 专用原语
│   │   └── helpers.py
│   ├── backtest/
│   │   ├── engine.py                  # 总调度器 (L3/L4 Facade + PortfolioBook, 含 multiplier 默认100)
│   │   ├── clock.py
│   │   ├── lifecycle.py              # 欧式+ITM+现金结算
│   │   └── state.py
│   ├── execution/
│   │   ├── engine.py                  # multi_leg_fill (atomic/leg_by_leg)
│   │   ├── fill_model.py
│   │   └── cost_model.py
│   ├── risk/engine.py
│   ├── attribution/engine.py
│   └── eports/{metrircs,export}.py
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

### 每个交易日 (tick) 的执行顺序

```
1. 读 parquet → MarketSnapshot
   ├─ 标的 Bar: instrument_id, bid/ask/mid/close, contract_multiplier
   └─ 期权 Quote: instrument_id, underlying_id, strike, expiration,
                  option_type, multiplier, bid/ask/mid

2. 生命周期检查 → LifecycleLog
   └─ 欧式期权 + 到期日ITM自动行权 + 现金结算

3. 期权链聚合 → OptionChainSnapshot
   └─ 按 underlying_id 分组

4. L3 定价 (VolSurfaceMinimal + GreeksMinimal + ScenarioMinimal)
   ├─ Black-76 解析定价: mid_px → Newton 反解 IV → 逐合约 IV 字典
   ├─ 解析 Greeks: 已知 F/K/T/r/σ → delta, gamma, vega, theta, rho
   └─ 情景分析: 3×3 grid (spot ±1% × vol ±1%) 全估值重定价

5. L4 因子信号 (FactorEngineMinimal + SignalEngineMinimal)
   ├─ IV 因子: 取 ATM IV
   ├─ RV 因子: 20日滚动对数收益 std × √252
   └─ 信号: IV-RV > +3% → -1 (卖波动率); < -3% → +1 (买波动率)

6. 盘后风控快照

7. 构建 Context (含所有快照)

8. 策略决策 (StrategyEngine → 7原语管道)
   ├─ ATMUniverse: 每标的取最接近平值的 call + put
   ├─ LiquidityFilter: 剔除价差 > 15%
   ├─ StraddleSignalBridge: 从 SignalSnapshot 读信号
   ├─ StraddleConstructor: 信号≠0 → 生成2条腿 (同 multi_leg_order_id)
   ├─ VegaSizer: 按 target_vega=1000 反推手数
   ├─ IVRevertExit: IV回复/临近到期/止盈50%/止损-100% → 平仓
   └─ NoHedge

9. 盘前风控审批

10. 执行撮合 (ExecutionEngine)
    ├─ leg_by_leg: 逐腿撮合 (默认)
    └─ atomic: 同 multi_leg_order_id 的腿全成交或全拒绝

11. 组合更新 (PortfolioBook)
    └─ 现金 = fill_price × multiplier(默认100) × quantity

12. 归因记录 (每tick: trade_pnl + lifecycle_pnl + unrealized + fee)

13. 快照归档
```

---

## 各模块实现细节

### L3: pricing/l3_minimal.py

**Black-76 解析定价** (`black76_price`)
- 输入: forward(F), strike(K), tau(T), rate(r), sigma(σ), is_call
- 输出: 期权理论价格
- 实现: 用 math.erf 替代 scipy.norm.cdf, 零外部依赖

**解析 Greeks** (`black76_greeks`)
- delta: dPrice/dForward
- gamma: d²Price/dForward²
- vega: dPrice/d(0.01σ)
- theta: dPrice/dt
- rho: dPrice/dr

**Newton 反解 IV** (`implied_vol`)
- 先 Newton-Raphson (60次迭代, σ₀=0.3)
- 失败回退二分法 [1e-4, 5.0] (100次迭代)
- 返回 None 表示报价 ≤ 内在价值

**VolSurfaceMinimal**
- 遍历期权链每条合约, 从 mid_px 反解 IV
- 输出: VolSurfaceSnapshot(health_flag="MINIMAL_BS")

**GreeksMinimal**
- 对组合持仓逐合约计算 Greeks, 乘数量后按标的汇总
- 如果 IV 缺失, 用 avg_price 再次反解; 仍失败用 20% 默认

**ScenarioMinimal**
- 3×3 grid: spot_bump ∈ {-1%, 0, +1%} × vol_bump ∈ {-1%, 0, +1%}
- 每种组合全估值重定价全部持仓
- 返回: ScenarioCube(by_scenario={"spot+1pct_vol-1pct": {"portfolio_pnl": ...}})

### L4: pricing/l4_minimal.py

**FactorEngineMinimal**
- 维护每个标的的 log return deque (maxlen=20)
- 每个 tick 更新: log(S_t / S_{t-1})
- RV = sqrt(252/20 × Σ(return_i - μ)²)
- ATM IV 来自 L3 surface (取最近 ATM 合约的 IV)

**SignalEngineMinimal**
- spread = IV - RV
- spread > +0.03 → signal = -1.0 (IV贵→卖跨)
- spread < -0.03 → signal = +1.0 (IV便宜→买跨)

### 策略: strategy/primitives.py 新增原语

| 原语 | 实现 | 逻辑 |
|---|---|---|
| Universe | ATMUniverse | 每标的取最接近平值(|strike-forward|最小)的 call+put |
| Filter | LiquidityFilter | 剔除 (ask-bid)/mid > 15% 的合约 |
| Signal | StraddleSignalBridge | 从 Context.signal_snapshot 读 L4 信号 |
| Constructor | StraddleConstructor | 生成2腿 (同 multi_leg_order_id, leg_id="sell_call"/"sell_put") |
| Sizer | VegaSizer | qty = max(1, floor(target_vega / |per_contract_vega|)) |
| Exit | IVRevertExit | IV-RV回复/临近dte<3/止盈50%/止损-100% → 平仓 |

### 策略引擎管道顺序

```
ATMUniverse.select → LiquidityFilter.apply → StraddleSignalBridge.evaluate
→ StraddleConstructor.build → VegaSizer.size → IVRevertExit.evaluate → NoHedge
→ StrategyDecision(order_proposals, exit_actions, ...)
```

### 生命周期: backtest/lifecycle.py

**ExpirationHandler (M0)**
- 三假设简化:
  1. 欧式期权 (只在到期日)
  2. ITM 自动行权
  3. 现金结算 (不转换标的头寸)
- ITM判断: call: 标的价 > strike; put: strike > 标的价
- 内在价值 = abs(strike - 标的价)
- 现金流 = 内在价值 × multiplier × |qty| (卖方为负)
- 用标的 close/mid/last_trade_price 作为结算价近似

### 执行: execution/engine.py

**multi_leg_fill 支持**
- `mode="leg_by_leg"` (默认): 逐腿独立撮合
- `mode="atomic"`: 同 multi_leg_order_id 的腿预检查 → 全成交或全拒绝

---

## 输出

### 控制台摘要
```
============================================================
  策略回测结果摘要
============================================================
回测周期数: N ticks
成交笔数: M
生命周期事件: K

--- 业绩 ---
起始权益: $X,XXX.XX
最终权益: $X,XXX.XX
总 PnL: $X,XXX.XX
总收益率: X.XX%
最大回撤: X.XX%
夏普比率: X.XX
年化波动率: X.XX%
============================================================
```

### CSV 文件 (output/)
- `trades.csv`: 每笔成交 (order_id, instrument_id, side, quantity, fill_price, timestamp, fee, slippage)
- `portfolio.csv`: 每个 tick 的组合状态 (timestamp, cash, realized_pnl, unrealized_pnl, total_equity, position_count)

---

## 快速运行

```bash
cd /srv/quant/research/options/OptionBackend/layer5/option_backtest_engine

# 轻量测试（全年数据 + 日线降采样）
python3 run_quick.py

# 完整入口 (Straddle 策略, 分钟级数据)
python3 run.py
```

### 运行测试
```bash
python3 -m pytest tests/ -v
# 25 passed
```

---

## 各模块参考开源库来源对照

所有参考库源码均在 `layer5/option_backend_open_source_repos/` 下。

### 参考库角色分工

| 库 | 角色 | 说明 |
|---|---|---|
| **QuantConnect Lean** | 主参考 | 事件驱动回测架构、期权证券模型、订单/成交/组合事件体系 |
| **bt** | 策略组合参考 | AlgoStack 的可组合 Algo 思想 → 映射为 7 个原语 |
| **NautilusTrader** | 系统骨架参考 | Clock 心跳 + 事件驱动设计 + 组件生命周期 |
| **zipline-reloaded** | 日历和事件参考 | session/bar 事件、trading calendar、data portal |
| **options_portfolio_backtester** | 期权组合参考 | fill_model、cost_model、期权腿 |
| **cutebacktests** | 成交细节参考 | 合约选择、intraday 期权交易模拟 |

### 逐文件对照

| 本项目文件 | 参考库 | 参考库具体源文件 | 具体参考了什么 |
|---|---|---|---|
| **`domain/models.py`** | Lean | `Lean/Common/Securities/Option/Option.cs` | 期权合约字段：strike, expiry, option_right, multiplier |
| | Lean | `Lean/Common/Orders/Order.cs` | Order 字段：order_id, status, type, created_time |
| | Lean | `Lean/Common/Orders/OrderEvent.cs` | Fill/OrderEvent：fill_price, quantity, fee |
| | Lean | `Lean/Common/Orders/Leg.cs` | Leg 多腿组合字段 |
| | Lean | `Lean/Common/Securities/SecurityHolding.cs` | Position 字段：quantity, avg_price, holding_type |
| | options_portfolio_backtester | `strategy/strategy_leg.py` | 期权腿数据结构：leg_id, option_type, strike, quantity, multiplier |
| **`data/market_data.py`** | Lean | `Lean/Common/Slice.cs` | Slice 作为每个时间点的数据快照概念 |
| | Lean | `Lean/Common/Securities/Option/OptionChain.cs` | OptionChain 按标的聚合期权 |
| | zipline-reloaded | `zipline-reloaded/src/zipline/data/data_portal.py` | DataPortal 统一数据访问入口，隐藏底层 DataFrame |
| | cutebacktests | `cutebacktests_retry/.../backtest/intraday_contracts.py` | 历史期权合约选择和 data feed 构建 |
| **`pricing/l3_minimal.py`** | **纯数学实现** | | |
| | — Black, F. (1976) | Black-76 期货期权定价公式 | 用 math.erf 替代 scipy.norm.cdf，零外部依赖 |
| | — Newton-Raphson | 数值求根法 | 反解 IV（先用 Newton-Raphson，失败回退二分法） |
| **`pricing/l4_minimal.py`** | Lean | `Lean/Algorithm/Alphas/AlphaModel.cs` | 信号从因子到交易信号的转换逻辑 |
| | bt | `bt/bt/algos.py` | 因子信号的可组合设计 |
| **`backtest/engine.py`** | Lean | `Lean/Engine/AlgorithmManager.cs` | Run() → 主循环调度：TimeSlice → 事件处理 → 策略 → 风控 → 执行 |
| | Lean | `Lean/Engine/TransactionHandlers/BrokerageTransactionHandler.cs` | 订单提交 → Fill 生成 → OrderEvent 的事件流转 |
| | NautilusTrader | `NautilusTrader/nautilus_trader/backtest/engine.pyx` | _run() 主循环结构：数据推进 → 交易所处理 → settle venues |
| | NautilusTrader | `NautilusTrader/crates/common/src/clock.rs` | Clock 作为系统心跳：advance_time() + timer 事件处理 |
| | zipline-reloaded | `zipline-reloaded/src/zipline/gens/tradesimulation.py` | AlgorithmSimulator.transform() 每个 bar 的处理函数设计 |
| **`backtest/clock.py`** | NautilusTrader | `NautilusTrader/crates/common/src/clock.rs` | Clock trait 设计：timestamp_ns() / advance_time() — 时钟作为系统心跳 |
| | NautilusTrader | `NautilusTrader/crates/common/src/timer.rs` | TimeEvent + Timer：带回调注册的时间事件（set_time_alert / set_timer） |
| | zipline-reloaded | `zipline-reloaded/src/zipline/gens/sim_engine.pyx` | session/bar 事件生成，日历天与交易日区分 |
| **`backtest/lifecycle.py`** | Lean | `Lean/Engine/AlgorithmManager.cs` | splits/dividends/delistings 的统一处理模式 |
| | Lean | `Lean/Common/Securities/Option/OptionPortfolioModel.cs` | ProcessFill 处理期权 exercise/assignment 后的持仓变更 |
| | NautilusTrader | `NautilusTrader/crates/common/src/timer.rs` | 到期日事件作为预注册的 timer alert 触发 |
| **`backtest/state.py`** | Lean | `Lean/Engine/Results/` 统计输出 | 交易事件和订单事件的记录/审计模式 |
| | zipline-reloaded | performance packet | 回测结果流式输出和累积方式 |
| **`strategy/engine.py`** | Lean | `Lean/Algorithm/QCAlgorithm.cs` (OnData) | 策略入口函数：每个 tick 被调用一次 |
| | bt | `bt/bt/core.py` (Strategy + AlgoStack) | 管道式设计：Algo 可组合 → 7 原语 |
| | options_portfolio_backtester | `engine/algo_adapters.py` | pipeline context：将市场/Greeks/信号聚合为统一上下文 |
| **`strategy/primitives.py`** | bt | `bt/bt/algos.py` (所有 Algo 子类) | 7 原语的设计原型：SelectWhere→Universe, WeighTarget→Constructor, Rebalance→Sizer |
| | Lean | `Lean/Algorithm/Alphas/AlphaModel.cs` | AlphaModel 分层：信号独立于组合构造和执行 |
| | Lean | `Lean/Common/Securities/Option/OptionFilterUniverse.cs` | 期权合约过滤：DTE/价差/流动性 |
| | options_portfolio_backtester | `strategy/strategy_leg.py` | 期权腿的构造逻辑：从期权链选择特定腿组装策略 |
| | cutebacktests | `cutebacktests_retry/.../backtest/intraday_contracts.py` | 止盈止损触发和合约选择器 |
| **`strategy/helpers.py`** | Lean | `Lean/Common/Securities/Option/OptionFilterUniverse.cs` | DTE 范围、strike 范围筛选 |
| | options_portfolio_backtester | leg filters / sizer | 按 delta/DTE/strike 筛选；按组合预算分配数量 |
| | cutebacktests | `_select_contract` | 合约选择辅助逻辑 |
| **`execution/engine.py`** | Lean | `Lean/Engine/TransactionHandlers/BrokerageTransactionHandler.cs` | SubmitOrder → Fill → OrderEvent 全流程 |
| | NautilusTrader | `NautilusTrader/nautilus_trader/backtest/engine.pyx` | process_and_settle_venues() — 成交后结算 |
| | options_portfolio_backtester | `execution/` 模块 | execution → fill_model → cost_model 的分层调用 |
| **`execution/fill_model.py`** | Lean | `Lean/Common/Orders/Fills/FillModel.cs` | bid/ask/mid/last/bar 成交价格解析；FillModelParameters 封装 |
| | cutebacktests | `cutebacktests_retry/.../backtest/intraday_pricing.py` | intraday quote/bar 触发和历史期权成交价模拟 |
| | options_portfolio_backtester | `execution/fill_model.py` | 期权成交模型：针对期权 bid/ask 价差特点 |
| **`execution/cost_model.py`** | Lean | `Lean/Common/Orders/Fees/FeeModel.cs` | 固定每合约费、按百分比等策略 |
| | Lean | SlippageModel | 基于 bid/ask spread 的滑点估算 |
| | options_portfolio_backtester | `execution/cost_model.py` | 手续费+滑点分开计算，统一写入 Fill 对象 |
| **`risk/engine.py`** | Lean | `Lean/Common/Securities/BuyingPowerModel.cs` | 可用资金计算、下单前检查 |
| | Lean | `Lean/Common/Securities/Option/OptionMarginModel.cs` | 期权保证金计算规则 |
| | Lean | `Lean/Algorithm/Risk/RiskManagementModel.cs` | 风控审批：approve/reject/reduce size |
| | NautilusTrader | `nautilus_trader/backtest/engine.pyx` | _kernel.risk_engine — 风控作为策略和执行之间的独立拦截层 |
| **`attribution/engine.py`** | Lean | `Lean/Engine/Results/` + `SecurityHolding.cs` | statistics builder 的 PnL 分解（trade PnL / fee / holding PnL） |
| **`reports/metrics.py`** | Lean | `Lean/Engine/Results/StatisticsBuilder.cs` | 回测统计指标：总收益、夏普比率、最大回撤、盈亏比 |
| | bt | `bt/core.py` | 绩效指标计算函数库 |
| **`reports/export.py`** | zipline-reloaded | tearsheet + performance 输出 | 回测结果输出格式设计 |
| **`run.py`** | Lean | `Lean/Engine/AlgorithmManager.cs` | Launcher → AlgorithmManager.Run() 的启动模式：配置注入 → 引擎装配 → 结果输出 |
| | NautilusTrader | `nautilus_trader/backtest/engine.pyx` | BacktestEngine.run(start, end) — 统一 run() + end() 清理 |

### NautilusTrader Clock + Timer 参考核心设计

```
Clock trait:
  - timestamp_ns() → 当前时间
  - advance_time(ns) → 推进时间 + 触发到期的 timer
  - set_time_alert(name, callback) → 注册未来触发的事件
  - set_timer(name, interval, callback) → 周期性事件

Timer:
  - TimeEvent { name, event_id, ts_event, ts_init }
  - 按 ts_event 排序的 BinaryHeap
  - advance_time() 遍历到期的 timer 并触发回调
```

我们的 `BacktestClock` 当前只有基本推进，后续可以加入 `set_time_alert` / `set_timer` 模式用于到期提醒和定期风控。

### NautilusTrader 主循环参考

```
while True:
    data = data_iterator.next()
    if data is None and no more timers: break
    if data.ts_init > end_ns: break
    # 1. 推进时钟
    advance_time(data.ts_init)
    # 2. 数据推送到交易所
    exchange.process_quote_tick(data)
    # 3. 处理 + 结算所有交易所消息
    process_and_settle_venues(data.ts_init)
```

我们的 `BacktestEngine._run_tick()` 参考了这个结构——但因为是日线粒度，每个 tick 是完整的一个日期，所以我们先做完所有处理再进入下一天。

---

## 数据来源说明

| 字段 | 值 | 含义 |
|---|---|---|
| `exchange` | `XCEC` | 交易所标识（对应 COMEX） |
| `leaf_name` | `gc_options` / `gc_futures` | 数据集名 |
| `publisher_id` | `1` | 单一数据 vendor（Bloomberg 或类似） |
| `raw_symbol` | `OGM5 P2700` 等 | 黄金期权（OG = Gold Option），M5 = 2025年6月合约 |
| 期货 symbol | `GCM5`, `GCG5` 等 | GC = Gold Comex |
| 时间粒度 | `00:00 ~ 23:59` 每天 | **分钟级数据** |
| 数据覆盖 | 2025 全年（441 天） | 完整的 1 年 |

---

## 已实现功能一览

| 功能 | 状态 |
|---|---|
| Black-76 解析定价 (零依赖) | ✅ |
| Newton 反解 IV + 二分法回退 | ✅ |
| 解析 Greeks (delta/gamma/vega/theta/rho) | ✅ |
| 3×3 情景分析 (spot±1%×vol±1%) | ✅ |
| IV 因子 + RV 因子 (20日滚动) | ✅ |
| IV-RV 套利信号 | ✅ |
| ATMUniverse (取最接近平值的 call+put) | ✅ |
| LiquidityFilter (价差过滤) | ✅ |
| StraddleConstructor (两腿共享 multi_leg_order_id) | ✅ |
| VegaSizer (按目标 vega 预算反推手数) | ✅ |
| IVRevertExit (IV回复/止盈/止损/到期退出) | ✅ |
| multi_leg_fill (leg_by_leg + atomic) | ✅ |
| 欧式+ITM自动行权+现金结算 | ✅ |
| multiplier int32 溢出修复 | ✅ |
| 日线降采样 + 分钟级兼容 | ✅ |
| 25 个单元测试全部通过 | ✅ |

---

## 待实现 (按优先级)

| 功能 | 优先级 | 如何升级 |
|---|---|---|
| 真实 SVI 曲面拟合 | P1 | 改 L3Facade impl="real" |
| 多因子 L4 模型 | P1 | 替换 FactorEngineMinimal |
| 美式行权 | P1 | ExpirationHandler 加 exercise_style="american" |
| 实物交割 | P2 | 结算后转标的期货头寸 |
| 保证金模型 | P2 | RiskEngine 加 SPAN 规则 |
| Greeks 精细归因 | P2 | 逐项 delta/gamma/theta/vega 分解 |
| Delta 对冲 | P3 | NoHedge → DeltaHedge |
| 分钟级策略 | P3 | 去除日线降采样，按分钟 tick 推进 |

---

## 从 minimal 切到 real 引擎

因为接口契约一致, 切换只需改 EngineConfig 的两个字段:

```python
config = EngineConfig(
    ...
    l3_impl="real",    # 从 "minimal" 改为 "real"
    l4_impl="real",
)
```

所有回测/风控/归因代码零改动。建议用同一段历史数据跑 minimal 和 real 对比结果作为回归验证。
