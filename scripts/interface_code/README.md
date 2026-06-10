# Interface Code 占位骨架说明（L3/L4/L5）

本目录用于提供一套“先跑通系统调度、后逐步替换算法实现”的最小可运行骨架。

当前目标不是实现完整量化逻辑，而是保证以下能力可用：

- 基于现有 `merged` 长表数据切片生成市场快照。
- L3/L4 作为可调用服务存在，接口稳定、内部先占位。
- L5 `BacktestEngine` 能按交易时钟循环调度全链路。
- 数据流、调用顺序、订单流转、归档流程先闭环。

---

## 1. 目录与模块说明

### `contracts.py`

定义全链路共享的数据契约（`dataclass`），包括但不限于：

- 市场对象：`InstrumentBar`、`OptionQuote`、`MarketSnapshot`、`OptionChainSnapshot`
- L3 输出：`VolSurfaceSnapshot`、`GreeksSnapshot`、`ScenarioCube`
- L4 输出：`FactorSnapshot`、`SignalSnapshot`
- L5 对象：`Position`、`PortfolioState`、`RiskSnapshot`、`Context`
- 交易对象：`OrderProposal`、`StrategyDecision`、`Fill`
- 回测输出：`BacktestResult`

说明：

- 这里的契约是骨架稳定性的核心。后续替换算法实现时，优先保证契约兼容。

### `datastore.py`

负责从 `merged` parquet 数据读入并按时间切片：

- `load_parquet_folder`: 递归加载目录下全部 parquet 并拼接。
- `MergedDataStore.trading_calendar`: 生成可回测时钟（futures 与 options 时间并集）。
- `MergedDataStore.get_market_snapshot`: 某一时刻的 `MarketSnapshot`。
- `OptionChainBuilder.build`: 从 `options_quotes` 聚合为 `by_underlier` 的 `OptionChainSnapshot`。

说明：

- 该层只做“数据适配与快照封装”，不做策略逻辑。

### `l3.py`

L3 占位引擎，包含：

- `VolSurfaceEngine`: 返回占位 surface 信息（不拟合真实曲面）。
- `GreeksEngine`: 返回 0 Greeks（不做真实 Greek 计算）。
- `ScenarioEngine`: 返回固定情景键和 0 PnL（不做真实重估值）。
- `L3EngineFacade`: 统一编排链条 `OptionChain -> Surface -> Greeks -> Scenario`。

说明：

- 当前重点是“可调用与稳定返回”，不是准确性。

### `l4.py`

L4 占位引擎，包含：

- `FactorEngine`: 返回空因子结构。
- `SignalEngine`: 支持两种模式。
	- 无信号源：返回空信号。
	- 有信号源：按 `timestamp` 拉取外部信号字典。
- `L4EngineFacade`: 统一编排 `Factor -> Signal`。

说明：

- 后续可直接替换 `FactorEngine.run` 与 `SignalEngine.run` 内部逻辑，无需改 L5 主循环。

### `l5.py`

L5 占位组件，包含：

- `LifecycleHandlerChain`: 生命周期处理链（当前可空 handler）。
- `RiskEngine`: 提供 `post_trade_snapshot` 与 `pre_trade_check` 占位审批。
- `Strategy`: 默认 `no-op`，不下单。
- `ExecutionEngine`: 用 bid/ask 做最简成交价解析。
- `PortfolioBook`: 基于 fill 更新持仓与现金（简化 avg_price 规则）。
- `AttributionEngine`: 返回占位归因结果。

说明：

- 这些组件为“系统骨架功能位”，便于后续分模块替换。

### `backtest_engine.py`

主时钟循环调度器 `BacktestEngine`，按每个 `timestamp` 执行：

1. 生命周期处理
2. 市场快照切片
3. L3 计算（占位）
4. L4 计算（占位）
5. 盘后风控快照
6. 构建 `Context`
7. 策略决策
8. 盘前风控审批
9. 执行撮合
10. 组合更新
11. 归因记录
12. 全量归档

说明：

- 这是当前阶段最关键模块，验证“引擎调度骨架”是否完整。

### `main.py`

最小启动入口：

- 组装 datastore、L3/L4 facade、L5 组件与 `BacktestEngine`
- 使用 `noop strategy` 跑完整个时钟
- 打印回测结果条数（portfolio/risk/fill）

---

## 2. 当前实现边界（非常重要）

本骨架明确**不包含**以下真实算法：

- 波动率曲面拟合
- Greeks 数学计算
- 因子工程
- 信号研究与生成
- 精细化归因分解

本骨架明确**已打通**以下系统能力：

- 数据读取与时间切片
- L3/L4/L5 调用顺序
- 风控前后检查接口
- 订单到成交的最小路径
- 持仓/现金更新
- 回测过程归档

---

## 3. 快速运行

在项目根目录执行：

```bash
python3 -m scripts.interface_code.main
```

你将看到类似输出：

- `portfolio snapshots: ...`
- `risk snapshots: ...`
- `fills: ...`

说明：

- 由于默认策略为 `no-op`，通常 `fills` 为 `0`，这是符合预期的。

---

## 4. 如何快速验证骨架是否可用

建议按下面顺序验证：

1. 先用 `no-op` 跑全时钟。
2. 确认每个 `timestamp` 都产出 portfolio/risk 归档。
3. 给 `Strategy.step` 人工返回一笔固定订单，检查是否产生 fill。
4. 检查 `PortfolioBook` 持仓数量与现金是否按预期变化。
5. 最后再逐步替换 L3/L4 占位实现。

---

## 5. 后续替换建议（按优先级）

1. 先替换 `SignalEngine` 为“外部信号表驱动”，让 L5 可以先做策略调度联调。
2. 再替换 `GreeksEngine` 与 `ScenarioEngine`，让风险约束开始有信息量。
3. 再替换 `VolSurfaceEngine` 与 `FactorEngine`，提升策略输入质量。
4. 最后细化 `AttributionEngine`，用于策略评估与回溯分析。

---

## 6. 设计原则

- 接口先行：先固定输入输出契约，再迭代内部算法。
- 可回放：保证任意时钟点都可重建上下文对象。
- 低耦合：L3/L4/L5 通过快照对象连接，避免模块间硬耦合。
- 可替换：占位引擎到真实引擎应可“平滑替换”。

---

## 7. 常见问题

### 为什么现在不直接做完整算法？

因为当前阶段的最大风险是“系统调度链条不稳定”，先把回测主循环闭环跑通，后续算法迭代才不会反复返工基础设施。

### 为什么策略默认不下单？

这是为了把“调度正确性”与“交易逻辑正确性”解耦。先证明系统能稳定跑，再单独验证策略与执行。

### 如何接入真实信号？

可在 `SignalEngine` 注入按 `timestamp` 索引的外部信号源，先不依赖内部因子即可完成联调。
