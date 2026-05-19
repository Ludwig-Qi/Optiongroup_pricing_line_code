# GC 期权分钟级 IV/Greeks 计算说明

## 1. 本次需要完成的内容（逐点）

1. 从合并长表读取分钟级 `gc_options` 和 `gc_futures` 数据。  
2. 在期权长表中做 GC 过滤，剔除混入的非目标标的。  
3. 基于 Black-76 计算：
   - `time_to_expiry_minutes`
   - `time_to_expiry_years`
   - `iv_black76`
   - `delta_black76`
   - `gamma_black76`
   - `vega_black76`（每 1% vol）
   - `theta_black76`（按日）
4. 产出到研究目录的结果路径，保留日志。  
5. 提供输入输出检查脚本，验证字段、行数和核心数值有效性。

## 2. 已完成内容（当前状态）

- 已实现主计算脚本：`compute_iv_greeks_black76.py`
- 已实现校验脚本：`check_iv_greeks_io.py`
- 已完成实跑样例：
  - 日期：`2026-01-20`
  - 输入期权行数：`3,179,680`
  - GC 过滤后行数：`1,485,120`
  - 有效 IV 行数：`683,306`
  - 输出文件：`/srv/quant/research/options/results/shared/features/black76/gc_options/2026-01-20.parquet`
- 校验结果：`CHECK PASSED`

## 3. 输入数据说明

### 3.1 输入数据类型

- `gc_options` 合并长表（分钟级）
- `gc_futures` 合并长表（分钟级）

### 3.2 输入数据地址

- 期权输入目录：`/srv/quant/shared_data/options/merged/gc_options`
- 期货输入目录：`/srv/quant/shared_data/options/merged/gc_futures`
- 每日文件格式：`{YYYY-MM-DD}.parquet`

## 4. 输出数据说明

### 4.1 输出地址

- 输出目录：`/srv/quant/research/options/results/shared/features/black76/gc_options`
- 每日输出文件：`{YYYY-MM-DD}.parquet`

### 4.2 输出新增字段

- `fut_mid_fallback`：用于定价的底层期货价格（优先 `mid_px`，再回退 `close`/`last_trade_price`/`(bid+ask)/2`）
- `option_mid_px_used`：用于反推 IV 的期权价格（优先 `mid_px`，再回退 `bid/ask` 中间价与 `last_trade_price`）
- `time_to_expiry_minutes`：分钟级剩余到期时间
- `time_to_expiry_years`：年化剩余到期时间
- `iv_black76`：Black-76 隐含波动率
- `delta_black76`、`gamma_black76`、`vega_black76`、`theta_black76`
- `rf_rate_used`：本次计算使用的无风险利率
- `model_name`：固定为 `black76`

## 5. 功能解释（实现逻辑）

1. **GC 过滤**  
   同时要求是期权行（`instrument_class in [C, P]`），并满足 GC 相关条件（如 `fut_asset == GC`、`underlying` 前缀 `GC`、`raw_symbol/asset` 前缀等）。

2. **分钟级到期时间**  
   直接使用 merged 表中的 `datetime` 与 `expiration`，按秒差换算到分钟和年化时间。

3. **底层价格匹配**  
   用 `fut_instrument_id`（回退 `underlying_id`）与 futures 表 `instrument_id` 在同一分钟 (`datetime`) 做匹配，得到 `fut_mid_fallback`。

4. **IV 计算加速**  
   用 `numba` 实现批量二分法求 IV（并行循环），减少 Python 层逐行开销。

5. **Greeks 计算**  
   对有效 IV 行使用向量化公式计算 `delta/gamma/vega/theta`。

## 6. 日志与可追溯

- 日志目录：`/srv/quant/research/options/logs/iv_greeks`
- 运行日志文件：`/srv/quant/research/options/logs/iv_greeks/compute_iv_greeks_black76.log`
  - 记录每次运行的日期、输入行数、GC 过滤后行数、有效 IV 行数和输出路径
- 每日更新日志：`/srv/quant/research/options/logs/iv_greeks/daily_updates.log`
  - 记录当天做了什么改动、跑了哪些数据、结果状态
- 实验登记（manifest）：`/srv/quant/research/options/manifests/iv_greeks/options_20260518_001.yaml`
  - 记录输入、输出、代码路径、时间和说明，便于复现与交接

## 7. 运行方式

### 7.1 计算单日

```bash
python3 /srv/quant/research/options/OptionBackend/layer2/iv_greeks/compute_iv_greeks_black76.py \
  --dates 2026-01-20
```

### 7.2 批量计算（全量日期）

```bash
python3 /srv/quant/research/options/OptionBackend/layer2/iv_greeks/compute_iv_greeks_black76.py
```

### 7.3 可调参数（示例）

```bash
python3 /srv/quant/research/options/OptionBackend/layer2/iv_greeks/compute_iv_greeks_black76.py \
  --risk-free-rate 0.03 \
  --max-iter 120 \
  --tol 1e-8
```

## 8. 输入输出检查脚本

### 8.1 检查单日

```bash
python3 /srv/quant/research/options/OptionBackend/layer2/iv_greeks/check_iv_greeks_io.py \
  --dates 2026-01-20
```

### 8.2 检查全部已产出日期

```bash
python3 /srv/quant/research/options/OptionBackend/layer2/iv_greeks/check_iv_greeks_io.py
```

### 8.3 检查内容

- 输入输出文件是否存在
- 输出关键字段是否齐全
- 输出行数是否合理
- 到期时间是否非负
- IV 是否在合理区间（默认检查 `>0`，并对 `>5` 给 warning）
- Greeks 与 IV 的一致性（有效 IV 下 Greeks 覆盖率）
