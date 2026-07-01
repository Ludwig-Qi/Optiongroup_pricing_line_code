# pricing-engine-l3

## 项目定位

`pricing-engine-l3` 是 `OptionBackend` 在 Layer 3 中预留的期权定价引擎核心子项目。

从当前代码状态看，这个项目已经完成了基础工程骨架和模块分层设计，但核心定价逻辑仍处于待实现阶段。换句话说，它现在更像一个“定价引擎框架模板”，而不是已经可直接生产使用的完整引擎。

它的目标很明确：

- 为上层策略、风险暴露分析、IV 曲面和 Greeks 计算提供统一定价能力
- 将“合约定义”“市场输入”“定价过程”“模型实现”拆分为独立模块
- 为后续接入 Black-76、QuantLib 以及更复杂桥接模型保留扩展位
- 输出统一格式的 Greeks 结果，方便被 Layer 2 特征工程和 Layer 3 展示层复用

## 当前项目结构

```text
pricing-engine-l3/
├── pyproject.toml
├── poetry.lock
└── src/
    ├── core/
    │   ├── __init__.py
    │   ├── greeks_snapshot.py
    │   ├── instrument.py
    │   ├── pricing_engine.py
    │   └── process.py
    └── models/
        ├── __init__.py
        ├── black76.py
        └── bridges.py
```

## 架构解释

项目采用非常典型的“核心抽象层 + 模型实现层”结构。

### 1. `src/core`: 领域核心层

这个目录负责定义定价引擎的公共领域对象和运行流程，不直接绑定某个具体模型。

#### `greeks_snapshot.py`

这是当前项目里唯一已有明确实现的核心数据结构。

它定义了一个统一的 `GreeksSnapshot` 数据类，字段包括：

- `price`
- `delta`
- `gamma`
- `theta`
- `vega`
- `rho`
- `vanna`
- `volga`
- `charm`

这说明项目在架构上已经先确定了一件很重要的事：

**无论底层使用什么模型，最终都要返回统一格式的 Greeks 快照。**

这个设计的价值在于：

- 上层调用方不需要知道底层是 Black-76、QuantLib 还是桥接模型
- Layer 2 可以稳定消费 Greeks 结果做特征工程
- Layer 3 可以稳定消费 Greeks 结果做页面展示和风险聚合

#### `instrument.py`

从命名上看，这里应该承载“被定价对象”的定义，也就是期权合约或标准化合约输入。

通常这个模块未来会负责：

- 合约类型定义，例如 `call` / `put`
- 执行价、到期日、标的价格、贴现率、波动率等输入封装
- 合约合法性校验
- 将外部数据源格式转换为定价引擎内部统一格式

当前该文件为空，说明项目已经预留了“合约领域对象”这一层，但尚未落地。

#### `pricing_engine.py`

这个文件按职责应该是整个项目的主入口。

它未来最合理的职责包括：

- 接收标准化合约输入和市场参数
- 选择或注入具体定价模型
- 调用定价流程
- 返回统一的 `GreeksSnapshot`

如果后续设计为面向对象结构，这里很可能会出现类似下面的抽象：

```python
class PricingEngine:
    def price(self, instrument) -> GreeksSnapshot:
        ...
```

也可能进一步支持：

- 单次定价
- 批量定价
- 多模型切换
- 失败回退逻辑

当前该文件为空，说明“引擎入口层”已经被架构明确，但实现未开始。

#### `process.py`

从命名看，这个模块更像“定价流程编排层”。

它和 `pricing_engine.py` 的区别通常是：

- `pricing_engine.py` 更偏对外接口
- `process.py` 更偏内部计算步骤组织

这个模块未来可能负责：

- 预处理输入参数
- 构造时间到期 `TTM`
- 计算远期价格或贴现因子
- 调用具体模型公式或 QuantLib 对象
- 汇总 Greeks 并构造 `GreeksSnapshot`

如果项目后续要支持多种资产、多个模型和不同市场约定，这一层会非常重要，因为它负责把“业务输入”和“数值模型”隔离开。

### 2. `src/models`: 模型实现层

这个目录负责放具体的定价模型实现。

#### `black76.py`

这个命名非常清晰，说明项目当前预期的首个核心模型是 **Black-76**。

这通常适用于：

- 期货期权
- 商品期权
- 以远期或期货价格为基础的欧式期权定价

对于你这个研究目录的上下文来说，这个选择是合理的，因为整个仓库明显围绕期货、期权、波动率和 Greeks 分析展开。

这个模块未来大概率会承担：

- Black-76 价格公式
- 一阶和二阶 Greeks 解析解
- 辅助输入处理，例如标准差项、贴现、到期时间

当前文件为空，所以 README 里应把它解释为“目标模型实现位”，而不是已完成模型。

#### `bridges.py`

这个名字通常表示“桥接层”，也就是在不同模型、外部库或内部数据结构之间做适配。

该模块未来很可能负责：

- 在内部 `instrument` 对象与 QuantLib 对象之间做转换
- 在自研公式实现与外部数值库之间做统一接口
- 屏蔽不同模型实现细节，让 `pricing_engine` 层用一致方式调用

如果后面你们既想保留纯 Python 解析公式实现，又想引入 QuantLib 做高精度或更复杂产品支持，这一层会很有价值。

## 设计上的分层关系

可以把当前架构理解成下面这条链路：

```text
外部市场数据 / 合约定义
        -> instrument
        -> process
        -> pricing_engine
        -> models.black76 / models.bridges
        -> GreeksSnapshot
        -> 上层风险分析 / 特征工程 / 展示
```

更准确地说，项目想解决的是三件事：

1. 统一输入
2. 隔离模型
3. 统一输出

这正是一个可维护定价引擎应该具备的最小架构骨架。

## 当前已完成与未完成部分

### 已完成

- Poetry 工程化配置已经建立
- 依赖已经声明，包括 `quantlib`、`numpy`、`scipy`、`pydantic`、`fastapi`、`uvicorn`
- 模块目录已经按职责拆分为 `core` 和 `models`
- Greeks 统一输出结构 `GreeksSnapshot` 已定义

### 尚未完成

- 合约输入对象 `instrument.py`
- 引擎主入口 `pricing_engine.py`
- 计算流程编排 `process.py`
- Black-76 公式实现 `black76.py`
- QuantLib 或外部模型桥接 `bridges.py`
- 对外 API 或服务层代码
- 测试用例和示例调用

## 依赖与技术栈含义

从 `pyproject.toml` 可以看出，这个项目的设计意图不是只做一个数学函数文件，而是准备做成一个可以被服务化调用的定价子系统：

- `quantlib`: 复杂定价或标准库支持
- `numpy` / `scipy`: 数值计算基础
- `pydantic` / `pydantic-settings`: 输入校验与配置管理
- `fastapi` / `uvicorn`: 暴露为服务接口的可能性

这意味着它未来可以有两种形态：

- 作为内部 Python 库，被上层研究或因子模块直接 import
- 作为独立服务，被其他组件通过 HTTP 调用

## 适合的未来落地方向

如果按当前骨架继续推进，一个比较合理的实现顺序是：

1. 在 `instrument.py` 定义标准化期货期权输入对象
2. 在 `models/black76.py` 实现价格和 Greeks
3. 在 `core/process.py` 把输入转换为 Black-76 需要的中间参数
4. 在 `core/pricing_engine.py` 提供统一 `price()` 接口
5. 在 `models/bridges.py` 中补 QuantLib 适配器
6. 增加单元测试和最小示例
7. 如有需要，再用 FastAPI 暴露接口

## 对这个项目架构的总结

这个项目的架构思路是正确的，而且很清晰：

- `core` 负责定义定价领域抽象
- `models` 负责提供具体模型实现
- `GreeksSnapshot` 负责统一结果协议
- 未来可以同时支持自研公式实现和外部库桥接

但从代码完成度看，它目前仍然是一个“定价引擎脚手架”，不是“已经实现的完整定价系统”。

因此，对外描述时最准确的说法应该是：

**这是一个面向期货期权定价的 Layer 3 引擎骨架项目，已经确定了模块边界和输出协议，后续将围绕 Black-76 与 QuantLib 桥接逐步补全具体定价能力。**