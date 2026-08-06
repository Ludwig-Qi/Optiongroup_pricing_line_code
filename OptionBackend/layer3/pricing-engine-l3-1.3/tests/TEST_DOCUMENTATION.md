# Pricing Engine 测试文档

## 1. 测试目的

验证 Layer 3 定价引擎核心模块的正确性，覆盖 Black-76 定价、SVI 曲面数学、Greeks 计算、IV 分析 4 个模块。选择这 4 个模块是因为：Black-76 是整个定价体系的基础、SVI 是曲面核心、Greeks 是策略和风控的依赖、IV 分析是引擎的最终输出。所有测试使用合成数据（不依赖 parquet），保证可复现、可独立运行。共有 fixtures 定义在 `tests/conftest.py`。

---

## 2. 测试组成

| 测试文件 | 测试数 | 对应模块 |
|------|------|------|
| `test_black76.py` | 14 | Black-76 定价引擎 |
| `test_svi_surface.py` | 5 | SVI 曲面切片 |
| `test_iv_analysis.py` | 41 | IV 分析引擎 |
| `test_greeks_snapshot.py` | 5 | 数值差分 Greeks 交叉验证 |
| `test_model_router.py` | 0 | 集成测试（占位） |
| **合计** | **65** | |

**当前状态**：65/65 全部通过（2026-08-06 验证）。

### 测试文件与源码对应

| 测试文件 | 覆盖的源码模块 |
|------|------|
| `test_black76.py` | `models/black76.py`、`models/bridges.py` |
| `test_svi_surface.py` | `models/svi.py`（SVISlice） |
| `test_iv_analysis.py` | `analysis/iv_analysis.py` |
| `test_greeks_snapshot.py` | `greeks/numerical.py`、`models/black76.py` |
| `test_model_router.py` | `core/pricing_engine.py`（ModelRouter），未实现 |

---

## 3. 各模块详细说明

### 3.1 test_black76.py — Black-76 定价引擎

**测试目的**：验证 Black-76 公式实现的数学正确性。

**测试组成**：`TestBlack76Engine`（14 个测试）。

**输入数据**：

| Fixture | 内容 |
|------|------|
| `basic_call` / `basic_put` | strike=100, expiry=2026-12-31, 标准期权 |
| `itm_call` / `otm_call` | strike=80/120, 价内/价外 |
| `very_short_expiry` | 2 天后到期 |
| `basic_market` | forward=100, volatility=0.20, rate=0.05 |

**输出结果**：`GreeksSnapshot`（price, delta, gamma, theta, vega, rho）

**通过标准**：

| 验证项 | 标准 | 精度来源 |
|------|------|------|
| 价格 > 0 | `price > 0` | 理论约束，无容差 |
| 价内 > 价外 | `ITM_price > OTM_price` | 理论约束 |
| Put-Call 平价 | C - P 与 e^{-rT}(F - K) 偏差 < 1e-6 | 解析恒等式，float64 舍入 |
| 零波动率 → 内在价值 | 偏差 < 1e-6 | 解析恒等式 |
| Call Delta | ∈ (0, 1) | 理论边界 |
| Put Delta | ∈ (-1, 0) | 理论边界 |
| Gamma > 0 | `gamma > 0` | 理论约束 |
| Vega > 0 | `vega > 0` | 理论约束 |
| Theta < 0 | `theta < 0` | 理论约束 |
| 短期 Theta 更负 | `theta_short < theta_long` | 理论方向 |

---

### 3.2 test_svi_surface.py — SVI 曲面切片

**测试目的**：用 SVI 解析公式手算验证引擎的数学输出。

**测试组成**：`TestSVISliceCore`（5 个测试）。

**输入数据**：

| Fixture | SVI 参数 | 用途 |
|------|------|------|
| `sample_slice` | a=0.0025, b=0.002, ρ=0.0, σ=0.012, τ=30/365, F=100 | 平坦 smile |
| `skewed_slice` | 同上 ρ=-0.7 | 偏斜 smile |

**输出结果**：`SVISlice.atm_vol()`、`SVISlice.vol(k)`、`SVISlice.total_variance(ks)`

**通过标准**：

| 验证项 | 标准 | 精度来源 |
|------|------|------|
| ATM IV 恒等式 | 手算 √(w(0)/τ) vs atm_vol() < 1e-12 | 解析公式，float64 舍入 |
| ρ=0 对称性 | vol(k)=vol(-k) < 1e-12 | 解析恒等式 |
| ρ<0 偏斜方向 | vol(-k) > vol(+k) | 理论方向 |
| 总方差 > 0 | w(k)>0 ∀k∈[-2,2] | 理论约束 |
| 非法参数拒绝 | b<0/ρ>1/σ≤0/τ≤0 → ValueError | 参数定义域 |

---

### 3.3 test_iv_analysis.py — IV 分析引擎

**测试目的**：验证 6 个 IV 分析指标的正常路径和边界情况。

**测试组成**：10 个测试类（41 个测试）。

| 测试类 | 数量 | 对应指标 |
|------|------|------|
| `TestInit` | 3 | 引擎初始化、update_surface、历史只读 |
| `Test30DATMIV` | 5 | 指标① 30D ATM IV |
| `TestIVRank` | 3 | 指标② IV Rank / Percentile |
| `TestATMTermStructure` | 3 | 指标③ ATM Term Structure |
| `TestSmileSkew` | 5 | 指标④ Smile / Skew |
| `TestIVvsRV` | 2 | 指标⑤ IV vs Realized Vol |
| `TestVolCone` | 3 | 指标⑥ Volatility Cone |
| `TestAnalyzeUnified` | 4 | 全指标联测 |
| `TestEdgeCases` | 4 | 边界：空数据、单切片、曲面切换、NaN 拒绝 |
| `TestHardMath` | 7 | 手算验证（Rank/Pct/Zscore/RV/Cone）+ 交叉验证 |

**输入数据**：

| Fixture | 内容 | 用途 |
|------|------|------|
| `sample_surface` | 3 个到期日 SVI 曲面，ρ=0 | 指标 1/2/3/5/6 |
| `skewed_surface` | 同上 ρ=-0.7 | 指标 4 偏斜方向 |
| `sample_log_returns` | numpy 随机 100 天对数收益率 | 指标 5/6 |
| `as_of` | datetime(2027, 6, 1) | 确保所有到期日 > QuantLib today |

**输出结果**：`IVAnalysisSnapshot`（frozen dataclass）

**通过标准**：

| 验证项 | 标准 | 精度来源 |
|------|------|------|
| 30D ATM IV > 0 | `> 0`，且在 [0.001, 5.0] | 理论约束 |
| IV Rank 范围 | 冷启动 → None，≥5 点 → [0, 100] | 定义域 |
| 全等历史退化 | Rank=50, Pct=50, Z=0 | 数学恒等式（σ=0） |
| 手算 Rank | 与引擎偏差 < 1e-10 | 算术恒等式 |
| Term Structure | 8 个期限全返回，每个 > 0 | 固定规格 |
| RR25 偏斜方向 | ρ=0 → ≈0, ρ=-0.7 → <0 | 理论方向 |
| Smile 曲线 | 100 采样点，log_moneyness 覆盖负到正 | 固定规格 |
| IV vs RV | 无数据 → None，有数据 → 5 窗口 | 固定规格 |
| Vol Cone | 无数据 → None，有数据 → 6 horizon | 固定规格 |
| 分位单调 | 10% ≤ 25% ≤ 50% ≤ 75% ≤ 90% | 定义约束 |
| 不可变性 | 修改 frozen dataclass → 抛异常 | 设计约束 |

---

### 3.4 test_greeks_snapshot.py — 数值差分 Greeks

**测试目的**：用 bump-and-reprice 独立验证解析 Greeks，两条独立路径结果应一致。

**测试组成**：`TestNumericalGreeks`（5 个测试）。

**输入数据**：`basic_call` + `basic_market`（与 test_black76 共用 fixture）

**输出结果**：解析 `GreeksSnapshot` vs `numerical.py` 函数返回值

**通过标准**：

| 验证项 | 标准 | 精度来源 |
|------|------|------|
| Delta 一致性 | 解析 vs 数值 < 0.001 | 中心差分 O(h²) |
| Gamma 一致性 | 解析 vs 数值 < 0.005 | 中心差分 O(h²)，Gamma 波动较大 |
| Vega 一致性 | 解析 vs 数值 < 0.001 | 中心差分 O(h²) |
| Theta 一致性 | 解析 vs 数值 < 0.001 | 向后差分 O(h)，步长放大误差 |
| 深度价外 | Delta/Gamma/Vega < 0.01 | 理论方向 |

---

### 3.5 test_model_router.py — 集成测试（占位）

当前为空文件，待实现。

---

## 4. 测试策略

| 策略 | 说明 |
|------|------|
| **合成数据优先** | 全部用合成 fixture，不依赖 parquet，CI 可跑 |
| **硬数学恒等式** | PCP、SVI w(k) 公式、ρ=0 对称性、全等历史退化 |
| **边界全覆盖** | 冷启动、空数据、单切片、全等历史、NaN |
| **独立路径交叉验证** | 数值差分 vs 解析 Greeks，手算 vs 引擎 |
| **不可变性** | frozen dataclass 修改抛异常 |

---

## 5. 精度依据

### 解析恒等式 → 1e-12 / 1e-10

Put-Call 平价、SVI 公式等都是精确数学表达式，误差只来自 float64 舍入（≈1e-16）。1e-12 留 4 个数量级安全余量。IV 分析的手算恒等式用 1e-10，因为涉及更多步浮点运算累积。

### 数值差分 → 0.005 / 0.001

中心差分理论误差 O(h²)≈1e-8（h=0.0001），但 QuantLib 内部定价有额外浮点累积误差。Delta、Vega、Theta 允许到 0.001。Gamma 是二阶导数，数值差分对曲率敏感，放宽到 0.005。Theta 用向后差分（O(h)），步长放大误差。

### 理论边界 → 无容差

Delta ∈ (0,1)、Gamma>0、Vega>0、w(k)>0 违反即致命 bug，严格 assert。

### 深度价外 → 0.01

"接近零"的判断阈值，和数值差分的"两个值是否一致"不同。深度价外时期权价值极低，Greeks 应趋近于 0，0.01 是合理的零值近似范围。

---

## 6. 运行方式

```bash
cd OptionBackend/layer3/pricing-engine-l3-1.3

# 全部测试
poetry run pytest tests/unit/ -v

# 单个文件
poetry run pytest tests/unit/test_black76.py -v
```

---

## 7. 未来应加测试

### 7.1 集成测试

| 测试 | 说明 | 优先级 |
|------|------|--------|
| 真实数据端到端 | 用真实市场数据跑完整引擎链路：期权链提取 → SVI 校准 → Black-76 定价 → Greeks → IV 分析 | **必做** |

### 7.2 单元测试补缺

| 源码模块 | 优先级 | 说明 |
|------|------|------|
| `data/options_chain.py`（期权链提取） | **高** | 数据入口，提取错了后面全盘皆错 |
| `data/forward_calculator.py`（远期计算） | **高** | F 算错了整个定价基准就错了 |
| `models/svi.py`（SVIVolSurface 曲面插值） | **高** | PCHIP 插值/forward_at/vol_grid 出 bug 直接波及 IV 分析 |
| `fitting/`（SVI 校准 + Jackel IV 提取） | 中 | 需真实数据才有意义，合成数据测不出校准质量 |
| `fitting/surfacefix.py`（无套利修复） | 中 | 验证修复后套利违例数量减少 |
| `data/parquet_reader.py` | 低 | `pd.read_parquet()` 的薄封装，几行代码 |
| `data/rate_provider.py` | 低 | 返回固定值，逻辑极简 |
