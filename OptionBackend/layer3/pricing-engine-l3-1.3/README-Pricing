# pricing-engine-l3-1.2

这个目录不是单一模型文件，而是一条完整的 L3 期权研究链路原型。当前实现尝试把分钟级 merged 数据、期权链快照、forward 估计、隐含波动率反解、SVI 曲面拟合、Black 76 定价、Greeks 校验串起来。

这份 README 不是目录简介，而是实现说明文档。重点是说明当前代码每个部分具体怎么做、输入输出是什么、算法路径是什么、哪些地方已经能跑、哪些地方还是早期版本。

## 0. 核心抽象总览

这套代码里最重要的基础层，不是某一个具体模型，而是一组会被后续模块反复复用的抽象对象和接口。它们决定了“产品怎么表示、市场数据怎么传、波动率曲面怎么查询、定价结果怎么输出”。后面的 `SVI`、`Black76`、`Greeks`、`MarketDataProvider`、`CalibrationPipeline`，本质上都是围绕这些抽象拼起来的。

可以把这些抽象分成 6 类。

### 0.1 产品抽象：`Instrument` / `VanillaOption` / `OptionType`

位置：`src/core/instrument.py`

这组抽象解决的问题是：“一个可定价产品最少要携带什么信息”。

当前实现里：

1. `Instrument` 是所有产品对象的抽象基类。
2. `VanillaOption` 是一个具体产品，实现了香草欧式期权这类最基本合约。
3. `OptionType` 是方向抽象，统一表达 `CALL` 和 `PUT`。

`VanillaOption` 当前对外暴露的核心变量是：

- `strike`
- `expiry`
- `option_type`
- `underlying`

这几个字段就是后续定价引擎、曲面查询、Greeks 计算最基础的输入。也就是说，模型不应该关心一个期权对象是从 parquet 来的、手工构造的、还是测试 fixture 生成的；它只需要看到一个 `Instrument`，并从里面拿到标准化后的产品字段。

### 0.2 定价抽象：`PricingEngine`

位置：`src/core/pricing_engine.py`

这层抽象解决的问题是：“任何定价模型，统一应该长什么样”。

它把所有具体模型统一成一个接口：

```python
calculate(instrument, market_data) -> GreeksSnapshot
```

这意味着：

1. 输入一律是产品对象 `instrument`
2. 输入一律是市场数据字典 `market_data`
3. 输出一律是统一结果结构 `GreeksSnapshot`

`Black76AnalyticEngine` 是这个抽象的一个实现。以后如果接 `BinomialEngine`、`LocalVolEngine`、`MonteCarloEngine`，理论上也应该都复用同一套接口。

### 0.3 定价输出抽象：`GreeksSnapshot`

位置：`src/core/greeks_snapshot.py`

这层抽象解决的问题是：“不同模型算完以后，结果要怎么统一表达”。

当前统一输出结构包括：

- `price`
- `delta`
- `gamma`
- `theta`
- `vega`
- `rho`
- `vanna`
- `volga`
- `charm`

其中前 6 个是当前主引擎已经实际使用的主字段，后 3 个是更高阶 Greeks 的预留槽位。

这层抽象的重要性在于：

1. 上层策略、回测、风控逻辑不必知道底层具体是 Black 76 还是别的模型。
2. 只要模型能返回 `GreeksSnapshot`，上层读取方式就不变。
3. 数值 Greeks 校验和解析 Greeks 也可以统一落到同一个输出容器上比较。

### 0.4 曲面抽象：`VolSurface` / `SVISlice` / `SVIVolSurface`

位置：`src/core/surface.py`、`src/models/svi.py`

这层抽象解决的问题是：“波动率不是一个常数时，模型如何用统一方式查询波动率”。

这里分三层：

1. `VolSurface`
	这是最顶层接口，规定任何波动率曲面都要支持：
	- `vol(strike, expiry)`
	- `vol_vectorized(strikes, expiries)`
	- `vol_grid(strikes, expiries)`
	- `domain()`
	- `atm_vol(forward, expiry)`

2. `SVISlice`
	这是单个到期日的 smile 抽象，封装一组 SVI 参数：
	- `a`
	- `b`
	- `rho`
	- `m`
	- `sigma`
	- `tau`
	- `forward`

3. `SVIVolSurface`
	这是完整曲面对象，内部持有多个 `SVISlice`，并在到期维度上插值。

这层抽象的关键意义是：

1. 定价引擎不需要知道你是常数波动率、SVI 曲面、还是以后别的曲面。
2. 只要传进来的是一个 `VolSurface` 实现，它就能按 `(strike, expiry)` 查到波动率。
3. `SVI` 只是当前的一个具体实现，而不是整个系统绑定死的唯一形式。

### 0.5 市场快照抽象：`OptionQuote` / `OptionChainSnapshot`

位置：`src/data/options_chain.py`

这层抽象解决的问题是：“从分钟级 parquet 提取出来的期权链，怎么变成一个模型可以直接消费的标准对象”。

这里分两层：

1. `OptionQuote`
	表示某一时刻单个期权合约的报价快照，包含：
	- `instrument_id`
	- `symbol`
	- `strike`
	- `expiry`
	- `option_type`
	- `bid`
	- `ask`
	- `mid`
	- `last_trade_price`
	- `volume`
	- `spread`
	- `bid_sz`
	- `ask_sz`

2. `OptionChainSnapshot`
	表示某个 `as_of` 时刻的整条期权链，内部持有一组 `OptionQuote`，并提供：
	- `all_expiries`
	- `all_strikes`
	- `calls()`
	- `puts()`
	- `liquid_quotes()`
	- `to_dataframe()`

这层抽象非常基础，因为后面的很多模块都不是直接对原始 DataFrame 工作，而是对“标准化后的报价对象集合”工作。比如：

1. `ForwardCalculator` 实际上依赖的是按 strike 组织好的 call / put 报价。
2. `CalibrationPipeline` 依赖的是某个时点的一整条链，而不是一整天的分钟表。
3. 研究 notebook 和回测层也更适合消费这种“快照级抽象”。

### 0.6 市场输入协议抽象：`market_data` 字典

位置：主要体现在 `src/core/pricing_engine.py`、`src/models/black76.py`、`src/data/market_data.py`

这层不是 dataclass，而是一种隐式接口。它解决的问题是：“定价引擎运行时，除产品本身之外，还需要什么外部输入”。

当前 `Black76AnalyticEngine` 默认会从 `market_data` 里读：

- `forward`
- `rate`
- `volatility` 或 `vol_surface`

而 `MarketDataProvider` 试图统一生产这类输入字典。也就是说，`market_data` 虽然现在还是普通 `dict`，但它在工程里已经承担了抽象接口的角色。

它之所以重要，是因为很多后续问题都在这里汇合：

1. 远期价格从哪里来
2. 利率从哪里来
3. 波动率是常数还是曲面
4. 曲面查不到时怎么 fallback

如果以后把这层从 `dict` 升级成正式的 dataclass 或 pydantic model，整个系统的接口一致性会更强。

### 0.7 这些抽象在后续模块里是怎么被复用的

后续各模块的调用关系，基本可以概括成：

1. `OptionChainExtractor`
	从原始 DataFrame 生成 `OptionQuote` / `OptionChainSnapshot`

2. `ForwardCalculator`
	从链快照或其 DataFrame 视图中计算 forward

3. `MarketIVProcessor`
	把链中的报价转换成 `(k, iv)` 散点

4. `SVICalibrator`
	把 `(k, iv)` 拟合成 `SVISlice`

5. `SVIVolSurface`
	把多个 `SVISlice` 组合成完整 `VolSurface`

6. `Black76AnalyticEngine`
	接受 `VanillaOption + market_data`，必要时调用 `VolSurface.vol()`，最后输出 `GreeksSnapshot`

所以你理解得对，这些抽象确实是“很重要很基础”的那一层。后面的模块表面上看是在做不同事情，但它们之所以能接起来，就是因为共享了这套基础抽象。

## 1. 这套代码要解决什么问题

当前工程的目标流程是：

1. 从分钟级 `merged/gc_options` 和 `merged/gc_futures` parquet 读取一整天数据。
2. 在某个 `as_of` 时刻，从 options 表里提取每个 instrument 的最新快照，形成期权链。
3. 从 call / put 报价估算各到期日的 forward。
4. 用 Jackel 的 `lets_be_rational` 从市场价格反推 market IV 点。
5. 对每个 expiry 的 `(k, iv)` 点拟合 SVI 参数。
6. 用多条 SVI 切片构造一个可以查询的波动率曲面。
7. 定价时把曲面对象传给 Black 76 引擎，由引擎按 `(strike, expiry)` 取波动率后输出价格和 Greeks。

这里的 `k` 指对数在值程度：

$$
k = \log(K / F)
$$

这里的 SVI 总方差函数是：

$$
w(k) = a + b \left( \rho (k - m) + \sqrt{(k - m)^2 + \sigma^2} \right)
$$

Black 隐含波动率由总方差换算：

$$
\sigma_{BS}(k, \tau) = \sqrt{w(k) / \tau}
$$

## 2. 目录结构与模块职责

```text
pricing-engine-l3-1.2/
├── src/
│   ├── core/
│   │   ├── instrument.py
│   │   ├── pricing_engine.py
│   │   ├── greeks_snapshot.py
│   │   ├── surface.py
│   │   └── process.py
│   ├── data/
│   │   ├── parquet_reader.py
│   │   ├── options_chain.py
│   │   ├── forward_calculator.py
│   │   ├── rate_provider.py
│   │   ├── market_data.py
│   │   ├── vol_surface_store.py
│   │   └── gc_options/
│   ├── fitting/
│   │   ├── market_iv_processor.py
│   │   ├── svi_fitting.py
│   │   └── fitting_pipeline.py
│   ├── greeks/
│   │   └── numerical.py
│   └── models/
│       ├── black76.py
│       ├── bridges.py
│       └── svi.py
├── tests/
│   ├── conftest.py
│   ├── unit/
│   └── integration/
├── conftest.py
├── pyproject.toml
├── volsurfacetest.py
└── volsurfacetest_timer.py
```

高层分层是：

1. `core` 定义抽象接口和统一数据结构。
2. `data` 负责从 parquet 读数据、整理底层和期权链、准备利率和曲面存储。
3. `fitting` 把市场报价变成波动率曲面。
4. `models` 实现 Black 76 和 SVI 两类模型。
5. `greeks` 提供与解析解解耦的数值差分校验工具。
6. `tests` 目前主要覆盖 Black 76 和 Greeks，一般还没有完整覆盖曲面链路。

## 3. 输入数据契约

### 3.1 数据来源

`ParquetReader` 的设计目标是读取分钟级 `merged` 层：

```text
/srv/quant/shared_data/options/merged/
├── gc_futures/YYYY-MM-DD.parquet
└── gc_options/YYYY-MM-DD.parquet
```

但当前代码有一个重要实现细节：

1. `parquet_reader.py` 里的 `DEFAULT_MERGED_DIR` 当前写成了 `src\data`。
2. 也就是说，直接无参构造 `ParquetReader()` 时，默认路径不是共享数据目录。
3. 顶层实验脚本是否能直接跑通，取决于调用方有没有把路径改到真实数据位置。

### 3.2 期权表必需字段

从 `OptionChainExtractor`、`ParquetReader._normalize()` 和实验脚本可以反推，options merged 表至少要提供：

- `instrument_id`
- `datetime`
- `symbol`
- `instrument_class`
- `strike_price`
- `expiration`
- `bid_px`
- `ask_px`
- `mid_px`
- `last_trade_price`
- `volume`
- `spread_px`
- `bid_sz`
- `ask_sz`

实际用法如下：

1. `instrument_class` 被映射成 `OptionType.CALL` 或 `OptionType.PUT`。
2. `strike_price` 和 `expiration` 用来构造定价合约和 SVI 点。
3. `mid_px` 优先用作市场价格。
4. 如果 `mid_px` 无效但 `bid_px` 和 `ask_px` 有效，则用 `(bid + ask) / 2` 补一个中间价。
5. 如果 `bid/ask/mid/last_trade_price` 全都不可用，该期权会在链提取阶段被过滤掉。

### 3.3 期货表必需字段

futures merged 表至少要提供：

- `instrument_id`
- `datetime`
- `expiration`
- `close`
- `mid_px`
- `bid_px`
- `ask_px`
- `volume`

当前用途有两个：

1. 在 `MarketDataProvider.get_spot()` 里选主力期货作为底层价格源。
2. 在 `ForwardCalculator.compute_forward_from_futures()` 里按离期权到期最近的 futures contract 估算 forward。

## 4. core 层技术细节

### 4.1 `src/core/instrument.py`

这个文件定义定价对象最小抽象。

实现细节：

1. `OptionType` 的数值编码是 `CALL = 1`、`PUT = -1`。
2. `OptionType.from_string()` 兼容 `CALL/C/1` 和 `PUT/P/-1`。
3. `Instrument` 只是抽象基类，不带任何字段。
4. `VanillaOption` 当前只包含 `strike`、`expiry`、`option_type`、`underlying` 四个字段。

也就是说，当前定价引擎默认处理的是欧式香草期权，不包含 barrier、American、dividend schedule 等更复杂结构。

### 4.2 `src/core/pricing_engine.py`

这里定义统一定价接口。

实现细节：

1. `PricingEngine.calculate(instrument, market_data)` 是所有定价模型的统一入口。
2. 返回值类型设计上应为 `GreeksSnapshot`。
3. `ModelRouter` 只是一个非常薄的路由层：内部维护一个 `name -> engine` 字典和 `_rules` 列表。
4. 当前 `route()` 逻辑实际上没有真正按规则分派，只是返回第一个注册的引擎。

这说明：

1. 定价引擎抽象已经有了。
2. 模型选择逻辑还停留在占位阶段。

### 4.3 `src/core/greeks_snapshot.py`

这个 dataclass 是所有定价输出的统一结构。

当前字段：

- `price`
- `delta`
- `gamma`
- `theta`
- `vega`
- `rho`
- `vanna`
- `volga`
- `charm`

其中后面三个是可选字段，目前主引擎没有实际填充。

### 4.4 `src/core/surface.py`

这里定义 `VolSurface` 抽象接口，是曲面层的统一契约。

要求具体实现提供：

1. `vol(strike, expiry)`：逐点查询。
2. `vol_vectorized(strikes, expiries)`：向量化逐点查询。
3. `vol_grid(strikes, expiries)`：完整二维网格查询。
4. `domain()`：返回曲面有效定义域。
5. `atm_vol(forward, expiry)`：查询 ATM 波动率。

接口设计上的关键点：

1. 曲面 API 接收绝对执行价 `strike`，不是直接接收 `k = log(K/F)`。
2. 到期信息传 `datetime`，而不是年化后的 `tau`。
3. `VolSurface` 实现负责自己做时间换算和归一化。

### 4.5 `src/core/process.py`

这里只定义了一个非常轻的 `StochasticProcess` 抽象接口，要求实现 `drift()` 和 `diffusion()`。

当前主定价逻辑没有真正使用这套过程抽象，它更像后续扩展到 local vol / stochastic vol / Monte Carlo 的预留接口。

## 5. models 层技术细节

### 5.1 `src/models/black76.py`

`Black76AnalyticEngine` 是当前最成熟的可用定价引擎。

`calculate()` 逻辑是：

1. 先从 `market_data` 里读 `volatility`。
2. 如果没有 `volatility`，就尝试读取 `vol_surface`。
3. 如果 `vol_surface` 存在，则调用 `vol_surface.vol(instrument.strike, instrument.expiry)` 查询波动率。
4. `rate` 从 `market_data` 取，缺失时回退到构造函数里的默认利率。
5. 最后把 `forward`、`strike`、`expiry`、`rate`、`sigma`、`option_type` 传给桥接函数 `black76_analytic_price()`。

这意味着当前引擎支持两种模式：

1. 直接给一个标量波动率定价。
2. 给一个曲面对象，让引擎动态查波动率再定价。

### 5.2 `src/models/bridges.py`

这里的 `black76_analytic_price()` 用 QuantLib 做解析定价。

具体步骤：

1. 把 Python `datetime` 转成 `ql.Date`。
2. 设置 `ql.Settings.instance().evaluationDate`。
3. 用 `PlainVanillaPayoff` 构造欧式香草 payoff。
4. 用 `EuropeanExercise` 构造欧式行权结构。
5. 用 `FlatForward` 构造平坦利率曲线。
6. 用 `BlackConstantVol` 构造常数波动率曲线。
7. 用 `ql.BlackProcess` 而不是 `BlackScholesMertonProcess`。
8. 给 `ql.EuropeanOption` 装配 `AnalyticEuropeanEngine`。
9. 直接从 QuantLib 拿 `NPV`、`delta`、`gamma`、`thetaPerDay`、`vega`、`rho`。

这里有两个当前实现特征：

1. 函数名字叫 `spot`，但在 Black 76 语境下实际传入的是 futures / forward price。
2. 函数里还保留了大量 `print` 调试输出，因此目前更像研究调试代码，不是干净的 library 函数。

### 5.3 `src/models/svi.py`

这里实现两层对象：`SVISlice` 和 `SVIVolSurface`。

#### `SVISlice`

`SVISlice` 表示单一到期日上的 smile。

字段：

- `a`
- `b`
- `rho`
- `m`
- `sigma`
- `tau`
- `forward`

参数校验：

1. `b >= 0`
2. `rho ∈ [-1, 1]`
3. `sigma > 0`
4. `tau > 0`

核心方法：

1. `total_variance(k)` 直接按 SVI 公式算总方差。
2. `vol(k)` 先算 `w(k)`，再返回 `sqrt(w / tau)`。
3. `vol_vectorized(k)` 对数组一次性算总方差和波动率。
4. `atm_vol()` 直接取 `k = 0`。

#### `SVIVolSurface`

这个类把多个 `SVISlice` 组合成一张到期维度连续的曲面。

构造阶段做的事情：

1. 把所有 expiry 排序。
2. 提取 `tau` 列表和 `forward` 列表。
3. 对五个 SVI 参数 `a/b/rho/m/sigma` 分别建立插值器。

插值策略：

1. 如果到期点数至少 3 个，用 `PchipInterpolator`。
2. 如果只有 2 个点，用线性插值。
3. `PCHIP` 的选型目的是减少普通三次样条可能引入的额外振荡。

曲面查询流程：

1. 先把 `expiry` 转成年化 `tau`。
2. 通过 `_forward_at()` 在线性插值后的 forward term structure 上取 `F`。
3. 用 `k = log(K/F)` 把 strike 变成对数在值程度。
4. 如果查询到期日与已有切片是同一天，就直接用该切片。
5. 否则调用 `_interpolate_slice(tau)`，在参数空间插一个虚拟切片，再用虚拟切片查询。

`domain()` 的做法：

1. 对每条切片，先算 ATM vol。
2. 用 `forward * exp(±3 * vol_atm * sqrt(tau))` 估一个合理 strike 区间。
3. 所有切片的上下界合并成整张曲面的 domain。

还提供了：

1. `from_params_grid()`：从参数矩阵直接构建曲面。
2. `to_params_matrix()`：把当前曲面导出成参数矩阵。
3. `expiry_list`、`tau_list`、`forward_list`：便于外部持久化或可视化。

## 6. fitting 层技术细节

### 6.1 `src/fitting/market_iv_processor.py`

`MarketIVProcessor` 负责把期权价格点变成按到期分组的 market IV 点。

输入：

1. `option_quotes`：每个元素是一个 dict，至少包含 `strike`、`price`、`expiry`、`is_call`。
2. `forwards`：`expiry -> forward` 的映射。

核心步骤：

1. 对每个 quote 取出 `expiry`。
2. 用 `(expiry - as_of).days / 365.25` 计算 `tau`。
3. 从 `forwards` 里取对应到期的 `forward`。
4. 调用 `implied_volatility_from_a_transformed_rational_guess()` 反解隐含波动率。
5. 只保留 `0 < iv < 2.0` 的点。
6. 把 strike 归一化成 `k = log(K / F)`。
7. 输出结构是 `{expiry: [(k, iv), ...]}`。

当前实现特点：

1. 失败点直接 `print warning` 并跳过。
2. IV 合理区间被硬编码成 `0% - 200%`。
3. `tau` 用 `days / 365.25`，没有更复杂的 day-count convention。

### 6.2 `src/fitting/svi_fitting.py`

`SVICalibrator` 负责对单个到期日做 SVI 拟合。

#### 输入要求

1. 至少需要 5 个 market IV 点。
2. 每个点是 `(k, iv)`。
3. 传入 `tau` 和 `forward`，最后装配到 `SVISlice`。

#### 目标函数

先把 IV 变成总方差：

$$
w_i = iv_i^2 \cdot \tau
$$

然后对 SVI 总方差做最小二乘：

$$
\min \sum_i \omega_i (w_{SVI}(k_i) - w_i)^2 + penalty
$$

这里的实现细节是：

1. 权重 `weights` 用高斯函数，中心在 `k = 0`，也就是 ATM 附近权重更高。
2. `weights = exp(-k^2 / (2 * 0.1^2))` 后再归一化。
3. 对 `w_svi` 做 `max(w_svi, 1e-8)` 防御性截断。
4. 对 `a/b/rho/sigma` 不合理值加惩罚项。

#### 参数边界

边界是根据样本动态估出来的：

1. `a` 以最小总方差和最大总方差为参考。
2. `b >= 0`，上界与总方差量级相关。
3. `rho ∈ [-0.999, 0.999]`。
4. `m` 在 `ks` 范围附近放宽 `±0.5`。
5. `sigma >= 0.01`。

#### 优化策略

默认是两阶段优化：

1. 先用 `differential_evolution` 找一个较好的全局起点。
2. 再用 `L-BFGS-B` 做局部精调。

如果 `use_global_opt = False`，则直接从初值进入局部优化。

初始猜测的做法：

1. `a` 用最小总方差的 `0.8` 倍。
2. `b` 用 `w_range / (k_range + 0.1)` 估一个斜率量级。
3. `rho = 0.0`。
4. `m` 用 `ks` 中位数。
5. `sigma` 用 `std(ks)`，但至少 `0.1`。

### 6.3 `src/fitting/fitting_pipeline.py`

`CalibrationPipeline` 是把 IV 反解和 SVI 拟合串起来的完整流程入口。

流程：

1. `MarketIVProcessor.compute_market_ivs()` 先把期权报价转成 `{expiry: [(k, iv)]}`。
2. 过滤掉报价点数少于 `min_quotes_per_expiry` 的 expiry。
3. 如果有效 expiry 少于 2 个，直接报错。
4. 对每个有效 expiry：
	- 计算 `tau`
	- 取该 expiry 的 `forward`
	- 调 `SVICalibrator.calibrate_slice()`
	- 打印拟合质量
5. 把所有拟合成功的切片装进 `SVIVolSurface`。

拟合质量度量是：

1. `MAE`
2. `RMSE`

误差是在模型 IV 和 market IV 上直接比较，不是在 price space 里比较。

## 7. data 层技术细节

### 7.1 `src/data/parquet_reader.py`

`ParquetReader` 提供三个核心能力：

1. `read_day(leaf, dt)`：读单日 parquet。
2. `read_date_range(leaf, start, end)`：读日期区间并拼接。
3. `available_dates()` 和 `latest_date()`：列出可用日期。

标准化逻辑 `_normalize()`：

1. 把 `datetime` 列统一转成 pandas `Timestamp`。
2. 对价格、成交量、行权价、乘数等列做 `to_numeric(errors='coerce')`。
3. 把 `expiration` 转成 pandas datetime。
4. 如果是 options leaf，额外把 `fut_expiration` 也转成 datetime。

### 7.2 `src/data/options_chain.py`

这里有三层对象：

1. `OptionQuote`：单合约快照。
2. `OptionChainSnapshot`：某个时点的整条期权链。
3. `OptionChainExtractor`：从 merged DataFrame 中提取链。

#### `OptionQuote`

字段包括：

- `instrument_id`
- `symbol`
- `strike`
- `expiry`
- `option_type`
- `bid`
- `ask`
- `mid`
- `last_trade_price`
- `volume`
- `spread`
- `bid_sz`
- `ask_sz`

两个辅助属性：

1. `mid_or_last`：优先 `mid`，没有则退到 `last_trade_price`。
2. `is_liquid`：要求 bid/ask 都有效，且相对价差足够小。

当前流动性判断规则：

1. 如果 `mid > 0`，要求 `(ask - bid) / mid < 0.10`。
2. 否则要求 `(ask - bid) / bid < 0.15`。

#### `OptionChainExtractor.extract()`

处理步骤：

1. `_snapshot_at()`：先在 `datetime <= as_of` 的行里，按 `instrument_id` 分组取最后一条。
2. `_apply_filters()`：
	- 过滤掉 `strike_price <= 0` 的行
	- 过滤掉 `instrument_class` 缺失的行
	- 如果开启 `filter_zero_bid_ask`，要求 `bid_px/ask_px/mid_px/last_trade_price` 至少一项有效
	- 如果配置了 `min_volume`，按成交量过滤
3. 对每一行：
	- 把 `instrument_class` 转成 `OptionType`
	- 优先取 `mid_px`
	- 如果 `mid_px` 无效且 `bid_px/ask_px` 有效，用 `(bid + ask) / 2` 补中间价
	- 组装成 `OptionQuote`

这里有一个实现现状：

1. `_get_underlying_price()` 已经写了，但在 `extract()` 主流程里当前没有真正使用。
2. 也就是说，链提取主要针对 options 自身快照，底层期货价格挂接还没完全并入这一步。

### 7.3 `src/data/forward_calculator.py`

当前实现了三种 forward 估计方法。

#### 方法一：`compute_forward_from_futures()`

1. 计算每个期货合约到期日与目标期权到期日的绝对日差。
2. 选日差最小的期货合约。
3. 用该合约的 `mid_px` 作为 forward。

#### 方法二：`compute_forward_from_spot_rate()`

直接使用 cost-of-carry 公式：

$$
F = S \cdot e^{(r - q) \tau}
$$

#### 方法三：`compute_forward_from_put_call_parity()`

按 Put-Call parity 反推：

$$
C - P = (F - K)e^{-r\tau}
$$

所以：

$$
F = K + (C - P)e^{r\tau}
$$

#### 当前实验脚本实际使用的方法：`compute_forward_quick()`

这是当前 SVI 实验最常用的快速估计器，做法是：

1. 把 calls 和 puts 的 strike 合并。
2. 用 strike 中位数近似 ATM strike。
3. 计算每个 strike 到 ATM 的距离。
4. 在 call 和 put 两边各自取距离 ATM 最近的 `n_strikes` 个执行价。
5. 按 strike merge call/put 报价。
6. 对每个合并后的 strike 计算一个 `F(K)`。
7. 对所有 `F(K)` 做简单平均，作为该 expiry 的 forward。

这不是严格的无套利 forward 曲线构建，更像研究阶段的快速启发式估计。

### 7.4 `src/data/rate_provider.py`

目前利率层还是简化实现。

`RateProvider`：

1. `get_rate()` 直接返回固定利率。
2. `get_curve()` 用若干标准到期点构造一条平坦曲线。
3. `get_dividend_yield()` 对 GC 资产当前直接回同一个固定利率，其他资产回 0。

这说明当前代码把黄金期货的 convenience yield / funding 成本做了非常简化的代理。

### 7.5 `src/data/market_data.py`

`MarketDataProvider` 是市场数据统一入口。

它内部组合了：

1. `ParquetReader`
2. `RateProvider`
3. `OptionChainExtractor`
4. `VolSurfaceStore`

#### 期货价格提取：`get_spot()` / `get_spot_with_info()`

步骤：

1. 读取当日期货表。
2. 限制在 `datetime <= as_of` 的行。
3. 在当日数据里按 `instrument_id` 聚合成交量，取成交量最大的合约作为主力。
4. 从该主力合约最后一行里按顺序尝试 `price_col -> close -> mid_px`。
5. 如果还没有价格，再尝试 `bid/ask` 中间价。

#### 期权链提取：`get_option_chain()`

1. 读当日 options parquet。
2. 读当日期货 parquet。
3. 调 `OptionChainExtractor.extract()` 生成 `OptionChainSnapshot`。

#### 校准专用链：`get_option_chain_for_calibration()`

1. 先提取整条链。
2. 只保留 `liquid_quotes()`。
3. 按 expiry 分组。
4. 只保留每个 expiry 至少有 `min_liquid_quotes_per_expiry` 个流动性报价的到期。
5. 要求有效 expiry 数量至少达到 `min_expiries`。

#### 一站式定价输入：`get_pricing_market_data()`

它会为单个期权构造 market data dict，包含：

- `spot`
- `rate`
- `dividend`
- `tau`
- `fut_info`
- 以及 `vol_surface` 或默认波动率

这里有一个当前实现细节：

1. 该函数失败回退时设置的是 `sigma = 0.20`。
2. 但 `Black76AnalyticEngine` 当前读取的是 `volatility` 键，而不是 `sigma`。
3. 所以这一步在直接串主引擎时，键名目前并不完全一致。

### 7.6 `src/data/vol_surface_store.py`

`VolSurfaceStore` 提供曲面的内存缓存和 parquet 持久化。

保存逻辑：

1. 对每个 expiry 把一个 `SVISlice` 展开成一行。
2. 行里保存 `as_of`、`underlying`、`expiry`、`tau`、`forward`、`a/b/rho/m/sigma`。
3. 同一 `underlying` 下保存到 `volsurf_<underlying>.parquet`。
4. 如果相同 `as_of` 已存在，先删旧快照再写新快照。

加载逻辑：

1. 先查 10 分钟内有效的内存缓存。
2. 否则从 parquet 读。
3. 如果指定 `as_of`，按该时间过滤；否则取最新快照。
4. 逐行重建 `SVISlice`，再组装成 `SVIVolSurface`。

当前这里存在一个需要注意的实现问题：

1. `_load_from_parquet()` 末尾构造 `SVIVolSurface` 时只传了 `underlying` 和 `as_of`。
2. 但 `SVIVolSurface` 构造器实际还需要 `slices`。
3. 所以这个加载逻辑当前从代码上看并不完整，需要修正后才能稳定工作。

## 8. greeks 层技术细节

### `src/greeks/numerical.py`

这里用 bump-and-revalue 做独立数值校验，不依赖解析公式。

#### Delta

中心差分：

$$
\Delta \approx \frac{V(F + h) - V(F - h)}{2h}
$$

#### Gamma

二阶中心差分：

$$
\Gamma \approx \frac{V(F + h) - 2V(F) + V(F - h)}{h^2}
$$

#### Vega

对 `volatility` 做中心差分：

$$
Vega \approx \frac{V(\sigma + h) - V(\sigma - h)}{2h}
$$

#### Theta

当前实现是向后差分，但注意单位是每天：

$$
\Theta \approx \frac{V(T - 1\text{ day}) - V(T)}{1}
$$

也就是说当前 `theta_bump()` 返回的不是严格年化 Theta，而是按天的差分近似，这一点和某些 textbook 定义不完全一致。

## 9. 顶层实验脚本怎么跑

### 9.1 `volsurfacetest.py`

这是一个手工实验脚本，顺序是：

1. `ParquetReader.read_day('gc_options', date(...))` 读取一天的 options 数据。
2. 选一个目标分钟 `minute_of_chain`。
3. 检查 dataframe 的时区，并把 `minute_of_chain` 对齐到同一时区。
4. 用 `RateProvider.get_rate()` 取利率。
5. 用 `OptionChainExtractor.extract()` 在该分钟提取期权链。
6. 把期权链转成 DataFrame 后，拆成 calls 和 puts。
7. 对每个 expiry 用 `ForwardCalculator.compute_forward_quick()` 估 forward。
8. 把链中每个报价转成 `{strike, price, expiry, is_call}` 格式。
9. `CalibrationPipeline.calibrate_surface()` 拟合曲面。
10. 读 `surface.domain()`，构造 strike 和 expiry 网格。
11. `surface.vol_grid()` 生成二维 IV 网格。
12. 用 matplotlib 画 3D surface。

### 9.2 `volsurfacetest_timer.py`

它和上面的脚本流程相同，只是每一步外面包了 `Timer`，分别记录：

1. 读 parquet
2. 时区处理
3. 取利率
4. 提取期权链
5. 拆分 call / put
6. 算 forward
7. 准备 quote list
8. 拟合曲面
9. 生成网格
10. 计算 IV grid
11. 可视化渲染

这个脚本主要用于粗略性能定位，不是库 API 的一部分。

## 10. 测试覆盖现状

### 10.1 已覆盖内容

当前 `pytest` 里主要覆盖两块：

1. `tests/unit/test_black76.py`
	- 价格为正
	- 价内价外关系
	- 远期单调性
	- Put-Call parity
	- 零波动率等边界条件
2. `tests/unit/test_greeks_snapshot.py`
	- 解析 Delta 与数值 Delta 一致
	- 解析 Gamma 与数值 Gamma 一致
	- 解析 Vega 与数值 Vega 一致
	- 解析 Theta 与数值 Theta 一致

`tests/conftest.py` 负责提供：

1. 基础 call / put
2. 价内 / 价外合约
3. 极短到期合约
4. 标准市场参数和高波动率参数

### 10.2 尚未覆盖内容

当前还没有真正用 `pytest` 稳定覆盖下面这些链路：

1. `vol_surface` 查询分支的 Black 76 定价。
2. `MarketIVProcessor` 的 IV 反解质量。
3. `SVICalibrator` 的拟合稳定性。
4. `CalibrationPipeline` 的端到端流程。
5. `VolSurfaceStore` 的 parquet 存取。

`tests/integration/test_model_router.py` 目前还是空文件，说明集成测试结构已预留，但内容还未补齐。

## 11. 依赖与运行方式

当前项目使用 Poetry 管理依赖，核心包包括：

1. `QuantLib`
2. `numpy`
3. `scipy`
4. `pandas`
5. `pyarrow`
6. `matplotlib`
7. `py-lets-be-rational`

测试相关依赖：

1. `pytest`
2. `pytest-cov`
3. `black`
4. `ruff`

常用命令：

```bash
poetry install
poetry run pytest
poetry run pytest tests/unit/test_black76.py
poetry run python volsurfacetest.py
poetry run python volsurfacetest_timer.py
```

根目录 `conftest.py` 的作用是把 `src/` 注入 `sys.path`，确保 pytest 运行时能直接导入 `src.*` 模块。

## 12. 当前实现状态总结

从代码层面看，这个工程已经具备下面这些实质能力：

1. 能读取分钟级 parquet 并标准化关键字段。
2. 能从某分钟之前的 options 表里提取每个合约一条最新快照。
3. 能基于 call / put 报价估一个可用的 forward。
4. 能用 Jackel 算法把报价转换成 market IV 点。
5. 能对多到期拟合 SVI 并形成曲面对象。
6. 能用 Black 76 从标量 volatility 或 `vol_surface` 定价。
7. 能用数值差分对 Greeks 做独立校验。

同时也存在明显的早期实现痕迹：

1. 默认 parquet 路径还没对齐真实共享目录。
2. `MarketDataProvider` 和 `Black76AnalyticEngine` 的波动率键名目前不完全一致。
3. `VolSurfaceStore` 的反序列化构造逻辑目前不完整。
4. `ModelRouter` 还没有真正的路由规则。
5. 曲面链路还缺完整的 pytest 覆盖。
6. 若干文件还保留调试 `print` 和实验性实现。

所以最准确的定位是：

这不是一个空架子，它已经包含可运行的研究链路；但它也还不是一个清理完毕、接口冻结、测试完备的生产级定价系统。
