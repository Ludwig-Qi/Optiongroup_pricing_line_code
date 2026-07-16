# Layer5 期权回测引擎 — 问题分析报告

> **范围**：`OptionBackend/heyuzhang_workspace/layer5/option_backtest_engine`  
> **整理时间**：2026-07-16  
> **依据**：`layer5_audit_report.html`、`layer5_fix_implementation_report.html`、`layer5_change_report_from_feedback.html`、`事件驱动框架接口细节优化stage2.md`

---

## 1. 总体结论

Layer5 是期权系统中的**回测层**，负责把行情数据、Layer3 波动率曲面/Greeks、Layer4 因子信号、策略规则、风控、执行、组合账本、归因和报告串成一条分钟级回测链路。

| 阶段 | 结论 |
|------|------|
| 2026-07-07 审计 | 代码可跑通最小 demo，**不能作为可信的研究回测结果** |
| 2026-07-08 修复 | 推进到「可审计、可 fail fast、可跑 1 天分钟级真实 Layer3 链路」 |
| 当前（Stage2） | 核心闭环 bug 已修，**结构性接口/文档/评估层问题仍待收敛** |

---

## 2. 已修复的核心问题（2026-07-08）

| # | 原问题 | 解决办法 | 验证 |
|---|--------|----------|------|
| 1 | `_run_tick()` 未返回更新后的 `portfolio` | 主循环改为 `portfolio = self._run_tick(...)` | `test_portfolio_state_carries_across_ticks` |
| 2 | `run.py` 用 `groupby(...).last()` 压成日频 | 删除日频降采样，保留原始 `datetime` | 真实链路 1259 ticks |
| 3 | 默认 `l3_impl="minimal"`，L3 失败 fallback 占位 | 改为 `l3_impl="real"`，新增 `layer3_adapter.py` | `python run.py` 走真实 Layer3 |
| 4 | 新订单 delta/vega 未纳入风控 | `attach_order_greeks()` + `RiskEngine._check_order()` | 回归测试覆盖 |
| 5 | tick 级 `try/except` 吞掉异常 | 主循环不再吞异常；数据不足显式 skip/stale | 调试暴露 tau/multiplier 等问题 |
| 6 | monkey patch Layer3 / `builtins.print` | 取消全局 patch，adapter/wrapper + 局部 `redirect_stdout` | Layer3 源码零改动 |
| 7 | naive timestamp 默认 UTC，tau 用 `.days` 截断 | `market_timezone` 默认 `America/Chicago`，tau 用 `total_seconds()` | 0DTE 合约不再除零 |
| 8 | `exit_actions` / `hedge_actions` 未执行 | 转反向平仓/对冲订单进入执行链路 | exit action 成交测试 |
| 9 | `PortfolioBook` PnL/减仓/反手/asset_type 不完整 | 重写 `apply_fills()`，支持 open/reduce/close/flip | 多场景单元测试 |
| 10 | 绩效起点用 `portfolio_history[0]` | `BacktestResult.initial_equity` + 初始资金 | metrics 测试 |
| 11 | 滑点不影响成交价，fee 不乘 multiplier | `CostModel.apply()` 调整 fill price + multiplier fee | 成本模型测试 |

**修复后验证指标**（1 天分钟级 GC 数据）：

- 单元测试：31 passed
- 回测 ticks：1259（分钟级，非日频）
- 成交笔数：428
- 起始权益：$1,000,000.00
- 最终权益：$2,715,816.50（乘数清洗后量级正常）

---

## 3. 原始审计问题清单（修复前）

### 3.1 Critical（4 项）

| 位置 | 问题 | 影响 |
|------|------|------|
| `backtest/engine.py` | `_run_tick()` portfolio 未 return 回主循环 | 持仓/现金无法跨 tick 传递 |
| `run.py:26-30` | 分钟数据 `groupby(...).last()` 压成日频 | 典型未来函数 |
| `engine.py` + `run.py` | `l3_impl="minimal"` 或 L3 失败 fallback 占位 | 曲面/Greeks 可能是假数据 |
| `risk/engine.py` + `engine.py` | 风控只看已有持仓 Greeks，不含新订单 | 新开仓限额可能失效 |

### 3.2 High（9 项，节选）

| 位置 | 问题 |
|------|------|
| `engine.py:221` | tick 异常被 `try/except` 吞掉 |
| `engine.py:78-123` | monkey patch `MarketIVProcessor` 和 `builtins.print` |
| `lifecycle.py` / `l3_minimal.py` / `l4_minimal.py` | 时区默认 UTC，到期只比较 UTC date |
| `strategy/engine.py` + `backtest/engine.py` | exit/hedge action 未进入订单执行 |
| `PortfolioBook.apply_fills()` | PnL 公式、asset_type、减仓/反手处理错误 |
| `reports/metrics.py` | 绩效起点不是初始权益 |
| `cost_model.py` | 滑点不影响成交价，fee 不乘 multiplier |

---

## 4. 当前仍待解决的问题（Stage2）

### 4.1 P0 — 最高优先级

#### 4.1.1 L5 → L3 接口合同未文档化

**现状**

- L5 主循环统一使用 `MarketSnapshot`
- L3 不直接接受 `MarketSnapshot`，由 `layer3_adapter.py` 做结构翻译：
  - 曲面拟合：`option_quotes + forwards + as_of`
  - 定价/Greeks：`VanillaOption + market_data`

**问题**

- 接口合同只存在于 adapter 实现里，无独立 schema/文档
- L3 版本升级时 adapter 容易静默失配

**建议**

- 单独整理 `L5_to_L3_interface_contract.md`
- 明确 `fit_surface()` 和 `calculate()` / `portfolio_greeks()` 两类输入合同
- 补结构校验层

---

#### 4.1.2 `MarketSnapshot` 是单时点切片，不含历史

**现状**

- 每个 bar 的 `MarketSnapshot` 只有当前时点数据
- 不包含多根历史 bar，也不是 rolling window 对象

**问题**

- 文档容易让人误以为「因子层从 snapshot 直接拿历史」
- 历史窗口实际来自引擎对象跨 bar 累积（如 L4 的 deque 状态）

**建议**

- 技术文档显式声明：`MarketSnapshot` = 单时点切片
- 因子引擎章节单独标记历史来源

---

#### 4.1.3 `VegaSizer` sizing 语义错位

**现状**

- `VegaSizer` 读 `ctx.greeks_snapshot.by_instrument` 中的 vega
- 该 snapshot 偏向「已有组合持仓 Greeks」
- 新订单 Greeks 是后面 `attach_order_greeks()` 才补上

**问题**

- sizing 阶段可能没有「目标合约独立 vega」
- 语义错位，可能导致仓位 sizing 错误

**建议**

- 明确 VegaSizer 基于「目标合约 vega」还是「已有组合 vega」
- 若是前者，sizing 前先给候选订单补 Greeks 或重算

---

#### 4.1.4 输出面过宽，归因口径不可靠

**现状**

- 主循环同时做 `attribution.record()` 并输出 summary、metrics、trades、portfolio
- Greeks attribution 已确认口径不对

**问题**

- 运行日志、组合快照、绩效报表、错误归因混在一起
- 框架未稳定前，错误结果容易被下游继续使用

**建议**

- 现阶段移除归因和报表输出，**只保留 `day_log`**
- 目录结构：`day_log/YYYY-MM-DD.parquet` 或 `.csv`
- 长表字段至少包含：`datetime`、`instrument_id`、`symbol`、价格字段、`pos`、`cash`、`total_equity`
- 评估层单独重做，拆成「绩效评估」和「Greeks attribution」两块

---

### 4.2 P1 — 次优先级

| # | 问题 | 说明 |
|---|------|------|
| 1 | price 选取规则未配置化 | `_valid_price()` 顺序 mid → last → (bid+ask)/2 写死在 adapter |
| 2 | forward 提取逻辑未文档化 | `_forward()` 优先级和 futures 不完整时的退化行为未说明 |
| 3 | 单 expiry vs 多 expiry 曲面边界 | `SingleExpirySVISurface` 只是降级结构，不能当完整曲面 |
| 4 | stale surface 缺少监控 | 连续多 bar 复用旧曲面时只有 health_flag，无统计/告警 |
| 5 | 时间/时区语义分散 | `timestamp`、`as_of`、`expiry`、`tau` 处理分散在多个模块 |
| 6 | trading calendar 是 data-driven | 从输入 timestamp 并集反推，非 exchange calendar |
| 7 | 文档与代码校验机制缺失 | 结论对但实现细节不精确，容易误读 |

---

## 5. 已知设计风险（修复后仍保留）

| 风险 | 说明 |
|------|------|
| 单 expiry SVI 非完整曲面 | 只能查询拟合的 expiry，不能 IV 插值到其他 expiry |
| stale surface carry-forward | 数据不足时复用旧曲面，可审计但可能偏离真实市场 |
| GC multiplier=100 是品种兜底 | 多品种需进配置表，当前只针对 GC |
| Layer4 是占位实现 | `l4_minimal.py` 仅为跑通链路，非正式因子层 |
| 策略结果 ≠ 策略有效 | 链路跑通，74% 最大回撤说明参数仍需业务验收 |
| 合约乘数哨兵值 | 原始数据 `2147483647` 已清洗为 100.0，原始值保留在 `extra` |

---

## 6. 架构与数据流概览

```
run.py
  └─ load_parquet_folder()          # 读取 futures/options parquet
  └─ MarketDataPortal               # 构造 MarketSnapshot（单时点切片）
  └─ BacktestEngine.run()           # 主循环
       ├─ L3Facade (layer3_adapter)  # MarketSnapshot → Layer3 输入
       ├─ L4Facade (l4_minimal)     # 因子信号（占位）
       ├─ StrategyEngine             # 生成 order_proposals / exit / hedge
       ├─ RiskEngine                 # pre-trade 风控（含订单 Greeks）
       ├─ ExecutionEngine            # 成交
       ├─ PortfolioBook              # 组合账本
       ├─ LifecycleEngine            # 到期/行权
       └─ reports / attribution      # 输出（Stage2 建议收缩为 day_log）
```

**关键认知**

1. L3 和 L5 之间的真实接口 = adapter 里的翻译逻辑，尚未沉淀为独立合同
2. L5 的历史窗口 ≠ snapshot 自带，而是引擎对象跨 bar 累积

---

## 7. 推荐修复顺序

1. 补 `L5 → L3` 接口合同文档，消除输入输出对象认知混乱
2. 补 L4 历史窗口来源和跨 bar 状态说明
3. 收缩输出面，移除当前归因和报表，只保留按日落盘的 `day_log`
4. `day_log` 稳定后，修 `VegaSizer` sizing 语义
5. 补 trading calendar、时间语义、price/forward 口径说明和校验
6. 给 stale surface、forward/price 口径补监控和文档
7. 单独重做评估层（绩效指标 + Greeks attribution）

---

## 8. 关键文件索引

| 文件 | 职责 |
|------|------|
| `run.py` | 入口，数据加载，引擎启动 |
| `option_engine/backtest/engine.py` | 主回测循环、PortfolioBook、L3/L4 Facade |
| `option_engine/integrations/layer3_adapter.py` | L5 ↔ L3 适配器 |
| `option_engine/data/market_data.py` | parquet 加载、snapshot 构造、multiplier 清洗 |
| `option_engine/risk/engine.py` | pre-trade/post-trade 风控 |
| `option_engine/execution/cost_model.py` | 手续费、滑点 |
| `option_engine/strategy/primitives.py` | VegaSizer、策略组件 |
| `option_engine/reports/metrics.py` | 绩效指标 |
| `option_engine/attribution/engine.py` | Greeks 归因（口径待重做） |
| `tests/test_regression_layer5_fixes.py` | 关键修复回归测试 |

---

## 9. 相关文档

| 文档 | 内容 |
|------|------|
| `layer5_audit_report.html` | 2026-07-07 完整审计（4 Critical + 9 High） |
| `layer5_fix_implementation_report.html` | 2026-07-08 修复实现报告 |
| `layer5_change_report_from_feedback.html` | 根据反馈修订的更改报告 |
| `layer5_output_cleanup_stage2_report.html` | Stage2 输出整理报告 |
| `事件驱动框架接口细节优化stage2.md` | Stage2 待修改清单 |
| `layer5_presentation_script.html` | Layer5 工作讲稿 |

---

## 10. 一句话总结

Layer5 最需要改的不是表面代码风格，而是两类**认知层面会反复出错**的地方：

- **L3 和 L5 之间真实的市场数据接口到底长什么样**
- **L5 的历史窗口不是从 snapshot 里拿，而是靠引擎对象跨 bar 累积**

Critical 级别的回测闭环 bug 已在 2026-07-08 修复；当前最紧迫的是**接口文档化、输出面收缩（只保留 day_log）、VegaSizer 语义修正，以及评估层与主循环解耦**。
