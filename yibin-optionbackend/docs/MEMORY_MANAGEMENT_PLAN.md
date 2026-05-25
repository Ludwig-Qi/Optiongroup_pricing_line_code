# 期权数据处理流水线 — 内存管理方案

> 版本: v1.1 | 日期: 2026-05-23  
> 关联文档: [ENGINEERING_IMPROVEMENT_PLAN.md](./ENGINEERING_IMPROVEMENT_PLAN.md)  
> 参考实现: `engineered_output/`

---

## 目录

- [1. 目标与范围](#1-目标与范围)
- [2. 现状评估](#2-现状评估)
- [3. 内存监控模块设计](#3-内存监控模块设计)
- [4. 全链路优化策略](#4-全链路优化策略)
- [5. 与参数解耦 / 标的配置的协同](#5-与参数解耦--标的配置的协同)
- [6. 内存生命周期规范](#6-内存生命周期规范)
- [7. 预期收益](#7-预期收益)
- [8. 落地计划与验证](#8-落地计划与验证)
- [附录 A：方案修订记录](#附录-a方案修订记录)

---

## 1. 目标与范围

### 1.1 目标

| 维度 | 目标 |
|------|------|
| **可观测** | 各 Stage 运行阶段采集进程 RSS，支持日志持久化与阶段对比 |
| **可控制** | gc_options 118 交易日场景下，峰值内存从约 **2–4 GB** 降至 **&lt; 1.5 GB**（分阶段验证） |
| **可扩展** | 切换黄金/白银等标的时，列裁剪、dtype、批大小等随配置切换，无需改业务代码 |
| **可维护** | 监控数据驱动优化决策，形成「基线 → 改造 → 验证」闭环 |

### 1.2 范围

覆盖三阶段流水线：

```text
Stage 1  raw_data_fetch      → 批量下载 .dbn.zst
Stage 2  data_cleaning       → 同步 / 解码 / 筛选 / TBBO 聚合 / 分钟对齐
Stage 3  data_clean_merge    → Definition 快照 + 日级宽表合并
```

本方案**不**包含 Stage 1 下载阶段的网络与磁盘 IO 优化，仅关注 Python 进程堆内存与 RSS。

---

## 2. 现状评估

### 2.1 `engineered_output` 已实现项

| 能力 | 位置 | 说明 |
|------|------|------|
| `release_memory` 语义修正 | `pipeline/memory_utils.py` | 调用方需先 `del` 再 `gc.collect()` |
| `read_parquet_subset` | 同上 | 列裁剪读取（待优化元数据检查方式） |
| `downgrade_dtypes` | 同上 | **已定义但全链路未调用**（见 §4.4） |
| DBN 流式解码 | `daily_decode.py` | 多文件 `ParquetWriter` 逐文件追加 |
| 滚动 Definition 快照 | `definition_snapshots.py` | `IncrementalDefinitionSnapshots`，O(1×snapshot) |
| Stage 3 增量合并 | `data_merger.py` | `build_merged_tables_incremental` |
| 对齐阶段 float32 | `minute_align.py` | 内联降级，未复用 `downgrade_dtypes` |
| `CategoricalIndex` 网格 | `minute_align.py` | `build_daily_grid` 仍用全笛卡尔积 |

### 2.2 主要瓶颈（按严重程度）

| 优先级 | 瓶颈 | 位置 | 改造前峰值（估算） |
|--------|------|------|-------------------|
| P0 | Definition 快照全量驻留 | Stage 3 batch 模式 | ~873 MB（118 日 × 7.4 MB） |
| P0 | 分钟对齐笛卡尔积 | `minute_align.build_daily_grid` | 1–3 GB |
| P1 | TBBO tick 全量聚合 | `tbbo_aggregate.aggregate_to_minute` | 数百万行 × 4 份副本 |
| P1 | DBN 多文件 concat | batch 解码路径 | O(N_files × file_size) |
| P2 | Parquet 全量列读取 | 多处未传 `columns` | 基准 ×1.0 |
| **隐藏** | 增量检查全量读 Parquet | `output_has_required_columns` | 单日对齐表可达 GB 级 |

> **说明**：P0 的 Definition 快照在 `incremental=True`（默认）下已解决；batch 模式（`--no-incremental`）仍保留高风险路径。

---

## 3. 内存监控模块设计

### 3.1 设计原则

1. **生产路径零侵入**：默认仅用 RSS 采样，不启用 `tracemalloc`（避免 15–30% 追踪开销及嵌套 start/stop 冲突）。
2. **与业务解耦**：监控模块不依赖 `InstrumentConfig`；标的等信息通过 `context` 字符串传入。
3. **依赖可降级**：优先 `psutil`，不可用时回退 Linux `resource` 模块。

### 3.2 模块结构

```text
OptionBackend/pipeline/
├── memory_utils.py       # 已有：release_memory / downgrade_dtypes / read_parquet_subset
└── memory_monitor.py     # 新增
    ├── MemoryMonitor     # 进程 RSS 采样 + JSONL 持久化
    ├── track()           # 阶段级上下文管理器
    └── MemoryReport      # 单次 run 汇总（Top-N 热点）
```

### 3.3 核心 API（修订版）

```python
# pipeline/memory_monitor.py

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)


def get_rss_mb() -> float:
    """进程 RSS（MB）。psutil 不可用时回退 resource（Linux）。"""
    try:
        import psutil
        return psutil.Process().memory_info().rss / 1024**2
    except ImportError:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


@dataclass
class MemorySnapshot:
    stage: str
    phase: str
    context: str
    rss_mb: float
    rss_delta_mb: float
    timestamp: str


class MemoryMonitor:
    def __init__(self, log_dir: Path):
        self._log_dir = Path(log_dir)
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._snapshots: list[MemorySnapshot] = []
        self._global_peak_rss = 0.0
        self._stage_peaks: dict[str, float] = {}

    def sample(self, stage: str, phase: str, context: str = "") -> MemorySnapshot:
        rss = get_rss_mb()
        self._global_peak_rss = max(self._global_peak_rss, rss)
        self._stage_peaks[stage] = max(self._stage_peaks.get(stage, 0.0), rss)
        snap = MemorySnapshot(
            stage=stage,
            phase=phase,
            context=context,
            rss_mb=rss,
            rss_delta_mb=0.0,
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        self._snapshots.append(snap)
        return snap

    @contextmanager
    def track(self, stage: str, phase: str, context: str = "") -> Iterator[None]:
        rss_before = get_rss_mb()
        try:
            yield
        finally:
            rss_after = get_rss_mb()
            self._global_peak_rss = max(self._global_peak_rss, rss_after)
            self._stage_peaks[stage] = max(self._stage_peaks.get(stage, 0.0), rss_after)
            snap = MemorySnapshot(
                stage=stage,
                phase=phase,
                context=context,
                rss_mb=rss_after,
                rss_delta_mb=rss_after - rss_before,
                timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            self._snapshots.append(snap)
            logger.info(
                "内存 [%s.%s] context=%s RSS=%.1fMB delta=%+.1fMB",
                stage, phase, context, rss_after, snap.rss_delta_mb,
            )

    def flush_log(self, run_id: str) -> Path:
        path = self._log_dir / f"memory_{run_id}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            for s in self._snapshots:
                f.write(json.dumps(asdict(s), ensure_ascii=False) + "\n")
        return path

    def summary(self) -> dict:
        return {
            "global_peak_rss_mb": self._global_peak_rss,
            "stage_peaks_mb": dict(self._stage_peaks),
            "snapshot_count": len(self._snapshots),
        }


# 可选：仅 --memory-debug 时启用，全程只 start 一次
_tracemalloc_enabled = False

def enable_tracemalloc_debug() -> None:
    global _tracemalloc_enabled
    import tracemalloc
    if not _tracemalloc_enabled:
        tracemalloc.start()
        _tracemalloc_enabled = True
```

### 3.4 埋点位置

| Stage | 埋点 | 粒度 | 关注指标 |
|-------|------|------|----------|
| 2 | `DailyDecoder.decode_daily_group` | (leaf, schema, date) | RSS delta、DBN 文件数 |
| 2 | `TbboMinuteAggregator.build_cleaned_data` | 每个 date | RSS delta |
| 2 | `MinuteDataAligner.build_aligned_data` | 每个 date | grid 行数、RSS 峰值 |
| 3 | `IncrementalDefinitionSnapshots.get_snapshot_for_date` | 每个 date | snapshot 行数、是否命中缓存 |
| 3 | `DailyMergedTableBuilder.build_daily_merged_file` | 每个 date | 合并后行数 |

### 3.5 日志与 CLI

- 日志目录：`{OPTION_MERGED_ROOT}/../logs/memory/`（或通过环境变量 `OPTION_MEMORY_LOG_DIR` 覆盖）。
- `run_pipeline.py` 新增参数：
  - `--memory-log`：启用监控并写 JSONL。
  - `--memory-debug`：额外启用 tracemalloc（调试用）。
  - `--memory-budget-stage2 2048`：Stage 2 RSS 超阈值时 WARNING。

### 3.6 汇总报告示例

```text
=== Memory Report [run_id=20260523_163600] ===
Global RSS Peak:     1,420 MB
Stage Peaks:
  Stage2: 1,420 MB
  Stage3:   380 MB
Top 5 by rss_delta_mb:
  1. Stage2.MinuteAligner / gc_options/2024-03-15  +612 MB
  2. Stage2.TbboAggregator / gc_options/2024-03-15 +445 MB
  ...
Log: .../logs/memory/memory_20260523_163600.jsonl
```

---

## 4. 全链路优化策略

### 4.1 P0 — Definition 快照滚动加载（已实现）

**状态**：`IncrementalDefinitionSnapshots` + `build_merged_tables_incremental` 已在 `engineered_output` 落地。

**待补**：

- 无 definition 更新日避免重复 `reset_index().sort_values()`（结果缓存，见 §4.7）。
- 埋点记录 `consumed_files` 与 `current_snapshot_rows`。

**收益**：Stage 3 快照内存从 O(N_dates × snapshot) 降至 O(1 × snapshot)，约 **99%**（873 MB → ~7 MB）。

---

### 4.2 P0 — 分钟对齐：分批笛卡尔积（替代「稀疏网格」）

> **修订说明**：原「稀疏网格」方案用 Python `set` 存储全量 `(instrument, minute)` 键，40k×1380 ≈ 5520 万 tuple，内存约 **3.7 GB**，**劣于**当前 `from_product` + `CategoricalIndex`。已废弃该方案。

**推荐方案**：按 instrument 分批 `from_product` + `reindex`，批间 `del` + `gc.collect()`。

```python
def align_schema_frame_chunked(
    self,
    frame: pd.DataFrame,
    *,
    schema_name: str,
    all_datetimes: pd.DatetimeIndex,
    static_lookup: pd.DataFrame,
    leaf_name: str,
    file_date: str,
    chunk_size: int = 5000,
) -> pd.DataFrame:
    instruments = sorted(frame["instrument_id"].unique())
    chunks: list[pd.DataFrame] = []

    for i in range(0, len(instruments), chunk_size):
        batch = instruments[i : i + chunk_size]
        batch_grid = pd.MultiIndex.from_product(
            [pd.CategoricalIndex(batch), all_datetimes],
            names=["instrument_id", "datetime"],
        )
        batch_frame = frame[frame["instrument_id"].isin(batch)]
        aligned = self.align_schema_frame(
            batch_frame,
            schema_name=schema_name,
            grid=batch_grid,
            static_lookup=static_lookup,
            leaf_name=leaf_name,
            file_date=file_date,
        )
        chunks.append(aligned)
        del batch_grid, batch_frame, aligned
        release_memory()

    return pd.concat(chunks, ignore_index=True)
```

**配置**：`chunk_size` 写入标的配置或环境变量（如 `ALIGN_INSTRUMENT_CHUNK=5000`）。

**收益**：峰值从 O(全量 instruments × minutes) 降为 O(chunk_size × minutes)，预期 Stage 2 对齐峰值降低 **30–50%**。

---

### 4.3 P1 — 隐藏瓶颈：元数据检查替代全量读 Parquet

**问题**：`MinuteDataAligner.output_has_required_columns` 与 `TbboMinuteAggregator.should_rebuild_output` 使用 `pd.read_parquet(path)` 仅检查列名。

**改造**：

```python
import pyarrow.parquet as pq

def output_has_required_columns(output_path: Path, required: set[str]) -> bool:
    try:
        names = set(pq.read_schema(output_path).names)
    except Exception:
        return False
    return required.issubset(names)
```

**收益**：增量跳过路径不再加载数千万行，**高收益、低风险**。

---

### 4.4 P1 — 全链路启用 `downgrade_dtypes`

**问题**：`downgrade_dtypes` 已定义但**未被任何模块调用**；`minute_align` 仅内联 float32。

**改造调用点**：

| 模块 | 时机 |
|------|------|
| `daily_decode.py` | `to_parquet` 前 |
| `tbbo_aggregate.py` | `aggregate_to_minute` 返回前 |
| `minute_align.py` | 复用 `downgrade_dtypes`，删除重复 float32 逻辑 |
| `data_merger.py` | `merged.to_parquet` 前 |

**收益**：float64→float32、int 降级，内存与 Parquet 体积约降 **20–40%**。

---

### 4.5 P1 — TBBO 聚合内存控制

**问题**：`aggregate_to_minute` 中 `df.copy()` + `groupby.agg` + `pivot_table` + `merge` 约 **4×** 峰值放大。

**改造**：

1. 去掉 `working = df.copy()`，在只读场景下原地处理（调用方读后即 `del df`）。
2. `summary` 生成后立刻 `del working; release_memory()`，再算 `side_counts`。
3. 长期：将 `side_counts` 的 `pivot_table` 并入 `groupby.agg`（减少一份中间表）。

---

### 4.6 P2 — DBN 流式解码（已实现）

多 DBN 文件路径已使用 `ParquetWriter` 逐文件追加。单文件路径保持 `_decode_single`。

**待补**：解码后立即列裁剪 + `downgrade_dtypes`（见 §4.4）。

---

### 4.7 P2 — TBBO「解码直聚合」与 Gold Filter 依赖

**原方案**：DBN 解码后直接在内存聚合，跳过 tick 级 decoded parquet。

**修订说明**：当前链路为 `decode → gold filter → aggregate`。若跳过 decoded parquet，必须在解码流程中**内联** `GoldDefinitionFilter`（按 `raw_symbol` 等规则筛选），否则筛选无输入。

**推荐路径**：

```text
DBN 解码 → 内存 gold filter → 内存 aggregate_to_minute → 写 cleaned/tbbo_1m
```

- CLI 开关：`--direct-aggregate-tbbo`（默认关闭，便于 A/B）。
- 保留 decoded 路径作为 `--keep-decoded-tbbo` 调试选项。

---

### 4.8 优化 `read_parquet_subset`

**问题**：

1. `pd.read_parquet(path, columns=[])` 产生多余 IO。
2. `pruned` 为空时静默全量读取，应告警并返回空 DataFrame。

**改造**：

```python
def read_parquet_subset(path, columns=None):
    if columns is None:
        return pd.read_parquet(path)
    import pyarrow.parquet as pq
    available = set(pq.read_schema(path).names)
    pruned = [c for c in columns if c in available]
    if not pruned:
        logger.warning("No requested columns in %s; returning empty DataFrame", path)
        return pd.DataFrame()
    return pd.read_parquet(path, columns=pruned)
```

---

### 4.9 滚动快照结果缓存

```python
def get_snapshot_for_date(self, target_date: str) -> pd.DataFrame:
    ptr_before = self._file_ptr
    # ... 合并 definition 文件 ...
    if self._file_ptr == ptr_before and self._cached_result is not None:
        return self._cached_result
    result = (
        self._current_snapshot.reset_index()
        .sort_values("instrument_id")
        .reset_index(drop=True)
    )
    self._cached_result = result
    self._snapshot_rows = len(result)
    return result
```

---

## 5. 与参数解耦 / 标的配置的协同

内存相关配置应挂在**标的配置字典**上，而非写死在模块常量中：

```python
@dataclass(frozen=True)
class InstrumentConfig:
    code: str
    leaf_names: tuple[str, ...]
    filter_rules: FilterRules
    definition_fields: list[str]
    ohlcv_read_columns: list[str]
    tbbo_read_columns: list[str]
    dtype_map: dict[str, str]          # 覆盖全局 DTYPE_DOWNGRADE_MAP
    align_chunk_size: int = 5000       # 对齐分批大小
    memory_budgets_mb: dict[str, int]    # 按 Stage 预算，见下表

INSTRUMENT_REGISTRY = {
    "gc": InstrumentConfig(
        memory_budgets_mb={"Stage1": 512, "Stage2": 2048, "Stage3": 512},
        ...
    ),
    "si": InstrumentConfig(...),
}
```

| 配置项 | 内存影响 |
|--------|----------|
| `filter_rules` | 决定 instrument 数量 → 网格与快照规模 |
| `*_read_columns` | Parquet 读取宽度 |
| `dtype_map` | 单行占用 |
| `align_chunk_size` | 对齐阶段峰值 |
| `memory_budgets_mb` | 分 Stage 告警阈值（非全局单值） |

监控模块通过 `context` 传入标的信息，例如 `context="gc_options/2024-03-15"`，**不**在 `MemoryMonitor` 构造函数中绑定 `instrument`。

---

## 6. 内存生命周期规范

### 6.1 日级批处理模板

```python
def process_one_day(leaf: str, date: str, monitor: MemoryMonitor):
    with monitor.track("Stage2", "align_date", context=f"{leaf}/{date}"):
        ohlcv = read_schema(...)
        tbbo = read_schema(...)
        aligned = align_schema_frame_chunked(...)
        downgrade_dtypes(aligned).to_parquet(output_path)

    del ohlcv, tbbo, aligned
    release_memory()
```

### 6.2 禁止事项

- 不在 `dict` 中缓存全量日期 DataFrame（batch 模式仅作 `--no-incremental` 兼容）。
- 不在 `list` 中累积多日 `frames` 后一次性 `concat`（改为流式或逐日处理）。
- 不全量 `read_parquet` 做列存在性检查。
- 生产路径不对每日循环反复 `tracemalloc.start/stop`。

### 6.3 分 Stage 内存预算（告警）

| Stage | 建议预算 (MB) | 说明 |
|-------|---------------|------|
| Stage 1 | 512 | 以下载 IO 为主 |
| Stage 2 | 2048 | 对齐 / TBBO 峰值 |
| Stage 3 | 512 | 滚动快照后峰值较低 |

超预算时记录 WARNING；是否中止由 `--memory-fail-on-budget` 控制（默认仅告警）。

---

## 7. 预期收益

| 瓶颈 | 改造前 | 改造后 | 状态 |
|------|--------|--------|------|
| Definition 快照 (S3) | ~873 MB | ~7 MB | ✅ incremental 已实现 |
| 分钟对齐 (S2) | 1–3 GB | 0.5–1.2 GB | ⏳ 分批笛卡尔积 |
| 增量检查全量读 | 隐性 GB 级 | ~0 | ⏳ pq.read_schema |
| dtype 降级 | 未生效 | −20~40% | ⏳ 全链路调用 |
| TBBO 聚合 4× 副本 | 高 | 中 | ⏳ 去 copy + 及时 del |
| DBN 多文件 concat | O(N×file) | O(1×file) | ✅ 流式已实现 |
| **综合 RSS 峰值** | **2–4 GB** | **&lt; 1.5 GB** | 监控基线后验证 |

---

## 8. 落地计划与验证

### 8.1 执行顺序

```text
Phase 1（1–2 天）— 监控 + Quick Wins
  ├── 新增 memory_monitor.py
  ├── read_parquet_subset / output_has_required_columns 改用 pq.read_schema
  ├── run_pipeline.py 增加 --memory-log
  └── 跑 gc 全量，建立 RSS 基线

Phase 2（2–3 天）— 热点优化
  ├── minute_align 分批笛卡尔积
  ├── 全链路 downgrade_dtypes
  ├── tbbo_aggregate 去 copy + 及时 release
  └── 对比 Phase 1 基线

Phase 3（1–2 天）— 配置与可选路径
  ├── instrument_config 标的字典
  ├── 快照 get_snapshot_for_date 结果缓存
  └── （可选）--direct-aggregate-tbbo + 内联 gold filter
```

### 8.2 验证方法

1. 相同数据范围、相同机器，执行 `run_pipeline.py --stage all --memory-log`。
2. 对比两次 `memory_*.jsonl` 的 `global_peak_rss_mb` 与各阶段 `rss_delta_mb`。
3. 校验 merged 输出行数、关键列与改造前一致（`DataQualityChecker`）。
4. Stage 3 默认 `incremental=True`；batch 模式仅作回归对比。

### 8.3 验收标准

- [ ] Global RSS Peak 相对基线下降 ≥ 30%。
- [ ] Stage 2 单日对齐 RSS delta 无异常尖峰（相对中位数 &lt; 3×）。
- [ ] 无因 `read_parquet_subset` 空列导致的静默全量读。
- [ ] 监控 JSONL 可复现、可对比。

---

## 附录 A：方案修订记录

| # | 类型 | 原方案问题 | 修订结论 |
|---|------|------------|----------|
| 1 | 设计 | 生产路径反复 `tracemalloc.start/stop` | 默认仅 RSS；tracemalloc 仅 `--memory-debug` |
| 2 | 设计 | 稀疏网格 Python set 更耗内存 | **废弃**；改为 instrument 分批 `from_product` |
| 3 | 遗漏 | `output_has_required_columns` 全量读 | 改用 `pq.read_schema` |
| 4 | 遗漏 | `downgrade_dtypes` 未调用 | 全链路写入前统一调用 |
| 5 | 遗漏 | TBBO `df.copy()` 4× 放大 | 去 copy + 分步 release |
| 6 | 遗漏 | `read_parquet_subset` 空读与静默全量 | `pq.read_schema` + 空列返回空 DF |
| 7 | 改进 | 监控耦合 `instrument` 字段 | 通用 `context`，配置仅影响业务层 |
| 8 | 改进 | TBBO 直聚合忽略 gold filter | 内联 filter 或保留 decoded 路径 |
| 9 | 改进 | 全局单一 `memory_budget_mb` | 按 Stage 分级预算 |
| 10 | 改进 | 快照无更新日重复构建 | `get_snapshot_for_date` 结果缓存 |

---

> **本文档为内存管理专项方案，实施时请结合 `ENGINEERING_IMPROVEMENT_PLAN.md` 与 `engineered_output` 代码同步推进。每完成一项优化后，使用 `--memory-log` 对比 RSS 峰值确认收益。**
