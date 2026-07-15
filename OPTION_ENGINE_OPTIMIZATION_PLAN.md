# 面向期权量化的 Layer5 回测引擎优化方案（NautilusTrader × QuantConnect Lean）

> 研究日期：2026-07-15
> 定位：本文是 [NAUTILUS_EVENT_DRIVEN_OPTIMIZATION.md](./NAUTILUS_EVENT_DRIVEN_OPTIMIZATION.md)（下称《Nautilus 研究》）的姊妹篇与最终整合方案。
> 《Nautilus 研究》回答"事件驱动引擎的正确骨架长什么样"；本文回答"期权量化专属的领域模型应该长什么样"，并把两者合并为一条正确性优先的实施路线。
> 本文范围：架构研究与实施方案，不引入 NautilusTrader / Lean 运行时依赖，不修改现有业务代码。

## 0. 文档定位与阅读顺序

| 文档 | 回答的问题 | 主要参考对象 |
|---|---|---|
| 《Nautilus 研究》 | 事件时序、Cache-then-publish、撮合闭环、数据流式访问、Phase 0–5 骨架路线 | NautilusTrader |
| 本文 Part I | 期权链宇宙、行权/指派、可插拔定价、保证金买入力、reality-modeling | QuantConnect Lean |
| 本文 Part II | Lean 期权模型嵌入 Phase 0–5 的哪个阶段、三方组件映射 | 两者整合 |
| 本文 Part III | 最终实施路线：各阶段改动重点、验收标准、回滚边界 | 两者整合 |

阅读顺序建议：先读《Nautilus 研究》第 1–5 章建立现状认知（当前主循环模型、P0 正确性缺陷、性能瓶颈证据等级），再读本文。本文不重复《Nautilus 研究》已有内容，仅在需要处引用其章节号。

## 1. 执行摘要

当前 Layer5（`option_backtest_engine/`）虽然名义上是期权回测引擎，但从领域模型完整度看，它对"期权"的建模是残缺的：

1. **到期结算与持仓记账互相矛盾**：`ExpirationHandler` 用 `pos.asset_type` 字符串判断 call/put 决定 ITM 方向，而 `PortfolioBook` 开仓时把所有新仓硬编码为 `"put_option"`——任何 call 持仓到期都会按 put 结算。
2. **没有保证金/买入力约束**：`RiskEngine._check_order` 只检查买方现金（`cost > portfolio.cash`），卖出期权（收权利金、占保证金）完全不占用任何资金约束，卖方策略的资金曲线不可信。
3. **行权/指派是旁路直改组合**，不产生订单事件：`portfolio.cash += cf` 直接改状态，绕过执行链路，导致成交记录、归因、审计日志都看不到到期现金流对应的"交易"。
4. **滑点不进成交价**：`CostModel.apply` 把 slippage 记为字段但 `fill_price` 原样保留，回测收益系统性偏乐观。
5. **期权链筛选发生在策略层的每 tick 全量扫描**：`ATMUniverse.select` 每 tick 对全部 `options_quotes` 做列表推导找 ATM，没有数据层的链结构索引与声明式过滤。

QuantConnect Lean 是目前开源界期权领域模型最完整的回测引擎（美股期权、指数期权、期货期权全覆盖，行权/指派/保证金/定价全部插件化）。本文提炼其六个可移植的设计：

- 期权链作为一等公民数据结构 + 声明式可组合的宇宙过滤器（`OptionFilterUniverse`）；
- 行权/指派/到期建模为订单事件（`OptionExerciseOrder → OrderEvent`），进入统一订单流；
- 定价与 Greeks 为 per-security 可插拔模型（`IOptionPriceModel`），带近似回退开关；
- 期权保证金与买入力模型（`IBuyingPowerModel` / `OptionMarginModel`）；
- fill/fee/slippage/settlement/volatility/exercise/assignment 全部 security 级可替换（reality-modeling 哲学）；
- Greeks/IV 预计算宇宙数据与逐 tick 精确定价分离（避免每 tick 全链重算）。

结论不变：**先修正确性（Phase 0），再做性能（Phase 1），后做事件驱动改造（Phase 3–4）**。Lean 的期权模型主要落在 Phase 0（到期结算修复、保证金校验）和 Phase 4（exercise/assignment 进订单状态机）；期权链与 Greeks 可见性落在 Phase 1–2。

---

# Part I：QuantConnect Lean 期权回测设计研究

## 2. Lean 引擎期权处理总览

Lean 的回测主循环（`AlgorithmManager`）同样是单线程时间推进，但它与当前 Layer5 的本质区别在于**领域对象的完整度和模型的插件化边界**：

- 每个时间步交付给算法的是 `Slice` 对象，其中 `Slice.OptionChains` 是按标的分组的 `OptionChain`，每个 `OptionContract` 自带 `BidPrice/AskPrice/Strike/Expiry/Right/ImpliedVolatility/Greeks/UnderlyingLastPrice`；
- 每个 `Option` security 上挂着一组可替换模型：`FillModel`、`FeeModel`、`SlippageModel`、`SettlementModel`、`VolatilityModel`、`PriceModel`、`OptionExerciseModel`、`OptionAssignmentModel`、`BuyingPowerModel`（即 `MarginModel`）；
- 引擎负责在正确的时点调用这些模型：数据到达时更新链与波动率，订单提交时问 BuyingPowerModel，成交时问 FillModel+FeeModel+SlippageModel，到期/指派检查时问 ExerciseModel/AssignmentModel。

Lean 官方对 reality-modeling 的表述："模型默认假设交易高流动性资产，若交易量大或标的流动性差，应自定义模型使其更真实"。这句话背后的架构含义是：**回测真实度的每一个维度都是一个独立的、可单独替换的接口，而不是散落在引擎主循环里的 if 分支**。

### 2.1 与当前 Layer5 的总体对照

当前 Layer5 其实已经有"模型化"的雏形（`FillModel`、`CostModel`、`ExpirationHandler` 都是独立类），问题在于：

1. 接口没有抽象（没有 ABC/Protocol），无法替换实现做敏感性分析；
2. 模型职责切分错误（CostModel 算了滑点却不作用于价格；ExpirationHandler 直改 cash 绕过执行链）；
3. 缺失关键模型（BuyingPowerModel、AssignmentModel、VolatilityModel 完全没有）。

## 3. 期权链宇宙与筛选：`IOptionChainProvider` / `OptionFilterUniverse`

### 3.1 Lean 的设计

Lean 把"哪些期权合约在宇宙内"分成三层：

1. **ChainProvider 层**（`IOptionChainProvider.GetOptionContractList(symbol, date)`）：给定标的与日期，返回当日全部可交易合约的 Symbol 列表。回测实现 `BacktestingOptionChainProvider` 从持仓量文件读取，外面包一层 `CachingOptionChainProvider` 做按日缓存——同一天的重复查询不再触盘。
2. **FilterUniverse 层**（`SetFilter(universe => ...)`）：声明式、可链式组合的过滤器，支持 `.strikes(-2, +2)`（相对 ATM 的行权价档位）、`.expiration(0, 90)`（DTE 范围）、`.delta(0.25, 0.75)`、`.implied_volatility(...)`、`.open_interest(...)` 等。过滤发生在**数据订阅层**，未通过过滤的合约根本不会产生数据事件。
3. **Chain 消费层**：策略在 `OnData` 中拿到的 `OptionChain` 只包含已过滤合约，直接按 Greeks/Strike 排序选择。

关键点：过滤用的 Greeks/IV 是**前一交易日收盘的预计算值**（daily pre-calculated），Lean 明确不允许在宇宙过滤阶段自定义 Greeks 口径——把"粗筛"与"精确定价"分离，粗筛用便宜的预计算数据，精确定价只对通过粗筛的少量合约执行。

### 3.2 当前实现的差距

```77:84:quant-server-option-main/OptionBackend/layer5/option_backtest_engine/option_engine/data/market_data.py
class OptionChainBuilder:
    def build(self, market):
        grouped = {}
        for q in market.options_quotes.values():
            u = q.underlying_id
            if u is None: continue
            grouped.setdefault(u, []).append(q)
        return OptionChainSnapshot(timestamp=market.timestamp, by_underlier=grouped)
```

- `OptionChainSnapshot` 只是"按标的分组的报价列表"，没有按到期/行权价的二级索引，任何"找最近到期""找 ATM"都要线性扫描；
- `ATMUniverse.select`（`strategy/primitives.py:72-85`）每 tick 对全部报价做列表推导 + `min(key=...)`，即《Nautilus 研究》§5.1 表中"每 tick 扫描 options 寻找最近到期/ATM"瓶颈的策略层版本；
- `L4Facade` 内部（`pricing/l4_minimal.py:39-70`）还有一份独立的同类扫描——同一件事在数据层、因子层、策略层做了三遍；
- 过滤条件（`LiquidityFilter` 的相对价差阈值）写死在策略原语实例里，没有统一的声明式表达，引擎无法据此在数据加载阶段做列裁剪/predicate 下推。

### 3.3 移植方案

1. **链结构升级**：`OptionChainSnapshot` 增加二级索引 `by_underlier[uid].by_expiry[exp]`，构建时一次性排序（按 strike），并缓存每个到期的 ATM 索引位（给定 forward 用 `bisect` 找 ATM 是 O(log n)，替代每策略每 tick 的 O(n) `min` 扫描）。
2. **声明式 ChainFilter**：定义 `ChainFilterSpec`（dataclass：`dte_range`、`strike_offsets`（相对 ATM 档位）、`min_volume`、`max_rel_spread`、`delta_range?`），由引擎在构建链快照时应用；策略原语 `Universe/Filter` 退化为消费已过滤链的薄层。`ChainFilterSpec` 同时是数据层 predicate 下推的输入（Phase 1 分区读取时只加载可能通过过滤的合约）。
3. **粗筛/精算分离**（对应 Lean 的 daily pre-calculated Greeks）：宇宙过滤若需要 Greeks/IV，使用上一 tick 的 L3 结果（`as_of` 明确为 t-1），不触发当前 tick 的重新定价；精确 Greeks 只对通过过滤的候选合约与已持仓合约计算。这直接削减 L3 `run_all` 的输入规模。
4. **ChainProvider 缓存语义**：对日频回测，同一交易日内链的"成员构成"（合约列表）不变，只有报价变——成员列表按日缓存，报价按 tick 更新，对应 Lean `CachingOptionChainProvider` 的思路。

## 4. 行权 / 指派 / 到期：`IOptionExerciseModel` / `IOptionAssignmentModel`

### 4.1 Lean 的设计

Lean 把行权和指派统一建模为**订单**：

- 到期或手动行权时，引擎生成 `OptionExerciseOrder`，交给 `IOptionExerciseModel.OptionExercise(option, order)`，返回一组 `OrderEvent`（含成交价=行权价、数量、方向、是否 ITM、是 exercise 还是 assignment 的标记）；
- 默认实现 `DefaultExerciseModel`：全量成交、零费用；OTM 到期产生 lapse（作废）事件而不是静默消失；
- 空头仓位的被指派由 `IOptionAssignmentModel` 模拟（默认在 ITM 达到阈值时触发），同样产出订单事件；
- 现金结算 vs 实物交割由 `SettlementType`（CASH / PHYSICAL_DELIVERY）区分：实物交割会真的在组合里建立/交割标的仓位（期货期权到期变成期货持仓），现金结算只产生现金流；
- 因为一切都是 OrderEvent，行权/指派自动出现在成交记录、费用统计、组合变动审计里，与普通交易同构。

### 4.2 当前实现的缺陷（Phase 0 修复对象）

```16:22:quant-server-option-main/OptionBackend/layer5/option_backtest_engine/option_engine/backtest/lifecycle.py
            is_c = "call" in pos.asset_type.lower()
            is_itm = (upx > spx) if is_c else (spx > upx)
            intrinsic = abs(spx-upx) if is_itm else 0.0
            cf = intrinsic * mult * abs(pos.quantity)
            if pos.quantity < 0: cf = -cf
            pb = Position(position_id=pos.position_id, instrument_id=pos.instrument_id, symbol=pos.symbol, quantity=pos.quantity, avg_price=pos.avg_price, multiplier=mult, asset_type=pos.asset_type, strategy_id=pos.strategy_id, open_timestamp=pos.open_timestamp)
            portfolio.cash += cf; portfolio.realized_pnl += cf; to_remove.append(i)
```

逐条对照：

| # | 缺陷 | 后果 |
|---|---|---|
| 1 | `is_c` 依赖 `pos.asset_type`，但 `PortfolioBook` 开仓硬编码 `asset_type="put_option"` | 所有 call 持仓按 put 的 ITM 方向结算，方向性错误 |
| 2 | `cf` 同时加进 `cash` 和 `realized_pnl`，而持仓成本（权利金）已在开仓时从 cash 扣除 | 与 `total_equity = cash + realized + unrealized` 口径叠加后存在双重计入风险（《Nautilus 研究》§4 已提示） |
| 3 | 直改 `portfolio`，不产生 Fill/OrderEvent | 到期现金流在成交表、归因、day log 中不可见，审计断裂 |
| 4 | `_is_expiring` 依赖当日 `market.options_quotes` 里恰好存在该合约的行 | 到期日数据缺行则持仓永不到期（僵尸仓位）；《Nautilus 研究》§9.3 "到期事件应由 CalendarPolicy 定义，不依赖偶然存在的数据行" |
| 5 | 无 lapse 事件区分：OTM 到期与 ITM 结算共用同一移除路径，仅 reason 字符串不同 | 下游无法统计作废率 |
| 6 | 无指派模型、无实物交割：期货期权（本项目标的是 GC 期货期权）到期 ITM 应转为期货持仓或明确声明现金结算口径 | 结算口径未声明，结果不可解释 |

### 4.3 移植方案

1. **接口化**：定义 `OptionExerciseModel`（输入：到期持仓 + 结算价来源；输出：`ExerciseOrderEvent` 列表，字段含 `is_itm/is_assignment/settlement_type/intrinsic/cash_flow`），`ExpirationHandler` 改为其默认实现。
2. **事件入流**：exercise 事件不再直改 `portfolio`，而是作为特殊 Fill 走 `PortfolioBook.apply_fills` 同一入口（Phase 0 过渡形态），Phase 4 后进入 SimulatedVenue 的订单状态机（终态形态）。
3. **到期判定与数据解耦**：合约的 `expiration` 在建仓时就写入 `Position`（或由 instrument 定义表提供），到期检查基于 CalendarPolicy 而非当日行情行的存在性。
4. **结算类型显式化**：`EngineConfig` 增加 `settlement_type`（现阶段只实现 CASH，但字段必须存在并写入 run metadata）；实物交割留到 Phase 4（需要 venue 能建立期货仓位）。
5. **call/put 来源修正**：`asset_type` 从 `OptionQuote.option_type` 在开仓时正确带入（这是 `PortfolioBook` 的一行级修复，列入 Phase 0）。

## 5. 可插拔定价与 Greeks：`IOptionPriceModel` / `QLOptionPriceModel`

### 5.1 Lean 的设计

- `IOptionPriceModel.Evaluate(security, slice, contract)` 返回 `OptionPriceModelResult`（理论价 + IV + 全套 Greeks），per-security 赋值：`option.PriceModel = OptionPriceModels.BlackScholes()` / `BinomialCoxRossRubinstein()` 等；
- `QLOptionPriceModel` 是 QuantLib 后端的通用封装，注入三个估计器（underlying vol / risk-free rate / dividend yield），并有 `EnableGreekApproximation` 开关：解析 Greeks 不可得时用数值差分近似，而不是报错或静默缺失；
- 另一条路线 `IndicatorBasedOptionPriceModel` 用指标化 IV/Greeks（支持 call-put pair 的 IV smoothing），增量更新而非全量重算；
- 宇宙层的 Greeks 是前日预计算，逐 tick 的精确 Greeks 只对已订阅合约计算——计算量与"关注的合约数"成正比，不与"全链合约数"成正比。

### 5.2 当前实现的差距

- `L3Facade`（`backtest/engine.py:100-170` 区域）用 `l3_impl="minimal"/"real"` 字符串分支 + `sys.path` monkey patch 切换实现，两条路径的输出口径（surface 是否 placeholder、Greeks 是否有值）不一致且对调用方不透明——《Nautilus 研究》P0-5 指出 minimal 模式下 L4 可能根本不产生信号；
- real 模式每 tick 新建 `CalibrationPipeline` 重拟合 SVI（《Nautilus 研究》§5.1 表第 6 行），没有"只对关注合约精确定价"的裁剪；
- 没有 Greeks 近似回退：QuantLib 不可用时 minimal 的解析 Black-76 与 real 的 QuantLib 结果口径差异未声明。

### 5.3 移植方案

1. **显式 `PriceModel` 协议**：`evaluate(contracts, market, as_of) -> PriceModelResult`（理论价 + IV + Greeks + `model_id` + `is_approximation` 标记），`L3Facade` 的 minimal/real 收敛为该协议的两个实现，由 `EngineConfig` 注入，删除 monkey patch（演进分支已有显式 adapter，Phase 0 合并）。
2. **计算范围裁剪**：精确定价的输入 = 已持仓合约 ∪ 通过 ChainFilter 的候选合约（见 §3.3 第 3 条），不再是全链。
3. **近似回退开关**：对应 `EnableGreekApproximation`——解析 Greeks 失败时允许 bump-and-revalue 数值近似，结果打 `is_approximation` 标记进入 run metadata。
4. **曲面拟合节流**：SVI 按 cadence/输入变化触发重拟合，其余 tick 用最新有效曲面（`stale` 带最大陈旧时间上限），细节见《Nautilus 研究》§12.3，本文不重复。

## 6. 期权保证金与买入力：`IBuyingPowerModel` / `OptionMarginModel`

### 6.1 Lean 的设计

- 每个 security 挂 `IBuyingPowerModel`（别名 MarginModel），订单提交前引擎调用 `HasSufficientBuyingPowerForOrder`，不足则订单被拒；
- `OptionMarginModel` 实现裸卖期权的保证金公式（权利金 + max(a%×标的价值 − OTM 额, b%×行权价值) 的经典券商公式）；期货期权则基于期货保证金加成；
- 组合级还有 `MarginCallModel`：维持保证金不足时生成强平订单——保证金不是一次性的准入检查，而是持续约束；
- 买方与卖方的资金语义分开：买期权全额付权利金（现金约束），卖期权收权利金但占用保证金（买入力约束）。

### 6.2 当前实现的差距

```77:84:quant-server-option-main/OptionBackend/layer5/option_backtest_engine/option_engine/risk/engine.py
        # 现金检查（买方）
        if o.side == OrderSide.BUY.value:
            q = market.options_quotes.get(o.instrument_id)
            if q is None:
                return "no_quote"
            mult = q.multiplier or 1.0
            cost = (q.ask_px or q.mid_px or 0) * mult * o.quantity
            if cost > portfolio.cash:
                return f"no_cash:{cost:.0f}>{portfolio.cash:.0f}"
```

- SELL 订单没有任何资金约束：默认策略恰恰是 `SimpleShortPutConstructor` / 卖 straddle（`StraddleConstructor` 在负信号时双腿 SELL），即当前主力路径的资金占用完全没有被建模——理论上可以无限卖；
- `margin_buffer` 配置项（`self.mb = 1.1`）存在但从未被使用；
- 没有持续保证金监控：开仓后标的大幅波动导致保证金穿仓不会触发任何动作；
- Greeks 限额（delta/vega）存在但正交于资金约束，两者不能互相替代。

**这是期权回测正确性的必需项，缺失程度重于所有性能问题**——卖方策略的历史资金曲线在没有保证金模型时无意义。

### 6.3 移植方案

1. **`BuyingPowerModel` 协议**：`required_margin(order|position, market, greeks) -> float` 与 `has_sufficient_buying_power(portfolio, order, ...) -> (bool, reason)`；`RiskEngine.pre_trade_check` 的现金检查替换为对该协议的调用（买方实现=权利金全额；卖方实现=期货期权保证金公式，参数进 `EngineConfig`）。
2. **组合级维持保证金**：`post_trade_refresh` 增加 `total_margin_used / margin_available` 指标；穿仓先只告警（记入 RiskSnapshot.breaches），MarginCall 强平订单留到 Phase 4（需要订单状态机支撑引擎自主下单）。
3. **口径入 metadata**：保证金公式与参数（a%、b%、buffer）写入 run metadata，不同公式的结果不可直接对比。

## 7. Reality-modeling 分层哲学：Fill / Fee / Slippage / Settlement 接口化

### 7.1 Lean 的模型清单与当前对照

| Lean 模型 | 职责 | 当前 Layer5 对应 | 差距 |
|---|---|---|---|
| `IFillModel` | 订单→成交（价格、数量、部分成交） | `FillModel`（bid/ask/mid 全量即时成交） | 无接口抽象；`order_type/price` 不参与；无部分成交 |
| `IFeeModel` | 费用 | `CostModel` 的 commission 部分 | 可用，需拆出独立接口 |
| `ISlippageModel` | 滑点→**修正成交价** | `CostModel` 的 slippage 只记字段 | **滑点不进 `fill_price`，收益系统性偏乐观** |
| `ISettlementModel` | 现金/实物结算时点 | 无（成交即时全额现金结算，隐式） | 需显式化（期权卖方权利金到账时点等） |
| `IVolatilityModel` | 标的波动率估计（供定价模型用） | 散落在 L4 `FactorEngineMinimal._lp/_lr` | 应随《Nautilus 研究》§10.4 迁入 HistoryProvider |
| `IOptionExerciseModel` | 行权/作废 | `ExpirationHandler`（见 §4） | 见 §4 |
| `IOptionAssignmentModel` | 空头被指派 | 无 | 欧式现金结算下可暂缺，字段先留 |
| `IBuyingPowerModel` | 保证金/买入力 | 无（见 §6） | 必补 |

### 7.2 移植原则

- **每个模型一个 Protocol/ABC，默认实现保持当前行为**（除两处必须改行为的修复：滑点进成交价、call/put 结算方向），使 Phase 0 的 golden regression 能区分"接口化重构（结果不变）"与"行为修复（结果改变且有测试证明改对）"；
- 模型实例由 `EngineConfig` 组装并写入 run metadata，同一策略换 FillModel/SlippageModel 跑敏感性分析成为一等操作；
- 滑点修复的具体语义：`fill_price_effective = fill_price_raw ± slippage_per_unit`（方向对买卖各异），现金流与 PnL 全部基于 effective 价格，raw 价格保留在 Fill 字段用于诊断。

## 8. Lean 与 NautilusTrader 的取舍对比

| 维度 | NautilusTrader | QuantConnect Lean | 本项目采纳 |
|---|---|---|---|
| 事件时序与确定性 | 强（单线程内核、dual-timestamp、settle 闭环） | 一般（时间片轮询，槽内顺序约定较弱） | 采 Nautilus（《Nautilus 研究》§6、§9） |
| 期权领域模型 | 基础（instrument 定义支持期权，但无行权/指派/期权保证金专门模型） | 强（本文 §3–§7 全套） | 采 Lean |
| 数据访问 | ParquetDataCatalog、流式 merge | 按算法订阅推送、宇宙过滤下推 | 混合：目录/流式采 Nautilus，链过滤下推采 Lean |
| 撮合真实度 | 强（工作订单、订单簿、latency） | 中（模型化 fill/slippage，无订单簿） | 分级实现（《Nautilus 研究》§13） |
| 语言/运行时 | Rust 核心 + Python | C# 核心 + Python 包装 | 均不引入运行时依赖，只移植设计 |

一句话分工：**引擎骨架学 Nautilus，期权血肉学 Lean**。

---

# Part II：与现有 Nautilus 方案的整合

## 9. Lean 期权模型嵌入 Phase 0–5 的落点

《Nautilus 研究》§14 定义了 Phase 0–5。本节只列 Lean 研究带来的**增量**，原有内容不重复。

```mermaid
flowchart LR
    subgraph p0 [Phase 0 正确性]
        A1[call/put 结算方向修复]
        A2[到期现金流口径修复]
        A3[滑点进成交价]
        A4[BuyingPowerModel 卖方保证金]
    end
    subgraph p12 [Phase 1-2 数据与缓存]
        B1[链快照二级索引与 ATM bisect]
        B2[ChainFilterSpec 声明式过滤与下推]
        B3[Greeks as_of 可见性与粗筛精算分离]
    end
    subgraph p34 [Phase 3-4 事件与撮合]
        C1[ExerciseOrderEvent 进订单状态机]
        C2[MarginCall 强平订单]
        C3[SettlementType 实物交割]
    end
    p0 --> p12 --> p34
```

- **Phase 0（正确性）新增**：§4.3 的 1/2/3/5 条（exercise 接口化 + 事件入流过渡形态 + call/put 修复 + 到期判定与数据行解耦）、§6.3 第 1 条（卖方保证金准入检查）、§7.2 滑点修复。验收标准同步扩充（见 §11.1）。
- **Phase 1（benchmark 与数据热路径）新增**：§3.3 第 1 条链快照二级索引（与 Portal timestamp 索引化同批实施，因为都动 `market_data.py`）。
- **Phase 2（Cache/History/Warmup）新增**：§3.3 第 2/3 条（ChainFilterSpec、粗筛用 t-1 Greeks 的可见性规则——Greeks 进 Cache 时带 `as_of_ns`，宇宙过滤只允许读 `as_of < 当前 tick` 的值，这正是《Nautilus 研究》§17.4 未来函数控制在期权链上的具体应用）。
- **Phase 3（类型化事件）新增**：`ExerciseEvent/AssignmentEvent/LapseEvent` 加入 EventType 枚举，lifecycle 事件与 Bar/Quote/Fill 同队列排序。
- **Phase 4（SimulatedVenue）新增**：§4.3 第 2 条终态（exercise 作为 venue 订单）、§6.3 第 2 条 MarginCall 强平、§4.3 第 4 条实物交割（期货期权 ITM 转期货持仓）。
- **Phase 5**：无期权特有增量；若 profile 显示批量 Greeks 是热点，候选下沉点已在《Nautilus 研究》§14 Phase 5 列出。

## 10. 三方组件映射表（当前组件 → Lean 概念 → 目标组件）

| 当前组件（文件） | 当前问题 | Lean 对应概念 | 目标组件 | 落点 |
|---|---|---|---|---|
| `OptionChainBuilder`（`data/market_data.py`） | 仅按标的分组，无索引 | `IOptionChainProvider` + `OptionChain` | `ChainProvider`：二级索引 + 按日成员缓存 | Phase 1 |
| `ATMUniverse`/`LiquidityFilter`（`strategy/primitives.py`） | 策略层每 tick 全扫描，条件不可下推 | `OptionFilterUniverse.SetFilter` | `ChainFilterSpec` 声明式过滤，引擎层执行 | Phase 2 |
| `ExpirationHandler`（`backtest/lifecycle.py`） | call/put 方向 bug、旁路直改组合、依赖数据行 | `IOptionExerciseModel` + `OptionExerciseOrder` | `OptionExerciseModel` 产出事件，走统一记账入口 | Phase 0（过渡）/ Phase 4（终态） |
| （缺失） | 无空头指派模拟 | `IOptionAssignmentModel` | 欧式现金结算下暂缺省，接口预留 | Phase 4 |
| `L3Facade` minimal/real（`backtest/engine.py`） | 字符串分支 + monkey patch，口径不一致 | `IOptionPriceModel` / `QLOptionPriceModel` | `PriceModel` 协议 + `is_approximation` 回退开关 | Phase 0（adapter 合并）/ Phase 2（可见性） |
| `RiskEngine._check_order`（`risk/engine.py`） | 只查买方现金，卖方无约束，`margin_buffer` 未用 | `IBuyingPowerModel` / `OptionMarginModel` / `MarginCallModel` | `BuyingPowerModel` 准入 + 组合维持保证金监控 | Phase 0（准入）/ Phase 4（强平） |
| `FillModel`（`execution/fill_model.py`） | 无接口、order_type 不参与、无部分成交 | `IFillModel` | Fill 协议 + SimulatedVenue（《Nautilus 研究》§13 分级） | Phase 3–4 |
| `CostModel`（`execution/cost_model.py`) | 滑点不进成交价 | `IFeeModel` + `ISlippageModel`（分离） | FeeModel / SlippageModel 两个协议，滑点修正 effective 价 | Phase 0 |
| `FactorEngineMinimal._lp/_lr`（`pricing/l4_minimal.py`） | 私有历史状态 | `IVolatilityModel`（标的波动率估计器） | 迁入 HistoryProvider（《Nautilus 研究》§10.4） | Phase 2 |
| （缺失） | 结算类型隐式 | `SettlementType` CASH/PHYSICAL | `EngineConfig.settlement_type` 显式化 | Phase 0（字段）/ Phase 4（实物） |

---

# Part III：最终实施路线（正确性优先）

以下路线以《Nautilus 研究》§14 为基线，合入 Part II 的期权增量后形成最终版本。工作量为单人净开发日粗略区间，仅用于排序。**每阶段的三要素：改动重点 / 验收标准 / 回滚边界。**

## 11. 分阶段路线

### 11.1 Phase 0：正确性与可复现基线（7–10 日，含期权增量）

改动重点（★ 为本文新增，其余见《Nautilus 研究》§14 Phase 0）：

- 合并演进分支的 portfolio 跨 tick、exit/hedge 链路、减仓/反手 PnL 修复；
- ★ `PortfolioBook` 开仓时从 `OptionQuote.option_type` 正确写入 `asset_type`；
- ★ `ExpirationHandler` 重构为 `OptionExerciseModel`：产出 exercise 事件走 `apply_fills` 统一入口，修复 call/put 方向与现金流双计口径，OTM 产生显式 lapse 事件；
- ★ 到期判定改为基于建仓时记录的 `expiration` + CalendarPolicy，不依赖当日数据行；
- ★ 滑点修正 effective 成交价（Fee/Slippage 拆为两个协议）；
- ★ `RiskEngine` 接入 `BuyingPowerModel`：卖出期权按期货期权保证金公式占用买入力，`margin_buffer` 真正生效；
- ★ `EngineConfig` 增加 `settlement_type` 并写入 run metadata；
- 定义 close 信号的下一可成交时间（消除同 bar 前视）；确定性 ID factory。

验收标准（★ 为新增）：

- 《Nautilus 研究》§14 Phase 0 原有验收全部保留；
- ★ call 与 put 持仓各自的 ITM/OTM 到期 golden cases 通过（4 象限：call-ITM/call-OTM/put-ITM/put-OTM × 多头/空头）；
- ★ 到期结算后 `cash + Σ持仓市值` 守恒测试通过（消除双计）；
- ★ 到期日行情缺行时持仓仍正确结算（僵尸仓位回归测试）；
- ★ 卖出裸期权在保证金不足时被拒单，且拒单原因含保证金数字；
- ★ 同一订单在 `slippage_bps=0` 与 `>0` 下 effective 价差恰为配置值；
- ★ exercise 现金流出现在成交/事件日志中（审计连续性）。

回滚边界：每个修复独立提交；行为变化（滑点、结算方向）与纯重构（接口化）分开提交，golden log 分别更新。

### 11.2 Phase 1：Benchmark 与数据热路径（5–10 日）

改动重点：《Nautilus 研究》§14 Phase 1 全部保留（timestamp 索引化、列裁剪、分区读取、增量归档替代 deepcopy、分段计时）；★ 新增链快照二级索引（by_expiry + strike 排序 + ATM bisect），`ATMUniverse`/`L4Facade` 改为消费索引。

验收标准：原有保留；★ ATM/最近到期查询不再出现对全链的线性扫描（以 profile 计数器验证）；★ 索引化前后策略决策流逐 tick 一致。

回滚边界：旧 `OptionChainBuilder` 保留为对照实现一个发布周期。

### 11.3 Phase 2：统一 Cache、History 与 Warmup（7–12 日）

改动重点：《Nautilus 研究》§14 Phase 2 全部保留；★ 新增 `ChainFilterSpec` 声明式过滤（引擎层执行 + 数据层下推）；★ Greeks/IV 进 Cache 带 `as_of_ns`，宇宙过滤只允许消费 `as_of < 当前 tick` 的预计算值（粗筛/精算分离）；★ `FactorEngineMinimal` 私有历史迁入 HistoryProvider（兼作 VolatilityModel 输入）。

验收标准：原有保留；★ 宇宙过滤读取当前 tick Greeks 的尝试被拒绝（未来函数测试）；★ 精确定价的合约集 = 持仓 ∪ 过滤候选（以计数验证计算量裁剪生效）。

回滚边界：ChainFilterSpec 先与旧策略原语并行（原语内部转发到 spec），一个发布周期后删除旧路径。

### 11.4 Phase 3：类型化事件与策略兼容层（10–15 日）

改动重点：《Nautilus 研究》§14 Phase 3 全部保留；★ EventType 增加 `EXERCISE/ASSIGNMENT/LAPSE/MARGIN_CALL`，lifecycle 事件进入统一事件队列按稳定键排序。

验收标准：原有保留；★ 到期日的事件顺序可解释且确定（市场事件 → 到期 exercise → 策略观察 → 新命令结算）。

回滚边界：同《Nautilus 研究》（新旧 loop 配置 A/B）。

### 11.5 Phase 4：SimulatedVenue 与订单状态机（15–25 日）

改动重点：《Nautilus 研究》§14 Phase 4 全部保留；★ exercise/assignment 作为 venue 订单进入状态机（终态形态，替代 Phase 0 过渡的 apply_fills 直通）；★ MarginCall 模型：维持保证金穿仓 → 引擎生成强平订单进入正常订单流；★ `settlement_type=PHYSICAL`：期货期权 ITM 到期转期货持仓。

验收标准：原有保留；★ exercise 订单经历完整状态转换并出现在订单事件日志；★ 保证金穿仓场景触发强平且组合恢复到限额内；★ 实物交割后期货持仓、现金、保证金三者守恒。

回滚边界：CASH 结算保持默认，PHYSICAL 为显式 opt-in；MarginCall 可配置为 alert-only 模式。

### 11.6 Phase 5：可选原生热点下沉

同《Nautilus 研究》§14 Phase 5，无期权特有增量。进入条件不变：profile 证明 + Python 批量化仍不达标。

## 12. 风险与控制（期权增量）

《Nautilus 研究》§17 的六项风险控制全部适用，此处仅列本文新增的三项：

1. **保证金公式口径风险**：期货期权保证金没有唯一"正确"公式（交易所 SPAN vs 券商简化公式差异大）。控制：公式与参数进 run metadata；提供至少一个保守公式与一个宽松公式做敏感性对比；不声称复刻交易所 SPAN。
2. **粗筛 Greeks 陈旧性风险**：t-1 预计算 Greeks 在跳空日会显著失真，导致宇宙过滤选错合约。控制：过滤结果记录所用 Greeks 的 `as_of`；提供"标的隔夜变动超阈值时回退到无 Greeks 过滤"的降级开关。
3. **行为修复与重构混淆风险**：Phase 0 同时含改结果的修复（滑点、结算方向）与不改结果的接口化。控制：两类提交严格分离，golden log 版本化，每次行为变化附带前后差异的量化说明。

## 13. 参考资料

### QuantConnect Lean 官方资料

- Reality Modeling Key Concepts: <https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/key-concepts>
- Options Exercise Model: <https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/options-models/exercise>
- Options Pricing Model: <https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/options-models/pricing>
- Equity Options Universe / SetFilter: <https://www.quantconnect.com/docs/v2/writing-algorithms/universes/equity-options>
- `IOptionChainProvider` / `BacktestingOptionChainProvider`: <https://www.lean.io/docs/v2/lean-engine/class-reference/interfaceQuantConnect_1_1Interfaces_1_1IOptionChainProvider.html>
- `Option` security 与全套模型 setter: <https://www.lean.io/docs/v2/lean-engine/class-reference/cs/classQuantConnect_1_1Securities_1_1Option_1_1Option.html>
- `QLOptionPriceModel`: <https://www.lean.io/docs/v2/lean-engine/class-reference/cs/classQuantConnect_1_1Securities_1_1Option_1_1QLOptionPriceModel.html>
- GitHub: <https://github.com/QuantConnect/Lean>

### NautilusTrader 资料

见《Nautilus 研究》§20，本文不重复。

### 本仓库依据

- `OptionBackend/layer5/option_backtest_engine/option_engine/backtest/lifecycle.py`（到期结算现状）
- `OptionBackend/layer5/option_backtest_engine/option_engine/risk/engine.py`（风控现状）
- `OptionBackend/layer5/option_backtest_engine/option_engine/execution/fill_model.py`、`cost_model.py`（撮合与成本现状）
- `OptionBackend/layer5/option_backtest_engine/option_engine/data/market_data.py`（期权链构建现状）
- `OptionBackend/layer5/option_backtest_engine/option_engine/strategy/primitives.py`（宇宙/过滤原语现状）
- `OptionBackend/layer5/NAUTILUS_EVENT_DRIVEN_OPTIMIZATION.md`（事件驱动骨架方案）
