# pricing-engine-l3-1.1

`pricing-engine-l3-1.1` 是 `OptionBackend` Layer 3 下面一个面向欧式期权的定价引擎原型。当前版本已经具备最小可运行的定价能力、统一 Greeks 输出结构，以及一套围绕 Black-76 的单元测试。

这个版本的定位不是“完整生产引擎”，而是“一个已经从骨架走到可调用、可验证的最小实现”。

## 当前目录结构

```text
pricing-engine-l3-1.1/
├── conftest.py
├── pyproject.toml
├── src/
│   ├── core/
│   │   ├── greeks_snapshot.py
│   │   ├── instrument.py
│   │   ├── pricing_engine.py
│   │   └── process.py
│   ├── greeks/
│   │   └── numerical.py
│   └── models/
│       ├── black76.py
│       └── bridges.py
└── tests/
    ├── conftest.py
    ├── integration/
    │   └── test_model_router.py
    └── unit/
        ├── test_black76.py
        └── test_greeks_snapshot.py
```

## 有哪些 Engine

严格来说，当前项目里有“1 个可用引擎 + 1 个抽象基类 + 1 个简单路由器”。

### 1. `PricingEngine`：引擎抽象基类

位置：`src/core/pricing_engine.py`

这是所有定价引擎的统一接口。当前只定义了一个核心方法：

```python
def calculate(self, instrument: Instrument, market_data: dict) -> GreeksSnapshot:
    ...
```

它的意义是：无论底层是 Black-76、Binomial Tree，还是未来接入 QuantLib 的其他模型，对外都应该返回统一的 `GreeksSnapshot`。

### 2. `Black76AnalyticEngine`：当前唯一真正可调用的引擎

位置：`src/models/black76.py`

这是当前项目里唯一已经实现的具体 engine。它继承 `PricingEngine`，负责：

- 接收 `VanillaOption`
- 从 `market_data` 中读取波动率
- 调用桥接层里的 `black76_analytic_price`
- 把结果封装成统一的 `GreeksSnapshot`

当前返回的 Greeks 字段包括：

- `price`
- `delta`
- `gamma`
- `theta`
- `vega`
- `rho`

`vanna`、`volga`、`charm` 在统一结构里预留了位置，但当前 Black-76 引擎还没有填充。

### 3. `ModelRouter`：当前只是默认路由器

位置：`src/core/pricing_engine.py`

项目里还定义了一个 `ModelRouter`，但它目前只是最简版本：

- 可以注册 engine
- `route()` 目前直接返回第一个已注册 engine
- 还没有真正基于资产类型、行权方式、市场状态做条件路由

所以当前它更像一个“多模型扩展预留位”，不是完整的模型选择系统。

### 4. `bridges.py`：QuantLib 桥接层

位置：`src/models/bridges.py`

这不是一个 engine 类，但它是 Black-76 engine 真正调用的计算底座。当前主要提供：

- 日期转换 `_to_ql_date`
- QuantLib 版 `black76_analytic_price`

也就是说：

```text
VanillaOption + market_data
    -> Black76AnalyticEngine.calculate()
    -> bridges.black76_analytic_price()
    -> QuantLib
    -> GreeksSnapshot
```

## 输入对象和输出对象

### `VanillaOption`

位置：`src/core/instrument.py`

当前已实现的合约对象是 `VanillaOption`，核心字段有：

- `strike`
- `expiry`
- `option_type`
- `underlying`

其中 `option_type` 使用 `OptionType` 枚举：

- `OptionType.CALL`
- `OptionType.PUT`

### `GreeksSnapshot`

位置：`src/core/greeks_snapshot.py`

所有引擎都应该返回这个统一结构。当前字段包括：

- `price`
- `delta`
- `gamma`
- `theta`
- `vega`
- `rho`
- `vanna`
- `volga`
- `charm`

前 6 个是当前 Black-76 已使用的字段，后 3 个是为后续高阶 Greeks 预留的扩展位。

## 怎么调用

当前最直接的调用方式是直接实例化 `Black76AnalyticEngine`。

### 最小示例

```python
from datetime import datetime

from src.core.instrument import VanillaOption, OptionType
from src.models.black76 import Black76AnalyticEngine

instrument = VanillaOption(
    strike=100.0,
    expiry=datetime(2026, 12, 31),
    option_type=OptionType.CALL,
    underlying="TEST",
)

market_data = {
    "forward": 100.0,
    "volatility": 0.20,
}

engine = Black76AnalyticEngine(rate=0.03, dividend=0.0)
result = engine.calculate(instrument, market_data)

print(result.price)
print(result.delta)
print(result.gamma)
print(result.theta)
print(result.vega)
print(result.rho)
```

### 当前调用约定

按当前实现，下面这些输入是关键的：

- `instrument.strike`
- `instrument.expiry`
- `instrument.option_type`
- `market_data["forward"]`
- `market_data["volatility"]`
- `engine.rate`
- `engine.dividend`

### 一个需要注意的点

测试 fixture 里的 `market_data` 还带有 `rate` 和 `days_to_expiry`，但按当前 `Black76AnalyticEngine` 的实现：

- `rate` 实际来自 `Black76AnalyticEngine(rate=...)`
- 到期时间实际来自 `instrument.expiry`
- `market_data["days_to_expiry"]` 并没有在引擎里参与计算

所以如果你要做真实调用，应该把“到期信息”放在 `VanillaOption.expiry` 上，把“利率信息”放在 engine 初始化参数上，而不是假设 `market_data` 里的所有字段都会被消费。

### 通过 `ModelRouter` 调用

如果只是演示当前路由器接口，可以这么写：

```python
from src.core.pricing_engine import ModelRouter
from src.models.black76 import Black76AnalyticEngine

router = ModelRouter()
router.register_engine("black76", Black76AnalyticEngine())

engine = router.route(instrument, market_data)
result = engine.calculate(instrument, market_data)
```

但要明确一点：当前 `ModelRouter` 只是返回第一个已注册的 engine，并没有真正的选型逻辑。

## 做了哪些测试

当前测试文件主要有两组有效单元测试：

### 1. `tests/unit/test_black76.py`

这组测试关注 Black-76 引擎本身是否“像一个正确的期权定价引擎”。它主要覆盖：

- 看涨、看跌期权价格为正
- 标的远期价格上升时，看涨价格上升、看跌价格下降
- 价内看涨期权应比价外看涨期权更贵
- 平价期权价格应接近经验近似值
- Put-Call Parity 是否成立
- 零波动率时价格是否回到内在价值
- 零到期时间时价格是否回到内在价值
- Delta、Vega、Theta 的符号和范围是否合理
- 短期期权的 Theta 绝对值应更大

### 2. `tests/unit/test_greeks_snapshot.py`

这组测试关注的不是“价格大概对不对”，而是“引擎给出的解析 Greeks 和数值差分 Greeks 是否一致”。它主要覆盖：

- `delta` 的解析值与中心差分值一致
- `gamma` 的解析值与中心差分值一致
- `vega` 的解析值与中心差分值一致
- `theta` 的解析值与时间差分值一致
- 深度价外场景下，若干 Greeks 应接近 0

这些数值差分逻辑放在 `src/greeks/numerical.py` 中，属于对解析引擎的重要交叉验证。

### 3. `tests/integration/test_model_router.py`

这个文件目前还是空的，所以当前项目实际上还没有真正落地的集成测试。

## 测试重点

如果只看测试的技术价值，当前最重要的不是“价格为正”这种基础断言，而是下面三类。

### 1. Put-Call Parity

这是最硬的数学约束之一。对于欧式期权，如果：

$$
C - P = e^{-rT}(F - K)
$$

成立，说明引擎在核心价格关系上是自洽的。这个测试的重要性高于大多数经验性断言，因为它不是“趋势判断”，而是精确恒等式。

### 2. 解析 Greeks 与数值 Greeks 一致性

这组测试是当前测试体系里最值得保留的一部分。原因很直接：

- 解析 Greeks 来自公式或 QuantLib 直接输出
- 数值 Greeks 来自 bump-and-reprice
- 两者实现路径不同

如果两边结果接近，就说明不是只有“价格看起来合理”，而是 Greeks 本身也大概率没有写偏。这对后续做风险分析、因子工程、IV/Greeks 面板都很关键。

### 3. 边界条件和单调性

这部分测试虽然没有 Put-Call Parity 那么“数学硬”，但在工程上非常重要，因为它能快速发现明显错误，例如：

- 波动率为 0 时价格不回内在价值
- 到期时价格不回内在价值
- 看涨期权 Delta 不在 `(0, 1)`
- Vega 不是正数
- 时间越短 Theta 没有变得更负

这类测试对防止回归很有效，尤其适合后续继续改 engine 实现时作为快速防线。

## 当前测试结构的优点

当前这套测试最大的优点是“分层清楚”：

- 一层验证价格和基本金融直觉
- 一层验证严格数学关系
- 一层验证解析 Greeks 和数值 Greeks 的一致性

也就是说，它不是只测“能不能跑”，而是在逐步回答三个问题：

1. 价格是不是方向上合理
2. 数学关系是不是成立
3. Greeks 是不是可信

这个思路是对的。

## 当前局限

README 里也应该把当前局限说清楚，避免后面误用：

- 当前只有一个可用 engine：`Black76AnalyticEngine`
- `ModelRouter` 还没有真正路由规则
- `tests/integration/test_model_router.py` 还是空文件
- `bridges.py` 里还有调试打印，不适合直接当生产代码
- 测试里部分 `market_data` 字段和当前 engine 实际消费字段并不完全一致
- 当前文档和代码都更像“研究/原型阶段”，不是完整服务化定价系统

## 适合的下一步

如果后续继续推进，这个项目比较自然的演化路径是：

1. 清理 `bridges.py` 里的调试输出
2. 统一 `market_data` 协议，避免测试输入和引擎消费字段脱节
3. 补上 `ModelRouter` 的真实路由逻辑和对应集成测试
4. 增加更多模型或更多 Greeks 输出
5. 补一个最小 API 或 CLI 入口

目前这个版本已经适合做两类事：

- 本地研究环境里直接 import 调用
- 继续在这个基础上迭代多模型定价引擎