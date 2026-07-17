# analysis — IV 分析引擎

`src/analysis/` 是 `pricing-engine-l3-1.2` 的应用层扩展包。它基于已有的 `VolSurface` 和 `Black76AnalyticEngine`，实现 6 个期权隐含波动率分析指标，支持历史批量分析和实时流分析两种运行模式。

## 六个指标

| # | 指标 | 说明 | 依赖 |
|---|------|------|------|
| ① | 30D ATM IV | 30 天平值隐含波动率，波动率水位温度计 | `VolSurface.atm_vol()` |
| ② | IV Rank / Percentile / Z-score | 当前 IV 在历史窗口中的位置 | 引擎内部累积的 30D ATM IV 历史 |
| ③ | ATM Term Structure | 不同期限（7D~180D）的 ATM IV 曲线 | `VolSurface.atm_vol()` |
| ④ | Smile / Skew（RR25 & BF25） | 25Δ 风险逆转 + 蝶式价差 + 完整 smile 曲线 | `VolSurface.vol()` + `forward_at()` + Black-76 delta 二分反解 |
| ⑤ | IV vs Realized Vol | 隐含波动率与已实现波动率的 Spread / Ratio | 外部传入的日频 `log_returns` |
| ⑥ | Volatility Cone | 当前 IV 在历史 RV 分位锥上的位置 | 外部传入的日频 `log_returns` |

## 目录结构

```text
src/analysis/
├── __init__.py
├── iv_analysis.py              # 核心引擎：IVAnalysisSnapshot + IVAnalysisEngine
├── README.md                   # 本文档
└── runners/
    ├── __init__.py
    ├── visualization.py        # 6 个画图函数（matplotlib 纯函数，ax 参数可复用）
    ├── historical.py           # 历史批量分析（parquet → SVI 校准 → 6 指标 → 汇总图）
    └── streaming.py            # 实时流分析框架（FakePriceFeed 占位，IBKR 接入后替换）

tests/unit/
└── test_iv_analysis.py         # 31 个单元测试
```

## 核心设计

### 1. 输出结构：`IVAnalysisSnapshot`

所有分析结果通过一个 frozen dataclass 统一输出，保证不可变性：

```python
@dataclass(frozen=True)
class IVAnalysisSnapshot:
    underlying: str
    as_of: datetime
    atm_iv_30d: float                                       # ①
    iv_rank: Optional[float] = None                          # ②
    iv_percentile: Optional[float] = None
    iv_zscore: Optional[float] = None
    atm_term_structure: Dict[int, float] = field(...)        # ③
    rr_25: Optional[float] = None                            # ④
    bf_25: Optional[float] = None
    smile_curve: Optional[Dict[str, List[float]]] = None
    iv_rv_spreads: Optional[Dict[int, float]] = None         # ⑤
    iv_rv_ratios: Optional[Dict[int, float]] = None
    vol_cone: Optional[Dict[int, Dict[str, float]]] = None   # ⑥
    cone_position: Optional[str] = None
```

### 2. 引擎：`IVAnalysisEngine`

```python
engine = IVAnalysisEngine(surface=surface, rate=0.03, annual_factor=252.0)
snapshot = engine.analyze(log_returns=log_returns)
```

- **历史管理**：引擎内部自动累积每次 `analyze()` 的 30D ATM IV 到 `_iv_history`，用于指标 ② 的计算。Rank/Percentile 基于入库**前**的历史窗口计算，避免"自己跟自己比"导致冷启动百分位恒为 100%。
- **曲面更新**：`update_surface(surface)` 支持 streaming 场景下切换曲面引用。
- **年化因子**：`annual_factor` 默认 252（日度），可按数据频率改为 52（周度）、12（月度）。
- **异常防御**：NaN 拦截、IV 合理范围过滤 [0.1%, 500%]、浮点精度容差、二分法收敛校验。

### 3. 两种运行模式

**历史批量分析（`runners/historical.py`）：**

```bash
cd OptionBackend/layer3/pricing-engine-l3-1.2
poetry run python -m src.analysis.runners.historical
```

读取 merged parquet → 多时间点 SVI 校准 → `analyze()` → 2×3 汇总图。日期、时间粒度、数据路径均通过 `CONFIG` dict 配置。

**实时流分析（`runners/streaming.py`）：**

```bash
poetry run python -m src.analysis.runners.streaming
```

逐 tick 推送 → `update_surface()` + `analyze()`。当前使用 `FakePriceFeed`（随机游走）和 `build_fake_surface`（合成 SVI 曲面）占位，IBKR 接口接入后替换两个 TODO。

**可视化输出：**

```python
from src.analysis.runners.visualization import plot_30d_atm_iv_series, ...

# 单独使用
ax = plot_30d_atm_iv_series(engine.iv_history)

# 或组合到 2×3 网格
fig, axes = plt.subplots(2, 3, figsize=(18, 10))
plot_30d_atm_iv_series(engine.iv_history, ax=axes[0, 0])
plot_iv_rank(engine.iv_history, ax=axes[0, 1])
...
```

6 个画图函数都是纯函数，支持 `ax` 参数复用，内置中文字体兼容链（macOS PingFang → Linux WenQuanYi → DejaVu fallback）。

### 4. 已有接口复用

| 已有接口 | 位置 | 用途 |
|---------|------|------|
| `SVIVolSurface.atm_vol()` | `models/svi.py` | 指标 ①③，forward 参数为死参数（ATM = k=0） |
| `SVIVolSurface.vol()` | `models/svi.py` | 指标 ④ smile 曲线采样，内部自动 k=log(K/F) |
| `SVIVolSurface.forward_at()` | `models/svi.py` | 指标 ④ 25Δ 反解需要 forward |
| `Black76AnalyticEngine.calculate()` | `models/black76.py` | 指标 ④ 二分法计算 delta |
| `VanillaOption` / `OptionType` | `core/instrument.py` | 构造临时定价请求 |
| `CalibrationPipeline.calibrate_surface()` | `fitting/fitting_pipeline.py` | 历史分析中校准曲面 |

### 5. 指标 ④ 的 25Δ 反解逻辑

```
target_expiry = surface.as_of + 30D
F = surface.forward_at(target_expiry)
→ 二分法在 [0.3F, 3F] 内搜索 K，使得 Black-76 |delta| = 0.25
→ 每次迭代 sigma 从 surface.vol(K_mid, expiry) 动态获取
→ 末段校验 delta 误差 < tol×10，否则返回 None
```

当 SVI 曲面 wing 过陡（报价点数 <10 的到期日常见），25Δ 行权价可能超出搜索区间，此时返回 None 而非不可靠的数值。

## 测试

```bash
poetry run pytest tests/unit/test_iv_analysis.py -v    # 31 个测试
```

覆盖：正常路径（平坦 smile + 偏斜 smile）、冷启动（历史不足时返回 None）、单切片曲面、空收益率、`force_partial` 模式、frozen dataclass 不可变性。

## 依赖

引擎依赖项目中已有的 `VolSurface`、`Black76AnalyticEngine`、`VanillaOption`。可视化依赖 `matplotlib`、`numpy`。历史分析 runner 额外依赖 `pandas`、`pyarrow`（parquet 读取）。

## 当前局限

- 指标 ⑤⑥ 需要足够长的历史日频收益率序列，单日数据下返回 None。
- streaming 使用假数据，待 IBKR 接口接入后替换。
- 指标 ④ 在部分报价稀疏的到期日上返回 None（见上方说明）。
