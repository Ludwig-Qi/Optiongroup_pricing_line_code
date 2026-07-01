# L3 Pricing Test Framework

## 1. 文档目标

这个文档定义 `pricing-engine-l3-1.1` 的系统化测试框架，用来替代“按感觉补几个测试”的做法。

这个框架主要服务三个对象：

- 定价结果 `price`
- 希腊字母 `delta/gamma/theta/vega/rho` 以及后续高阶 Greeks
- 隐含波动率及其派生监控数据 `iv / skew / term structure / surface health`

目标不是只保证“代码能跑”，而是建立一套可持续的质量监控体系，覆盖：

- 算术准确性
- 金融经济约束
- 无套利约束
- 数值稳定性
- 数据质量与监控告警
- 回归稳定性

## 2. 总体原则

测试框架建议遵循五个原则。

### 2.1 分层测试，不混层

不同层的问题要用不同层的测试抓。

- 单元测试：验证公式、函数、对象转换
- 组件测试：验证 engine 和 bridge 的组合行为
- 集成测试：验证 router、模型选择、输入输出协议
- 监控测试：验证生产或准生产数据上的质量指标

### 2.2 先验约束优先于经验感觉

对定价系统来说，最有价值的测试通常不是“结果看起来差不多”，而是：

- 是否满足数学恒等式
- 是否满足单调性
- 是否满足无套利边界
- 是否满足 Greeks 的基本形状约束

因为这些约束跨市场、跨样本都成立，稳定性比经验值更高。

### 2.3 解析验证和数值验证必须双轨

如果一个 engine 给出解析 Greeks，测试不能只验证解析结果本身，还应该引入独立路径做交叉验证。

例如：

- 解析价格 vs 参考库价格
- 解析 Delta vs bump-and-reprice Delta
- 解析 Vega vs 波动率差分 Vega
- IV 反解结果 vs 正向回代价格

### 2.4 测试不仅用于开发，也用于数据监测

这个项目的测试不应只用于 `pytest`，还应该能迁移成日常监控指标。

也就是说，同一个测试框架应同时支持：

- 研发阶段的正确性验证
- 回测/研究阶段的数据抽查
- 生产前后价格、Greeks、IV 的健康监控

### 2.5 失败必须可解释

好的测试框架不只是报 `assert failed`，而是要指出失败属于哪一类：

- 算法错了
- 输入协议错了
- 市场数据异常
- 数值不稳定
- 无套利约束被破坏

## 3. 测试分类总览

建议把测试体系拆成七大类。

### A. 算术准确性测试

回答的问题：

“这个 price / greek / iv 算得准不准？”

### B. 经济约束测试

回答的问题：

“结果是否符合金融直觉和基本经济规律？”

### C. 无套利约束测试

回答的问题：

“结果是否违反静态套利或基本边界条件？”

### D. 数值稳定性测试

回答的问题：

“输入微小扰动时，输出是否稳定？极端条件下是否崩掉？”

### E. 协议与路由测试

回答的问题：

“输入对象、模型选择、bridge 转换是否按预期工作？”

### F. 回归测试

回答的问题：

“本次改动是否破坏了历史正确行为？”

### G. 生产监控测试

回答的问题：

“今天跑出来的数据是否健康，是否该报警？”

## 4. 各类测试的详细框架

## 4.1 算术准确性测试

这一层测试的是“数值结果本身”。

### 4.1.1 定价准确性

建议覆盖以下几种校验路径：

1. 解析解 vs 参考实现
2. QuantLib vs 自研公式
3. 已知 textbook case vs 引擎输出
4. frozen benchmark case vs 当前版本输出

建议指标：

- 绝对误差 `abs(model - reference)`
- 相对误差 `abs(model - reference) / max(abs(reference), eps)`

建议场景矩阵：

- ATM / ITM / OTM
- 短期限 / 中期限 / 长期限
- 低波动率 / 中波动率 / 高波动率
- Call / Put
- 正利率 / 零利率 / 近零利率

### 4.1.2 Greeks 准确性

这是定价系统测试的重点之一。

每个 Greek 都应至少有两条验证路径：

- 解析 Greek
- 数值差分 Greek

推荐对应关系：

- Delta: 对 forward 做中心差分
- Gamma: 对 forward 做二阶中心差分
- Vega: 对 volatility 做中心差分
- Theta: 对时间做单边差分
- Rho: 对利率做中心差分

重点不是只看“差得小”，还要看误差是否在不同区域可控：

- 平值附近误差是否稳定
- 深度虚值处是否出现跳变
- 临近到期时 Gamma/Theta 是否炸裂

### 4.1.3 IV 反解准确性

IV 监测必须单独成类，不应混在价格测试里。

推荐测试逻辑：

1. 设定真实波动率 `sigma_true`
2. 用正向模型生成价格 `price_model`
3. 再用 IV solver 从 `price_model` 反解 `sigma_impl`
4. 检查 `sigma_impl` 是否接近 `sigma_true`

核心指标：

- `abs(sigma_impl - sigma_true)`
- 回代误差：用 `sigma_impl` 再定价后与原价格的差异

## 4.2 经济约束测试

这一类测试不要求精确等式，但要求符合金融逻辑。

### 4.2.1 价格单调性

建议至少覆盖：

- 看涨期权价格随 forward 上升而上升
- 看跌期权价格随 forward 上升而下降
- 看涨期权价格随波动率上升而上升
- 看跌期权价格随波动率上升而上升
- 价内期权通常比同期限同波动率的价外期权更贵

### 4.2.2 Greeks 方向性

建议至少覆盖：

- Call Delta 在 `(0, 1)`
- Put Delta 在 `(-1, 0)`
- Gamma 非负
- Vega 非负
- 多头普通期权 Theta 通常非正

### 4.2.3 时间效应

建议覆盖：

- 临近到期时 Theta 绝对值增大
- 临近到期且平值附近 Gamma 抬升
- 深度价内/价外合约的时间价值衰减路径合理

## 4.3 无套利约束测试

这一类是整个框架里最重要的一层之一。

### 4.3.1 基本价格边界

建议测试：

- 期权价格非负
- Call 价格不超过合理上界
- Put 价格不超过合理上界
- 到期时价格退化为内在价值

### 4.3.2 Put-Call Parity

对于欧式期权，这是核心刚性测试。

$$
C - P = e^{-rT}(F - K)
$$

这类测试应放在核心回归集中，优先级很高。

### 4.3.3 Strike 方向的静态套利

如果后续监控整条 IV 或价格曲线，应该加入：

- Call 价格对 strike 单调不增
- Put 价格对 strike 单调不减
- Call 价格关于 strike 的凸性

这部分对“监控报价面是否健康”非常重要。

### 4.3.4 期限方向的静态套利

如果后续监控 term structure，应该加入：

- 总方差随到期不下降
- 同类合约随期限变化不出现明显违背时间价值的异常

### 4.3.5 IV Surface 无套利

如果项目未来扩展到 IV surface，建议把下面几类检查独立出来：

- butterfly arbitrage
- calendar arbitrage
- total variance monotonicity
- surface smoothness breakpoints

## 4.4 数值稳定性测试

这类测试专门抓“公式没错但工程不稳”的问题。

### 4.4.1 微扰稳定性

对输入做很小扰动，检查输出不要异常跳变。

例如：

- forward 从 `100.0000` 到 `100.0001`
- sigma 从 `0.2000` 到 `0.2001`
- expiry 微调 1 天

观察：

- 价格变化是否连续
- Greeks 是否出现爆炸式跳变
- IV solver 是否突然不收敛

### 4.4.2 极端边界测试

建议覆盖：

- 零波动率
- 极低波动率
- 极高波动率
- 零到期时间
- 极短到期时间
- 深度价内
- 深度价外
- 极端利率

### 4.4.3 求解器鲁棒性

如果后续有 IV 求解器，应测试：

- 初值改变时是否仍收敛
- 收敛速度是否可控
- 不可解价格是否能返回明确错误而不是脏值

## 4.5 协议与路由测试

这层测试和数学本身关系较弱，但对工程落地非常重要。

### 4.5.1 Instrument 协议测试

建议验证：

- `VanillaOption` 的字段完整性
- `OptionType.CALL/PUT` 转换是否正确
- 非法输入是否被拒绝

### 4.5.2 Bridge 层测试

建议验证：

- Python `datetime` 到 QuantLib `Date` 的转换
- `OptionType` 到 QuantLib Call/Put 的映射
- engine 输入能否稳定传入底层库

### 4.5.3 Router 测试

未来如果有多个 engine，建议至少覆盖：

- Vanilla 欧式期权是否走 `Black76AnalyticEngine`
- 找不到匹配规则时是否明确报错
- fallback engine 是否按预期生效

## 4.6 回归测试

回归测试的核心目标是“以后改代码时，不破坏今天已经验证过的性质”。

建议维护三类基准集。

### 4.6.1 Frozen Pricing Cases

固定一批代表性输入，保存其预期输出：

- ATM
- 轻度 ITM/OTM
- 深度 ITM/OTM
- 短期限
- 长期限

每次改引擎后跑一遍，确认偏差不超阈值。

### 4.6.2 Frozen Greeks Cases

保存一批 Greeks 基准值，用于快速检查：

- Delta/Gamma/Vega/Theta/Rho 是否偏移
- 某些边界区域是否出现突然变化

### 4.6.3 Frozen IV Cases

保存一批价格和对应 IV，检查：

- IV solver 是否仍可收敛
- 输出是否发生不可解释漂移

## 4.7 生产监控测试

这是你提到的“数据监测”最需要的一层。

这类测试不一定放在 `pytest` 里，也可以做成批处理监控任务。

建议分成四类监控指标。

### 4.7.1 覆盖率监控

检查每天产出的有效数据比例：

- 成功定价比例
- 成功计算 Greeks 比例
- 成功反解 IV 比例
- 各期限/各 moneyness 分桶覆盖率

### 4.7.2 异常值监控

检查是否出现明显脏值：

- 负价格
- `nan` / `inf`
- Delta 超界
- Gamma 异常大
- Vega 为负
- IV 小于 0 或大于合理上限

### 4.7.3 形状监控

对截面和曲面做健康检查：

- 同 expiry 下价格曲线是否单调
- 同 expiry 下 IV smile 是否存在异常断点
- 相邻 strike Greeks 是否平滑
- term structure 是否出现跳断

### 4.7.4 漂移监控

监控今天和昨天、或当前版本和上一版本的差异：

- price 变化分布
- Greeks 变化分布
- IV 变化分布
- 各桶位的均值、分位数、尾部风险

## 5. 测试优先级

如果资源有限，建议优先实现下面四层。

### P0: 必须先做

- 价格非负
- Put-Call Parity
- Call/Put Delta 范围
- Vega 非负
- 解析 Greeks vs 数值 Greeks
- IV 正向生成再反解一致性

### P1: 强烈建议

- 零波动率 / 零到期边界
- forward / sigma 单调性
- 深度价内价外稳定性
- Frozen benchmark 回归集

### P2: 监控增强

- strike 凸性
- term structure 单调性
- surface 无套利
- 漂移告警

### P3: 扩展项

- 高阶 Greeks
- 多模型一致性比较
- 更复杂产品的专项约束

## 6. 建议的目录框架

建议后续把测试文件按“测试目标”重组，而不是按想到什么写什么。

```text
tests/
├── unit/
│   ├── test_pricing_accuracy.py
│   ├── test_greeks_accuracy.py
│   ├── test_iv_solver.py
│   ├── test_economic_constraints.py
│   ├── test_no_arbitrage.py
│   ├── test_numerical_stability.py
│   └── test_bridge_protocol.py
├── integration/
│   ├── test_model_router.py
│   ├── test_engine_pipeline.py
│   └── test_market_data_contract.py
└── regression/
    ├── test_frozen_prices.py
    ├── test_frozen_greeks.py
    └── test_frozen_iv.py
```

如果后面要做数据监控，建议再拆一层独立目录：

```text
monitoring/
├── check_price_health.py
├── check_greeks_health.py
├── check_iv_health.py
└── check_surface_arbitrage.py
```

## 7. 统一测试数据设计

建议不要只保留一个 `basic_call` 和一个 `basic_market`，而是维护标准测试样本池。

### 7.1 合约维度

- Call / Put
- ATM / ITM / OTM
- Short dated / medium dated / long dated

### 7.2 市场维度

- Low vol / base vol / high vol
- Low rate / zero rate / normal rate
- Stable market / stressed market

### 7.3 特殊样本

- Zero vol
- Near expiry
- Deep OTM
- Deep ITM
- Edge cases for IV solver

这样可以让每类测试共享同一套基础场景，避免 case 漫无组织地复制。

## 8. 阈值设计原则

这个框架里，很多测试不是简单的真假，而是“是否超过阈值”。

阈值建议按类别设计。

### 8.1 硬约束阈值

适用于：

- 非负性
- Put-Call Parity
- Delta 边界
- 无套利边界

特点：

- 阈值应非常严格
- 一旦失败，默认视为严重问题

### 8.2 数值误差阈值

适用于：

- 解析 vs 数值 Greeks
- 参考值 vs 当前值
- IV 反解误差

特点：

- 应按量纲区分绝对误差和相对误差
- 不同 Greek 可设不同阈值

### 8.3 监控告警阈值

适用于：

- 当日异常比例
- 漂移分位数
- 曲面不平滑比例

特点：

- 不一定立刻 fail pipeline
- 可以分成 warning / critical 两级

## 9. 建议的落地顺序

为了避免一下子铺太大，建议按下面顺序推进。

### 第一阶段：建立核心正确性防线

- 定价正值测试
- Put-Call Parity
- Greeks 数值一致性
- 零波动率和零到期边界

### 第二阶段：建立系统化分类

- 新建 `test_economic_constraints.py`
- 新建 `test_no_arbitrage.py`
- 新建 `test_numerical_stability.py`
- 新建 `test_iv_solver.py`

### 第三阶段：建立回归样本池

- 冻结一组价格 benchmark
- 冻结一组 Greeks benchmark
- 冻结一组 IV benchmark

### 第四阶段：建立数据监测作业

- 每日价格健康检查
- 每日 Greeks 健康检查
- 每日 IV 质量检查
- Smile / term structure / surface 无套利检查

## 10. 对当前项目的直接建议

结合 `pricing-engine-l3-1.1` 当前状态，最应该先补的不是更多零散 case，而是下面四个文件：

1. `tests/unit/test_no_arbitrage.py`
2. `tests/unit/test_economic_constraints.py`
3. `tests/unit/test_numerical_stability.py`
4. `tests/unit/test_iv_solver.py`

原因很简单：

- 现在已有测试已经覆盖了一部分价格和 Greeks
- 但分类还不系统
- IV 相关测试几乎还是空白
- 无套利和稳定性还没有被明确抽成一级主题

## 11. 一句话总结

这套测试框架的核心思想是：

不要把定价系统测试理解成“跑几个单元测试”，而要把它理解成“围绕价格、Greeks、IV 建立一套从数学正确性到生产监控的分层质量系统”。

如果后续按这个框架落地，测试会自然分成三条主线：

- correctness：算得对不对
- consistency：逻辑和约束是否自洽
- monitoring：每天产出的数据是否健康