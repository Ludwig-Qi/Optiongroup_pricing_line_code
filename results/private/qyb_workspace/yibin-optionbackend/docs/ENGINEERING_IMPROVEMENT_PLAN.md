# 期权数据处理流水线 — 工程化改进方案

> 版本: v1.0 | 日期: 2026-05-22
>
> 目标: 将池鱼前期实现的研究版数据抓取与清洗流程（Layer 1 / Layer 2）进行系统性工程化改造，
> 重点解决 Notebook 残留逻辑、内存瓶颈、可维护性与可观测性问题。

---

## 目录

- [1. 三阶段数据处理流程全景](#1-三阶段数据处理流程全景)
  - [1.1 Stage 1: rawdatafetch — 原始数据获取](#11-stage-1-raw_data_fetch--原始数据获取)
  - [1.2 Stage 2: datacleaning — 数据清洗](#12-stage-2-data_cleaning--数据清洗)
  - [1.3 Stage 3: datacleanmerge — 数据合并](#13-stage-3-data_clean_merge--数据合并)
  - [1.4 数据流架构图](#14-数据流架构图)
  - [1.5 目录与产物映射](#15-目录与产物映射)
- [2. 现有问题诊断](#2-现有问题诊断)
  - [2.1 Notebook 残留问题](#21-notebook-残留问题)
  - [2.2 内存瓶颈分析](#22-内存瓶颈分析)
  - [2.3 工程化缺陷](#23-工程化缺陷)
- [3. 工程化改造方案](#3-工程化改造方案)
  - [3.1 代码重构: Notebook → OOP 模块](#31-代码重构-notebook--oop-模块)
  - [3.2 内存优化策略（核心）](#32-内存优化策略核心)
  - [3.3 日志与可观测性](#33-日志与可观测性)
  - [3.4 数据质量校验](#34-数据质量校验)
  - [3.5 CLI 统一入口增强](#35-cli-统一入口增强)
- [4. 改造优先级与执行计划](#4-改造优先级与执行计划)
- [5. 改造后目标架构](#5-改造后目标架构)

---

## 1. 三阶段数据处理流程全景

当前流水线覆盖 **COMEX 黄金（GC）期货与期权** 的 Databento 历史行情数据处理，分为严格有序的三阶段:

```text
Stage 1  raw_data_fetch      Databento Batch API 批量下载 (.dbn.zst)
   │
   ▼
Stage 2  data_cleaning       增量同步 / DBN 解码 / 黄金筛选 / TBBO 聚合 / 分钟对齐
   │
   ▼
Stage 3  data_clean_merge    Definition 快照构建 + 分钟行情合并 → merged 研究宽表
```

### 1.1 Stage 1: raw_data_fetch — 原始数据获取

**代码位置**: `layer1/raw_data_fetch/`


| 模块                     | 类/函数                       | 职责                                                                    |
| ---------------------- | -------------------------- | --------------------------------------------------------------------- |
| `config.py`            | `FetchConfig`              | 配置: API Key（环境变量）、日期范围、schema、strike/DTE 过滤、并发参数                      |
| `universe_resolver.py` | `OptionUniverseResolver`   | 按月扫描 Databento `definition` schema，解析 GC 期权 universe（~4万+ instrument） |
| `batch_downloader.py`  | `DatabentoBatchDownloader` | 分块提交 batch job（<=2000 symbols/块），轮询等待、下载、断点续跑                         |
| `checkpoint_utils.py`  | `build_checkpoint_dir` 等   | 生成 `_checkpoints/*.done.json`，支持恢复已完成的下载                              |
| `retry_utils.py`       | `call_with_retry`          | Databento API 调用重试（指数退避、429/5xx 识别、422 no-data 跳过）                    |
| `main.py`              | CLI 入口                     | `--start`, `--end`, `--schema`, `--skip-futures`, `--skip-options`    |


**输出产物**:

```
{OPTION_SOURCE_ROOT}/{schema}/glbx_mdp3/gc_futures/{job_id}/*.dbn.zst
{OPTION_SOURCE_ROOT}/{schema}/glbx_mdp3/gc_options/{job_id}/*.dbn.zst
```

**对应 Notebook**: `datafetch_longterm_tbbo.ipynb` — 已基本迁移到 `.py`，但 Notebook 中**硬编码了 Databento API Key**。

### 1.2 Stage 2: data_cleaning — 数据清洗

**代码位置**: `layer1/data_cleaning/`

Stage 2 内部包含 5 个**严格顺序**的子步骤:

```text
IncrementalRawSync → DailyDecoder → GoldDefinitionFilter → TbboMinuteAggregator → MinuteDataAligner
```


| 步骤         | 模块                                                 | 输入                                                      | 输出                                                  | 关键操作                                                       |
| ---------- | -------------------------------------------------- | ------------------------------------------------------- | --------------------------------------------------- | ---------------------------------------------------------- |
| 1. 增量同步    | `raw_sync.py` / `IncrementalRawSync`               | `SOURCE_ROOT/*.dbn.zst`                                 | `RAW_ROOT/*.dbn.zst`                                | `shutil.copy2`，比较 size+mtime                               |
| 2. DBN 解码  | `daily_decode.py` / `DailyDecoder`                 | `RAW_ROOT/{schema}/{dataset}/{leaf}/{job_id}/*.dbn.zst` | `decoded_data/daily/{leaf}/{schema}/{date}.parquet` | `databento.read_dbn().to_df()`，同组 concat                   |
| 3. 黄金筛选    | `pipeline/gold_filter.py` / `GoldDefinitionFilter` | `decoded_data/daily/{leaf}/definition/*.parquet`        | `cleaned_data/{leaf}/definition                     | ohlcv-1m                                                   |
| 4. TBBO 聚合 | `tbbo_aggregate.py` / `TbboMinuteAggregator`       | `decoded_data/daily/{leaf}/tbbo/{date}.parquet`         | `cleaned_data/{leaf}/tbbo_1m/{date}.parquet`        | tick→1min groupby(`instrument_id`+`floor(ts_event,'min')`) |
| 5. 分钟对齐    | `minute_align.py` / `MinuteDataAligner`            | `cleaned_data/{leaf}/ohlcv-1m/` + `tbbo_1m/`            | `ohlcv_1m_aligned/` + `tbbo_1m_aligned/`            | instrument×minute 笛卡尔积网格 + ffill/zero 填充                   |


**增量逻辑**: `pipeline.py` 中的 `DataCleaningPipeline.run()` 根据 sync 结果解析受影响的 `(leaf, schema, date)` 组，仅对变动数据重跑 decode→filter→aggregate→align。

**对应 Notebook**: `data_decode.ipynb`（~500KB，含全部内联实现）

### 1.3 Stage 3: data_clean_merge — 数据合并

**代码位置**: `layer2/data_clean_merge/`


| 步骤               | 模块                                                      | 输入                                                       | 输出                                                                                    |
| ---------------- | ------------------------------------------------------- | -------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| 1. Definition 快照 | `definition_snapshots.py` / `DefinitionSnapshotBuilder` | `cleaned_data/{leaf}/definition/*.parquet`               | `merged/definitions/{leaf}_definition_long.parquet` + 内存中 `dict[date_str, DataFrame]` |
| 2. 日级合并          | `data_merger.py` / `DailyMergedTableBuilder`            | `ohlcv_1m_aligned/` + `tbbo_1m_aligned/` + definition 快照 | `merged/{leaf}/{YYYY-MM-DD}.parquet`                                                  |


**合并逻辑**:

- OHLCV + TBBO: `outer join` on `(instrument_id, datetime)`
- 合并后 `left join` 当日 definition 快照（on `instrument_id`）
- `gc_options` 额外通过 `underlying_id` 关联 `gc_futures` 的定义字段（`fut_symbol`, `fut_expiration` 等）

**编排流程** (`pipeline.py` / `DataMergePipeline.run()`):

```python
# 当前实现 — 全量构建快照后再逐日 merge
for leaf_name in leaf_names:
    long_table = snapshot_builder.collect_definition_long_table(leaf_name)
    snapshots, summary = snapshot_builder.build_definition_snapshots(long_table, market_dates)
    definition_snapshot_tables[leaf_name] = snapshots  # 全部日期快照常驻内存
    del long_table

merge_summary = merger.build_merged_tables(definition_snapshot_tables)
```

**对应 Notebook**: `data_merge copy.ipynb`

### 1.4 数据流架构图

```mermaid
flowchart TB
  subgraph stage1 ["Stage 1: raw_data_fetch"]
    S1A["OptionUniverseResolver<br/>按月扫描 definition schema<br/>解析 ~4万+ instrument"] --> S1B["DatabentoBatchDownloader<br/>分块 batch 下载<br/>max_pending_jobs=4"]
  end

  subgraph stage2 ["Stage 2: data_cleaning"]
    S2A["IncrementalRawSync<br/>增量 copy2<br/>比较 size+mtime"] --> S2B["DailyDecoder<br/>DBN 解码 → 按日 Parquet<br/>同组多 DBN concat"]
    S2B --> S2C["GoldDefinitionFilter<br/>黄金标的筛选<br/>OG/GC 规则"]
    S2B --> S2D["TbboMinuteAggregator<br/>tick TBBO → 1min OHLC<br/>groupby + pivot"]
    S2C --> S2E["MinuteDataAligner<br/>instrument × minute 网格<br/>ffill + zero 填充"]
    S2D --> S2E
  end

  subgraph stage3 ["Stage 3: data_clean_merge"]
    S3A["DefinitionSnapshotBuilder<br/>累计长表 + 按日快照<br/>gc_options 400万+ 行"] --> S3C["DailyMergedTableBuilder<br/>OHLCV + TBBO outer join<br/>+ definition left join"]
    S3B["GoldDefinitionFilter<br/>可选补跑"] --> S3C
  end

  subgraph output ["研究产物"]
    OUT1["merged/gc_futures/{date}.parquet"]
    OUT2["merged/gc_options/{date}.parquet"]
  end

  S1B -->|"*.dbn.zst 压缩 DBN"| S2A
  S2E -->|"cleaned_data/{leaf}/definition/"| S3A
  S2E -->|"ohlcv_1m_aligned + tbbo_1m_aligned"| S3C
  S3C --> OUT1
  S3C --> OUT2
```



### 1.5 目录与产物映射

```text
options/
├── data/tmp/databento/           # Stage 1 输出: 原始 .dbn.zst + checkpoint JSON
│   └── {schema}/glbx_mdp3/{gc_futures|gc_options}/{job_id}/
├── raw_data/                     # Stage 2.1 同步归档
│   └── {schema}/glbx_mdp3/{leaf}/{job_id}/*.dbn.zst
├── decoded_data/daily/           # Stage 2.2 解码
│   └── {leaf}/{schema}/{YYYY-MM-DD}.parquet + .sources.json
├── cleaned_data/                 # Stage 2.3-2.5 清洗
│   └── {leaf}/
│       ├── definition/           # 黄金筛选后的 definition
│       ├── ohlcv-1m/             # 黄金筛选后的 ohlcv
│       ├── tbbo/                 # 黄金筛选后的 tbbo
│       ├── tbbo_1m/              # TBBO 聚合为 1 分钟
│       ├── ohlcv_1m_aligned/     # 分钟对齐后
│       └── tbbo_1m_aligned/      # 分钟对齐后
└── merged/                       # Stage 3 输出: 研究用宽表
    ├── gc_futures/{date}.parquet
    ├── gc_options/{date}.parquet
    └── definitions/
        ├── {leaf}_definition_long.parquet
        └── {leaf}_definition_latest.parquet
```

---

## 2. 现有问题诊断

### 2.1 Notebook 残留问题


| 严重程度  | 问题                              | 涉及文件                                                                   | 影响                             |
| ----- | ------------------------------- | ---------------------------------------------------------------------- | ------------------------------ |
| **高** | 硬编码 Databento API Key           | `datafetch_longterm_tbbo.ipynb` Cell 1                                 | 密钥泄露风险，已提交至版本控制                |
| **高** | 无 `release_memory` 调用           | `data_decode.ipynb`、`data_merge copy.ipynb`                            | 大数据量场景下 OOM                    |
| **中** | 全部逻辑内联，不复用 `.py` 模块             | 三个 Notebook 均有                                                         | 逻辑分叉，修 `.py` 不影响 Notebook，反之亦然 |
| **中** | 硬编码 Linux 路径 (`/srv/quant/...`) | 所有 Notebook                                                            | 跨平台不可移植                        |
| **低** | schema 命名不一致                    | Notebook 用 `("ohlcv-1m", "tbbo_1m")` vs `.py` 用 `("ohlcv-1m", "tbbo")` | 容易混淆                           |


### 2.2 内存瓶颈分析

按严重程度排序，以下是当前流水线中的 **5 个主要内存瓶颈**:

#### 瓶颈 1: Definition 快照全量驻留（Stage 3, 最高风险）

**位置**: `data_clean_merge/pipeline.py` 第 51-63 行

```python
definition_snapshot_tables: dict[str, dict[str, pd.DataFrame]] = {}
for leaf_name in self.paths.leaf_names:
    long_table = self.snapshot_builder.collect_definition_long_table(leaf_name)
    snapshots, summary = self.snapshot_builder.build_definition_snapshots(...)
    definition_snapshot_tables[leaf_name] = snapshots  # 全部日期的快照常驻内存!
    del long_table
```

**问题**: `build_definition_snapshots` 为每个交易日构建一份独立的 DataFrame 快照。`gc_options` 长表可达 **400 万+行**，单日快照约 **4.6 万 instrument**，118 个交易日 = **118 份 DataFrame 同时驻留内存**。

**峰值内存估算**:

- 单日快照: ~46,000 行 × 20 列 × 8 bytes ≈ 7.4 MB
- 118 日快照: 118 × 7.4 MB ≈ **873 MB**（仅 gc_options 的快照部分）
- 加上长表、市场数据等，总峰值可达 **2-4 GB**

#### 瓶颈 2: 分钟对齐笛卡尔积网格（Stage 2）

**位置**: `minute_align.py` 第 214-238 行 `build_daily_grid()`

```python
return pd.MultiIndex.from_product(
    [instrument_index, datetime_index],
    names=["instrument_id", "datetime"]
)
```

**问题**: gc_options 单日可能有 **数万个 instrument**，交易时段约 **1380 分钟**，笛卡尔积产生 **数千万行** 的 MultiIndex。后续 `reindex` 将整张 DataFrame 扩展到该网格。

**峰值内存估算**:

- 假设 40,000 instruments × 1,380 minutes = 55,200,000 行
- 20 列 × 8 bytes = ~8.8 GB（理论上限）
- 实际受交易活跃 instrument 数量约束，但仍可达 **1-3 GB**

#### 瓶颈 3: DBN 批量解码 concat（Stage 2）

**位置**: `daily_decode.py` 第 146-165 行 `decode_daily_group()`

```python
frames: list[pd.DataFrame] = []
for dbn_path in sorted(dbn_paths):
    df = db.read_dbn(dbn_path).to_df().reset_index()
    frames.append(df)
combined = pd.concat(frames, ignore_index=True)
```

**问题**: 同日同组可能有多个 job 的 DBN 文件，全部解码为 DataFrame 后再 concat。TBBO tick 数据单日可达 **数百万行**，多个 DBN 同时在内存中。

#### 瓶颈 4: TBBO 分钟聚合（Stage 2）

**位置**: `tbbo_aggregate.py` 的 `aggregate_to_minute()`

**问题**: 整日 TBBO tick 数据全量读入内存做 `groupby` + `pivot_table`，单日可达数百万行。

#### 瓶颈 5: 长表拼接（Stage 3）

**位置**: `definition_snapshots.py` 第 47-78 行 `collect_definition_long_table()`

```python
frames: list[pd.DataFrame] = []
for path in sorted(definition_dir.glob("*.parquet")):
    frame = read_parquet_subset(path)
    # ...
    frames.append(definition)
long_table = pd.concat(frames, ignore_index=True, sort=False)
```

**问题**: 110+ 个 definition parquet 逐文件读入后 concat 为一张长表（gc_options 约 400 万行）。虽然逐文件释放了原始 frame，但最终 concat 结果仍全量驻留。

### 2.3 工程化缺陷


| 缺陷                                 | 当前状态                                                                                            | 影响                                    |
| ---------------------------------- | ----------------------------------------------------------------------------------------------- | ------------------------------------- |
| CLI 参数不完整                          | `run_pipeline.py` 未暴露 `--skip-gold-filter`、`--overwrite-`*、`--target-dates`、`--run-gold-filter` | 细粒度控制需直接调用子模块                         |
| 无日志框架                              | 全链路使用 `print` 输出                                                                                | 无法按级别过滤，无时间戳，难以事后分析                   |
| 无异常重试 (Stage 2/3)                  | Stage 1 有 `call_with_retry`，Stage 2/3 任何 IO 异常直接中断                                              | 单文件失败导致全链路停止                          |
| 无数据质量校验                            | 各阶段无输出断言                                                                                        | 上游脏数据默默传播到下游                          |
| 缺少单元测试                             | 无 `tests/` 目录                                                                                   | 重构时无回归保障                              |
| `memory_utils.release_memory` 实现缺陷 | `del obj` 在函数内删除的是局部变量，不影响调用方的引用                                                                | 实际仅依赖 `gc.collect()` 生效，`del` 语句无实际作用 |


---

## 3. 工程化改造方案

### 3.1 代码重构: Notebook → OOP 模块

#### 3.1.1 清理三个 Notebook

**原则**: Notebook 仅作为"使用示例与数据探索"工具，**所有生产逻辑必须调用 `.py` 模块**。


| Notebook                        | 改造内容                                                                                                                                                                                     |
| ------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `datafetch_longterm_tbbo.ipynb` | 1. 删除硬编码 API Key，改为 `os.environ["DATABENTO_API_KEY"]` 2. 内联函数替换为 `from OptionBackend.layer1.raw_data_fetch import DatabentoBatchDownloader, FetchConfig` 3. 保留 2-3 个展示性 Cell（配置→运行→查看结果） |
| `data_decode.ipynb`             | 1. 内联同步/解码/对齐函数替换为 `from OptionBackend.layer1.data_cleaning import DataCleaningPipeline` 2. 删除 `subprocess.run(["rsync", ...])` 相关 Cell 3. 保留数据探索 Cell（读 parquet + 统计）                   |
| `data_merge copy.ipynb`         | 1. 内联合并逻辑替换为 `from OptionBackend.layer2.data_clean_merge import DataMergePipeline` 2. 修复 schema 名称 `tbbo_1m` → `tbbo` 的不一致 3. 文件重命名为 `data_merge_demo.ipynb`（去掉 `copy`）                  |


**重构后 Notebook 模板**:

```python
# Cell 1: 配置
from OptionBackend.pipeline.config import PipelinePaths
paths = PipelinePaths()
print(f"cleaned_root: {paths.cleaned_root}")
print(f"merged_root:  {paths.merged_root}")

# Cell 2: 运行流水线
from OptionBackend.layer2.data_clean_merge import DataMergePipeline
pipeline = DataMergePipeline(paths=paths)
results = pipeline.run()

# Cell 3: 查看结果
import pandas as pd
results["merge_summary"]
```

#### 3.1.2 修复 `release_memory` 实现

当前实现:

```python
def release_memory(*objects: object) -> None:
    for obj in objects:
        del obj       # 仅删除函数内的局部引用，不影响调用方
    gc.collect()
```

改造后:

```python
def release_memory(*objects: object) -> None:
    """触发垃圾回收。调用方应在调用前用 del 主动解除引用。"""
    gc.collect()
```

> **说明**: `del obj` 删除的是函数参数的局部绑定，不会影响调用方持有的引用。
> 实际释放内存需要调用方在调用 `release_memory()` 前主动 `del` 相关变量。
> 改造后简化函数语义，避免误解；同时在调用处统一添加 `del` 语句。

#### 3.1.3 `PipelinePaths` 增强

```python
@dataclass(frozen=True)
class PipelinePaths:
    # ... 现有字段 ...

    def validate(self) -> list[str]:
        """检查路径有效性和磁盘空间，返回警告列表。"""
        warnings = []
        for name, path in [
            ("source_root", self.source_root),
            ("raw_root", self.raw_root),
        ]:
            if not path.exists():
                warnings.append(f"{name} 不存在: {path}")
        # 检查输出目录磁盘空间
        import shutil
        for name, path in [("merged_root", self.merged_root)]:
            if path.exists():
                usage = shutil.disk_usage(path)
                free_gb = usage.free / (1024**3)
                if free_gb < 10:
                    warnings.append(f"{name} 磁盘剩余不足 10GB: {free_gb:.1f}GB")
        return warnings
```

### 3.2 内存优化策略（核心）

#### 策略 A: Definition 快照延迟加载（优先级 P0）

**当前问题**: `DataMergePipeline.run()` 先为所有交易日构建 definition 快照 dict，再逐日 merge。全部快照同时驻留内存。

**改造方案**: 将 `DefinitionSnapshotBuilder` 改为**迭代器/滚动模式** — 每次仅维护一份当前快照，merge 完一天释放一天。

```python
class IncrementalDefinitionSnapshots:
    """滚动式 definition 快照构建器，按日迭代，内存 O(1×snapshot_size)"""

    def __init__(self, cleaned_root: Path, leaf_name: str):
        self._definition_dir = Path(cleaned_root) / leaf_name / "definition"
        self._definition_files = sorted(self._definition_dir.glob("*.parquet"))
        self._file_ptr = 0
        self._current_snapshot = pd.DataFrame()

    def get_snapshot_for_date(self, target_date: str) -> pd.DataFrame:
        """返回截至 target_date 的最新 definition 快照。"""
        target_ts = pd.Timestamp(target_date)

        # 滚动合并 <= target_date 的所有新增 definition 文件
        while self._file_ptr < len(self._definition_files):
            file_path = self._definition_files[self._file_ptr]
            file_date = pd.Timestamp(file_path.stem)
            if file_date > target_ts:
                break

            updates = read_parquet_subset(file_path, columns=DEFINITION_FIELDS)
            updates = updates.drop_duplicates(
                subset=["instrument_id"], keep="last"
            ).set_index("instrument_id")

            if self._current_snapshot.empty:
                self._current_snapshot = updates
            else:
                self._current_snapshot = self._current_snapshot[
                    ~self._current_snapshot.index.isin(updates.index)
                ]
                self._current_snapshot = pd.concat(
                    [self._current_snapshot, updates]
                )
            self._file_ptr += 1

        return self._current_snapshot.reset_index()
```

**改造 `DataMergePipeline.run()`**:

```python
def run(self, ...):
    # 不再预构建全部快照
    for leaf_name in self.paths.leaf_names:
        snapshot_iter = IncrementalDefinitionSnapshots(
            self.paths.cleaned_root, leaf_name
        )
        market_dates = self.merger.available_market_dates(leaf_name)
        for date_text in market_dates:
            snapshot = snapshot_iter.get_snapshot_for_date(date_text)
            # 直接 merge 当日数据
            self.merger.build_daily_merged_file(leaf_name, date_text, snapshot)
            # 无需释放 snapshot — 下次调用自动覆盖
```

**预期收益**: 内存从 O(N_dates × snapshot_size) 降至 O(1 × snapshot_size)，约 **降低 60-80%**。

> **注意**: gc_options 的合并需要同日 gc_futures 的定义来补充 `fut`_* 字段。改造时需在外层同时维护两个 leaf 的滚动快照，按日协同推进。

#### 策略 B: 分钟对齐网格优化（优先级 P1）

**当前问题**: `MinuteDataAligner.build_daily_grid()` 用 `from_product` 生成全笛卡尔积。

**改造方案** (三管齐下):

**B1. 仅对有数据的 instrument 生成网格**

当前实现已经是取 ohlcv 和 tbbo 中实际出现的 instrument 并集，这部分逻辑正确。但可进一步优化: 如果某个 instrument 在 ohlcv 和 tbbo 中的 datetime 完全一致，跳过该 instrument 的网格扩展。

```python
def build_daily_grid_sparse(self, ohlcv, tbbo):
    """仅为缺失分钟的 instrument 生成补全行，避免全笛卡尔积"""
    existing_keys = set()
    for frame in (ohlcv, tbbo):
        if not frame.empty:
            keys = set(zip(frame["instrument_id"], frame["datetime"]))
            existing_keys.update(keys)

    all_instruments = set()
    all_datetimes = set()
    for frame in (ohlcv, tbbo):
        if not frame.empty:
            all_instruments.update(frame["instrument_id"].unique())
            all_datetimes.update(frame["datetime"].unique())

    full_grid = set(
        (inst, dt) for inst in all_instruments for dt in all_datetimes
    )
    missing_keys = full_grid - existing_keys

    if not missing_keys:
        return pd.MultiIndex.from_tuples(
            sorted(existing_keys), names=["instrument_id", "datetime"]
        )
    # 合并已有 + 缺失
    all_keys = sorted(existing_keys | missing_keys)
    return pd.MultiIndex.from_tuples(all_keys, names=["instrument_id", "datetime"])
```

> 当实际数据覆盖率高时（大部分 instrument 在大部分分钟有数据），此方法可显著减少 `reindex` 的扩展量。

**B2. 使用 CategoricalIndex**

```python
instrument_index = pd.CategoricalIndex(instrument_index)
datetime_index = pd.DatetimeIndex(datetime_index)
```

`CategoricalIndex` 内部用整数编码，内存占用约为原来的 1/4 ~ 1/8。

**B3. 数值列 dtype 降级**

```python
# 在 align_schema_frame 最后追加
float_cols = aligned.select_dtypes(include=["float64"]).columns
aligned[float_cols] = aligned[float_cols].astype("float32")
```

**预期收益**: 峰值内存降低 **30-50%**。

#### 策略 C: Parquet 列裁剪强化（优先级 P1）

**当前问题**: `read_parquet_subset` 的 `columns` 参数在多处调用时未传入（全量读取）。

**改造方案**: 为每个处理步骤定义所需列常量。

```python
# definition_snapshots.py
class DefinitionSnapshotBuilder:
    READ_COLUMNS = DEFINITION_FIELDS  # 已有，但 collect_definition_long_table 未传入

    def collect_definition_long_table(self, leaf_name):
        for path in sorted(definition_dir.glob("*.parquet")):
            frame = read_parquet_subset(path, columns=self.READ_COLUMNS)  # 传入列裁剪
            # ...
```

```python
# data_merger.py — read_ohlcv 和 read_tbbo 已做列裁剪（available_columns），但需进一步:
OHLCV_READ_COLUMNS = [
    "instrument_id", "ts_event", "open", "high", "low", "close", "volume",
    "symbol", "publisher_id",
]

def read_ohlcv(self, leaf_name, date_text):
    frame = read_parquet_subset(path, columns=OHLCV_READ_COLUMNS)
    # 直接使用，无需 available_columns 过滤
```

**需改造的调用点**:


| 文件                        | 函数                              | 当前                               | 改造后                            |
| ------------------------- | ------------------------------- | -------------------------------- | ------------------------------ |
| `definition_snapshots.py` | `collect_definition_long_table` | `read_parquet_subset(path)` 全量读取 | 传入 `columns=DEFINITION_FIELDS` |
| `daily_decode.py`         | `decode_daily_group`            | `db.read_dbn().to_df()` 全量列      | 解码后立即 `drop` 不需要的列             |
| `minute_align.py`         | `read_schema`                   | `read_parquet_subset(path)` 全量读取 | 按 schema 传入对应列                 |


#### 策略 D: dtype 降级（优先级 P1）

在各阶段输出 Parquet 前统一应用:

```python
DTYPE_DOWNGRADE_MAP = {
    "instrument_id": "int32",       # instrument 数量 << 2^31
    "underlying_id": "Int32",       # nullable int
    "publisher_id": "Int16",
    "volume": "int32",
    "trade_count": "int32",
    "open": "float32",
    "high": "float32",
    "low": "float32",
    "close": "float32",
    "bid_px": "float32",
    "ask_px": "float32",
    "mid_px": "float32",
    "spread_px": "float32",
    "strike_price": "float32",
    "contract_multiplier": "float32",
}

def downgrade_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    for col, dtype in DTYPE_DOWNGRADE_MAP.items():
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(dtype)
    return df
```

**预期收益**: float64→float32 全链路内存降低 **20-40%**，Parquet 文件体积同步缩小。

#### 策略 E: DBN 分批写入替代全量 concat（优先级 P2）

**当前问题**: `DailyDecoder.decode_daily_group` 将同组所有 DBN 全部 `to_df()` 后 `pd.concat`。

**改造方案**: 使用 `pyarrow.parquet.ParquetWriter` 逐文件追加写入。

```python
import pyarrow as pa
import pyarrow.parquet as pq

def decode_daily_group_streaming(self, dbn_paths, ...):
    writer = None
    row_count = 0
    for dbn_path in sorted(dbn_paths):
        df = db.read_dbn(dbn_path).to_df().reset_index()
        df["source_file"] = ...
        table = pa.Table.from_pandas(df)
        if writer is None:
            writer = pq.ParquetWriter(parquet_path, table.schema)
        writer.write_table(table)
        row_count += len(df)
        del df, table
        gc.collect()
    if writer:
        writer.close()
    return row_count
```

**注意**: 流式写入后无法做全局排序（`sort_values`）。若需排序，可改为两阶段: 先流式写入临时文件，再读取排序后覆写。

**预期收益**: 解码阶段内存从 O(N_files × file_size) 降至 O(1 × file_size)。

### 3.3 日志与可观测性

#### 3.3.1 引入 logging 替代 print

```python
# pipeline/logging_config.py
import logging
import sys

def setup_pipeline_logger(name: str = "OptionBackend", level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger
```

**使用方式** (替换所有 `print`):

```python
logger = setup_pipeline_logger(__name__)

# 替换前
print(f"starting leaf={leaf_name} schema={schema} groups={phase_total}")

# 替换后
logger.info("starting leaf=%s schema=%s groups=%d", leaf_name, schema, phase_total)
```

#### 3.3.2 内存峰值监控

```python
import tracemalloc

class MemoryTracker:
    def __enter__(self):
        tracemalloc.start()
        return self

    def __exit__(self, *args):
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        logger.info(
            "内存使用: 当前=%.1fMB 峰值=%.1fMB",
            current / 1024**2, peak / 1024**2,
        )
```

在各阶段关键点使用:

```python
with MemoryTracker():
    snapshots = snapshot_builder.build_definition_snapshots(...)
```

#### 3.3.3 耗时统计

各阶段 `run()` 方法添加 `time.perf_counter()` 计时，输出至日志:

```
2026-05-22 14:30:00 [INFO] Stage2.DailyDecoder: 完成 678 组解码, 耗时 12m34s, 峰值内存 2.1GB
2026-05-22 14:45:00 [INFO] Stage3.DefinitionSnapshots: gc_options 长表 4,012,345 行, 快照 118 日, 耗时 3m22s
```

### 3.4 数据质量校验

在每个阶段的输出环节添加断言检查:

```python
class DataQualityChecker:
    @staticmethod
    def check_daily_parquet(df: pd.DataFrame, stage: str, context: str) -> list[str]:
        issues = []
        if df.empty:
            issues.append(f"[{stage}] {context}: 输出为空 DataFrame")
            return issues
        if "instrument_id" in df.columns and df["instrument_id"].isna().any():
            na_count = df["instrument_id"].isna().sum()
            issues.append(f"[{stage}] {context}: instrument_id 有 {na_count} 个 NaN")
        if "datetime" in df.columns and df["datetime"].isna().any():
            na_count = df["datetime"].isna().sum()
            issues.append(f"[{stage}] {context}: datetime 有 {na_count} 个 NaN")
        for col in ("open", "high", "low", "close"):
            if col in df.columns and (df[col].dropna() < 0).any():
                neg_count = (df[col].dropna() < 0).sum()
                issues.append(f"[{stage}] {context}: {col} 有 {neg_count} 个负值")
        return issues
```

**建议的校验点**:


| 阶段              | 校验内容                                                  |
| --------------- | ----------------------------------------------------- |
| Stage 2 — 解码后   | 行数 > 0，必需列存在                                          |
| Stage 2 — 黄金筛选后 | 筛选后 instrument_id 非空，gc_options 的 raw_symbol 均以 OG 开头 |
| Stage 2 — 对齐后   | instrument_id / datetime 无 NaN，每个 instrument 的分钟连续    |
| Stage 3 — 合并后   | 价格字段非负，instrument_id 与 definition 快照有交集               |


### 3.5 CLI 统一入口增强

改造 `run_pipeline.py`，暴露全部控制参数:

```python
def parse_args():
    parser = argparse.ArgumentParser(description="期权数据处理流水线")
    parser.add_argument("--stage", choices=["1", "2", "3", "all"], default="all")

    # Stage 1
    parser.add_argument("--start", type=str, help="Stage 1 起始日期")
    parser.add_argument("--end", type=str, help="Stage 1 结束日期")
    parser.add_argument("--schema", default="tbbo", help="市场数据 schema")

    # Stage 2
    parser.add_argument("--sync-only", action="store_true")
    parser.add_argument("--skip-gold-filter", action="store_true")
    parser.add_argument("--overwrite-decode", action="store_true")
    parser.add_argument("--overwrite-tbbo", action="store_true")
    parser.add_argument("--overwrite-align", action="store_true")

    # Stage 3
    parser.add_argument("--run-gold-filter", action="store_true",
                        help="Stage 3 补跑黄金筛选")
    parser.add_argument("--target-dates", nargs="*",
                        help="仅处理指定日期 (YYYY-MM-DD)")

    # 通用
    parser.add_argument("--dry-run", action="store_true",
                        help="仅打印将执行的操作，不实际运行")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])

    return parser.parse_args()
```

---

## 4. 改造优先级与执行计划


| 优先级    | 任务                                                     | 预期收益                        | 工作量   | 依赖     |
| ------ | ------------------------------------------------------ | --------------------------- | ----- | ------ |
| **P0** | **策略 A: Definition 快照延迟加载**                            | Stage 3 内存降低 60-80%         | 2-3 天 | 无      |
| **P0** | **Notebook 安全清理** (删硬编码密钥、改为模块调用)                      | 消除密钥泄露风险 + 维护统一             | 1 天   | 无      |
| **P0** | **修复 `release_memory` 实现**                             | 正确释放内存                      | 0.5 天 | 无      |
| **P1** | **策略 B: 分钟对齐网格优化** (稀疏网格 + CategoricalIndex + float32) | Stage 2 峰值内存降低 30-50%       | 1-2 天 | 无      |
| **P1** | **策略 C+D: 列裁剪 + dtype 降级**                             | 全链路内存降低 20-40%，Parquet 体积缩小 | 1-2 天 | 无      |
| **P1** | **日志框架 + CLI 增强**                                      | 可观测性 + 运维体验                 | 1 天   | 无      |
| **P2** | **策略 E: DBN 流式写入**                                     | 解码阶段内存降低                    | 1 天   | 无      |
| **P2** | **数据质量校验**                                             | 数据可靠性                       | 1 天   | 日志框架   |
| **P2** | **单元测试**                                               | 回归安全                        | 2-3 天 | 所有重构完成 |


**建议的执行顺序**:

```text
Week 1:  P0 — 快照延迟加载 + Notebook 清理 + release_memory 修复
Week 2:  P1 — 网格优化 + 列裁剪/dtype + 日志/CLI
Week 3:  P2 — 流式写入 + 质量校验 + 单元测试
```

**总预估工作量**: 10-15 人天

---

## 5. 改造后目标架构

```text
OptionBackend/
├── run_pipeline.py               # 统一 CLI 入口（暴露全部参数 + dry-run）
├── pipeline/
│   ├── config.py                 # PipelinePaths + validate()
│   ├── memory_utils.py           # release_memory (修复) + downgrade_dtypes
│   ├── gold_filter.py            # GoldDefinitionFilter
│   ├── logging_config.py         # [新增] 统一日志配置
│   └── quality_checks.py         # [新增] 数据质量校验
├── layer1/
│   ├── raw_data_fetch/           # Stage 1 (无重大变化)
│   │   └── datafetch_longterm_tbbo.ipynb  # 瘦身为示例 Notebook
│   └── data_cleaning/            # Stage 2
│       ├── pipeline.py           # 增加日志 + 质量校验
│       ├── daily_decode.py       # [优化] 流式写入
│       ├── minute_align.py       # [优化] 稀疏网格 + dtype 降级
│       └── data_decode.ipynb     # 瘦身为示例 Notebook
└── layer2/
    └── data_clean_merge/         # Stage 3
        ├── pipeline.py           # [重构] 延迟加载快照
        ├── definition_snapshots.py  # [重构] IncrementalDefinitionSnapshots
        ├── data_merger.py        # [优化] 列裁剪 + dtype 降级
        └── data_merge_demo.ipynb # 瘦身为示例 Notebook（重命名）
```

**改造后内存使用对比**（以 gc_options 118 交易日为例）:


| 瓶颈                      | 改造前峰值    | 改造后峰值        | 降幅         |
| ----------------------- | -------- | ------------ | ---------- |
| Definition 快照 (Stage 3) | ~873 MB  | ~7 MB        | **99%**    |
| 分钟对齐网格 (Stage 2)        | ~1-3 GB  | ~0.5-1.5 GB  | **50%**    |
| Parquet 读取全量列           | 基准 × 1.0 | 基准 × 0.4-0.6 | **40-60%** |
| float64 → float32       | 基准 × 1.0 | 基准 × 0.5     | **50%**    |


---

> **本文档为工程化改进方案，具体实施时请结合实际数据规模和服务器资源进行验证。**
> **建议每完成一个优化策略后，使用 `tracemalloc` 对比改造前后的内存峰值，确认收益。**

