# Layer5 回测系统待修改清单

这份清单根据本次对 `layer5/option_backtest_engine`、`layer3_adapter.py`、以及 `pricing-engine-l3-1.2` 的联合阅读整理，目标不是泛泛而谈，而是把已经明确暴露出的结构性问题、接口 gap 和容易误解的实现点收敛成一份可执行的修改列表。

---

## 1. 最高优先级：L3 与 L5 实际市场数据接口的 gap

### 1.1 明确并固化 L5 -> L3 的输入合同

**现状**

- L5 主循环内部统一使用的是 `MarketSnapshot`。
- L3 并不直接接受 `MarketSnapshot`。
- 当前是 `layer3_adapter.py` 在做结构翻译：
  - 曲面拟合时，转成 `option_quotes: List[Dict] + forwards: Dict[datetime, float] + as_of`
  - 定价 / Greeks 时，转成 `VanillaOption + market_data`

**问题**

- 这个接口合同目前只存在于 adapter 实现里，没有被显式沉淀成独立接口文档或 schema。
- 上层如果不了解 adapter 内部细节，会误以为 Layer3 直接吃 `MarketSnapshot`。
- 一旦 L3 版本升级，adapter 很容易静默失配。

**建议修改**

- 单独整理一份 `L5_to_L3_interface_contract.md`。
- 明确写出两类输入合同：
  - `fit_surface()` 输入合同
  - `calculate()` / `portfolio_greeks()` 输入合同
- 把字段分成：必填、可选、类型、单位、时间语义、失败条件。
- 最好补一个结构校验层，而不是只靠运行时报错。

**建议优先级**

- P0

### 1.2 明确 `MarketSnapshot` 和 Layer3 输入对象的映射关系

**现状**

- L5 里市场数据是：
  - `futures_bars`
  - `options_quotes`
- Layer3 拟合需要的是：
  - `strike`
  - `price`
  - `expiry`
  - `is_call`
  - `forward`
  - `as_of`
- Layer3 Greeks 需要的是：
  - `VanillaOption(strike, expiry, option_type, underlying)`
  - `market_data = {forward, rate, volatility|vol_surface}`

**问题**

- 当前映射逻辑分散在 `layer3_adapter.py` 的 `_calibration_inputs()`、`_valid_price()`、`_forward()`、`instrument_greeks()` 中。
- 结构翻译虽能跑通，但“市场快照字段 -> Layer3 字段”的一一对应关系没有集中定义。

**建议修改**

- 把字段映射整理成表格，固化到文档里。
- 如果后续还会接更多模型层，建议把“行情翻译层”从 adapter 中继续拆开。
- 最好让 adapter 只做 orchestration，不再承担过多的数据清洗责任。

**建议优先级**

- P0

### 1.3 明确 price 选取规则，避免 L3 输入价格口径漂移

**现状**

- 当前 `_valid_price()` 的顺序是：
  - 先 `mid_px`
  - 再 `last_trade_price`
  - 再 `(bid + ask) / 2`

**问题**

- 这相当于把“曲面校准输入价格口径”写死在 adapter 里。
- 如果上游数据质量变化，或者不同市场更适合优先用 last 而不是 mid，这里会直接影响 IV 与曲面。
- 该口径目前没有在文档里声明。

**建议修改**

- 把价格选择逻辑显式配置化。
- 至少支持：
  - `mid_first`
  - `last_first`
  - `bid_ask_mid_only`
- 在文档中声明当前默认口径。

**建议优先级**

- P1

### 1.4 明确 forward 提取逻辑和异常兜底规则

**现状**

- 当前 `_forward()` 的顺序是：
  - `mid_px`
  - `close`
  - `last_trade_price`
  - `(bid + ask)/2`

**问题**

- 这个规则本质上定义了 Layer3 拟合和 Greeks 的远期价格输入。
- 目前 forward 的来源、优先级、以及在 futures 不完整时的退化行为没有单独说明。

**建议修改**

- 文档化 forward 选择口径。
- 增加 debug 输出或统计，让每种来源命中的比例可观测。
- 如果可能，区分“理论远期”和“交易价格代理远期”。

**建议优先级**

- P1

### 1.5 梳理 `spot` 参数在 Layer3 曲面拟合中的真实作用

**现状**

- `CalibrationPipeline.calibrate_surface(...)` 函数签名里有 `spot`。
- 但目前主拟合流程几乎没有真正用到这个参数。

**问题**

- 这会让上层误以为 spot 是校准必需项。
- 实际上当前实现更依赖的是 `option_quotes + forwards + as_of`。

**建议修改**

- 如果 spot 不需要，就在 Layer3 里删除或弃用这个参数。
- 如果只是未来预留，就在文档中明确“当前版本未参与主要拟合流程”。

**建议优先级**

- P2

---

**现状**

- 每个 bar 里拿到的 `MarketSnapshot` 只有当前时点的数据。
- 它不包含多根历史 bar，也不是 rolling window 对象。

**问题**

- 文档和阅读体验上非常容易让人误会成“因子层从 snapshot 直接拿历史”。
- 这也是本次讨论里最大的认知歧义之一。

**建议修改**

- 在技术文档中显式声明：
  - `MarketSnapshot` 是单时点切片
  - 历史窗口不来自 `MarketSnapshot`
- 在因子引擎章节单独标记这件事，避免以后再次误读。

**建议优先级**

- P0

## 2. 第四优先级：目前已经暴露出的其他实现问题

### 2.1 `VegaSizer` 的 sizing 语义需要重新核对

**现状**

- `VegaSizer` 用 `ctx.greeks_snapshot.by_instrument` 读取 vega。
- 但这个 `greeks_snapshot` 更偏向“当前组合已有持仓的 Greeks”。
- 新订单自己的 Greeks 是后面 `attach_order_greeks()` 才补上的。

**问题**

- 这会导致下单 sizing 阶段可能没有拿到真正想要的“目标合约独立 vega”。
- 语义上存在错位风险。

**建议修改**

- 明确 `VegaSizer` 是基于“目标合约 vega”还是“已有组合 vega”做 sizing。
- 如果是前者，应该在 sizing 前就给候选订单补 Greeks，或直接按候选合约重算。

**建议优先级**

- P0

### 2.2 Layer3 单到期曲面和多到期曲面的能力边界要写清楚

**现状**

- 当前 adapter 支持：
  - 多到期 `SVIVolSurface`
  - 单到期 `SingleExpirySVISurface`

**问题**

- 单到期 surface 只能响应同一个 expiry 的查询。
- 如果上层误把它当完整曲面使用，会有错误预期。

**建议修改**

- 在接口文档中明确单到期对象只是临时降级结构。
- 检查上层所有调用点是否都理解这一点。

**建议优先级**

- P1

### 2.3 Layer3 stale surface 复用机制需要监控化

**现状**

- 当前如果新曲面拟合失败，但历史上有可用曲面，系统会复用旧曲面。

**问题**

- 这是合理容错，但如果连续多 bar 都在复用 stale surface，可能已经偏离真实市场状态。
- 现在只有 `health_flag`，没有更强的监控或统计。

**建议修改**

- 增加 stale surface 命中次数统计。
- 记录连续 stale 的 bar 数。
- 视需要增加告警阈值。

**建议优先级**

- P1

### 2.4 曲面、Greeks、因子层的时间语义需要统一写清楚

**现状**

- Layer3 中 `expiry`、`as_of`、`market_timezone` 都参与时间处理。
- Layer5 中 `timestamp` 是字符串，多个模块分别做时区转换。

**问题**

- 时间和时区处理分散，容易在后续扩展中出错。

**建议修改**

- 写一份统一时间语义说明：
  - `timestamp` 来源
  - `as_of` 如何构造
  - `expiry` 用什么时区解释
  - `tau` 如何计算

**建议优先级**

- P1

### 2.5 Trading calendar 的获取方式需要显式重构或文档化

**现状**

- 当前回测的 `trading_calendar()` 不是来自交易所官方日历，也不是预定义的 bar 模板。
- 它是直接从输入数据的 `datetime` 字段反推出来的：
  - futures dataframe 的所有 `datetime`
  - options dataframe 的所有 `datetime`
  - 两者做并集后排序

**问题**

- 这意味着当前系统的 calendar 是一个 **data-driven calendar**，不是 **exchange-driven calendar**。
- 只要 futures 或 options 任意一边出现某个 timestamp，这个 bar 就会被纳入回测。
- 如果其中一边缺数据，当前 bar 仍会进入主循环，只是 `market snapshot` 的某一侧可能为空。
- 它不会主动校验节假日、交易时段、午休、早收盘等市场规则。
- 如果输入数据本身有缺口、脏时间戳或非预期粒度，回测时间轴会被直接污染。

**建议修改**

- 至少在文档中明确：当前 trading calendar 取自输入数据时间戳并集。
- 更稳妥的方案是把 calendar 抽象成独立层，支持两种模式：
  - `data_driven_calendar`
  - `exchange_calendar`
- 如果继续使用数据驱动日历，建议增加校验：
  - bar 粒度一致性检查
  - 时区一致性检查
  - 缺失率统计
  - futures/options 单边缺口统计
- 如果后续做更严格的回测，应考虑“官方交易日历 + 数据对齐”的生成方式。

**建议优先级**

- P1

### 2.6 文档与代码之间要建立“真实实现优先”的校验机制

**现状**

- 本次讨论里已经出现了一个典型例子：
  - 文档写“用滚动收益算 RV”没错，
  - 但如果不补“历史来自因子引擎内部状态”，就会造成理解偏差。

**问题**

- 说明当前文档仍然存在“结论对，但实现细节不够精确”的风险。

**建议修改**

- 以后涉及接口、状态、时间窗口的说明，必须带上代码对应点。
- 重要技术文档要按“代码事实 -> 文档结论”的方式维护。

**建议优先级**

- P1

## 3. 区分绩效评估与仓位生成，事件驱动框架先只保留 `day_log`

**现状**

- 当前框架一边在主循环里做 `attribution.record()`，一边在 `reports` 层输出 summary、metrics、trades、portfolio 等报表。
- 但这套“归因 + 报表”口径还没有稳定下来，尤其归因本身已经确认不可靠。
- 在事件驱动框架阶段，输出面过宽，容易让后续使用者误以为这些报表已经可以直接用于分析或验收。

**问题**

- 现在的输出同时混合了：
  - 运行过程日志
  - 组合状态快照
  - 绩效报表
  - 错误的 Greeks attribution
- 这会把“主循环先跑通”和“评估层口径已经定稿”混在一起。
- 在框架尚未稳定前，报表越多，错误结果越容易被下游拿去继续使用。

**建议修改**

- 现阶段先把归因和报表输出从主流程中移除。
- 事件驱动框架先只输出 `day_log`。
- `day_log` 的目录结构建议为：
  - `day_log/YYYY-MM-DD.parquet` 或 `day_log/YYYY-MM-DD.csv`
- 每个日期文件内部保存“当日所有 bar、所有合约”的长表，底表以输入行情 dataframe 为主，再补组合态字段。
- 最低建议字段：
  - `datetime`
  - `instrument_id`
  - `symbol`
  - 价格字段（沿用输入 df 口径）
  - `pos`
  - `cash`
  - `total_equity`
- 建议再补几列，避免后面重做日志口径：
  - `asset_type`
  - `underlying_id`
  - `multiplier`
  - `position_qty`
  - `position_avg_price`
  - `market_value`
  - `realized_pnl`
  - `unrealized_pnl`
  - `event_type` 或 `lifecycle_flag`
- 输出目标先定义成“可完整回放当天发生了什么”，而不是“直接产出最终绩效报表”。

**建议优先级**

- P0

## 4. 单独建立评估层，分开做绩效评估与 Greeks Attribution

**现状**

- 当前评估逻辑和事件驱动主循环耦合较紧。
- 绩效指标（如 pnl、收益率、sharpe）与归因逻辑混在同一条输出链路里。
- 其中 Greeks attribution 已经确认口径不对，不能直接作为正式分析结果。

**问题**

- 如果不把“回放引擎”和“评估引擎”拆开，后面很难稳定定义每个结果到底是在描述：
  - 交易执行过程
  - 绩效结果
  - 风险暴露变化
  - 归因解释
- 错误的 attribution 会污染对策略收益来源的理解。

**建议修改**

- 把评估单独列成一项工作，明确分成两块：
  - 绩效评估
  - Greeks attribution
- 绩效评估部分先基于可靠的 `day_log` / 组合时间序列重建，指标至少包括：
  - pnl
  - total return
  - sharpe
  - max drawdown
  - turnover / cost
- Greeks attribution 部分单独重做，不要沿用当前实现。
- 重做时要先明确：
  - attribution 的时间粒度
  - 使用开盘/收盘/bar 内哪个估值点
  - Delta / Vega / Theta / Gamma / residual 的定义口径
  - 组合持仓变化和生命周期事件如何进入 attribution
- 在 Greeks attribution 重新定义完成前，主流程不要再默认输出“看起来像正式归因结果”的报表。

**建议优先级**

- P0

---

## 5. 推荐执行顺序

如果按先后顺序收敛，建议这样做：

1. 先补 `L5 -> L3` 接口合同文档，消除输入输出对象认知混乱。
2. 再补 L4 历史窗口来源和跨 bar 状态说明，消除“snapshot 自带历史”的误解。
3. 然后先收缩输出面，移除当前归因和报表，只保留按日落盘的 `day_log` 长表。
4. 在 `day_log` 稳定后，再修 `VegaSizer` 的 sizing 语义，确认它使用的是正确的 Greeks。
5. 再把 trading calendar 的生成方式、时间语义、price/forward 口径补成独立说明和校验。
6. 再给 stale surface、forward 口径、price 口径补监控和文档。
7. 最后单独重做评估层，拆成绩效指标和 Greeks attribution 两部分。

---

## 6. 一句话总结

当前最需要改的不是表面代码风格，而是两类“认知层面会反复出错”的地方：

- **L3 和 L5 之间真实的市场数据接口到底长什么样。**
- **L5 的历史窗口不是从 snapshot 里拿，而是靠引擎对象跨 bar 累积出来。**

这两件事如果不先讲清楚，后续无论扩展策略、升级 L3、还是接更多因子，都会继续反复踩坑。
