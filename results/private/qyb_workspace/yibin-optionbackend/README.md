# yibin-optionbackend

COMEX 期权/期货 Databento 数据处理流水线（工程化 + 内存优化版）。

覆盖三阶段：

```text
Stage 1  raw_data_fetch   → 批量下载 .dbn.zst（占位模块，需从 notebook 补齐）
Stage 2  data_cleaning    → 同步 / 解码 / 标的筛选 / TBBO 聚合 / 分钟对齐
Stage 3  data_clean_merge → Definition 滚动快照 + 日级宽表合并
```

详细设计见 [`docs/MEMORY_MANAGEMENT_PLAN.md`](docs/MEMORY_MANAGEMENT_PLAN.md)、[`docs/ENGINEERING_IMPROVEMENT_PLAN.md`](docs/ENGINEERING_IMPROVEMENT_PLAN.md)。

**远程服务器跑通**：见 [`docs/RUNBOOK_REMOTE.md`](docs/RUNBOOK_REMOTE.md)（含上传、自检、`patch_tbbo_aggregate`、Stage 2/3）。

**全量 / 增量 / 扩数据**：见 [`docs/RUNBOOK_FULL_PIPELINE.md`](docs/RUNBOOK_FULL_PIPELINE.md)（推荐日常运行方案 v2）。

**仅用远程已有 DBN（从桌面上传代码开始）**：见 [`docs/RUNBOOK_EXISTING_DATA_ONLY.md`](docs/RUNBOOK_EXISTING_DATA_ONLY.md)。

## 安装

```bash
cd yibin-optionbackend
pip install -e .
```

### 本地/CI 快速验收（无 Databento 原始文件时）

```bash
source scripts/setup_env.sh          # 设置 OPTION_* 路径（可改 OPTION_DATA_BASE）
python scripts/bootstrap_fixtures.py # 写入 decoded 样例（2026-05-01）
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --target-dates 2026-05-01 --memory-log
python scripts/stage1_status.py      # 查看 Stage 1 下载就绪情况
```

依赖：`pandas`、`pyarrow`、`tqdm`、`databento`、`psutil`（内存监控）。

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `OPTION_SOURCE_ROOT` | `/srv/quant/research/options/data/tmp/databento` | Stage 1 原始下载 |
| `OPTION_RAW_ROOT` | `/srv/quant/shared_data/options/raw_data` | 同步后 raw |
| `OPTION_DECODED_ROOT` | `/srv/quant/shared_data/options/decoded_data` | 解码输出 |
| `OPTION_CLEANED_ROOT` | `/srv/quant/shared_data/options/cleaned_data` | 清洗输出 |
| `OPTION_MERGED_ROOT` | `/srv/quant/shared_data/options/merged` | 合并宽表 |
| `OPTION_MEMORY_LOG_DIR` | `{merged}/../logs/memory` | 内存 JSONL 日志 |
| `ALIGN_INSTRUMENT_CHUNK` | `5000` | 分钟对齐分批 instrument 数 |
| `DATABENTO_API_KEY` | — | Stage 1 必需（启用后） |

## 常用命令

```bash
# 仅 Stage 2（推荐验收路径）
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log

# Stage 2 + 3，指定日期
python -m OptionBackend.run_pipeline --stage 2 --stage 3 --instrument gc \
  --target-dates 2026-05-01 2026-05-02 --memory-log

# 内存调试（启用 tracemalloc，仅排查时使用）
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log --memory-debug

# TBBO 解码直聚合（单 DBN 文件组，需当日 definition 已解码）
python -m OptionBackend.run_pipeline --stage 2 --direct-aggregate-tbbo --no-keep-decoded-tbbo

# 切换标的（gc 已配置；si 为骨架，规则需业务确认）
python -m OptionBackend.run_pipeline --stage 2 --instrument si --dry-run
```

安装后也可使用入口脚本：`option-pipeline --stage 2 --instrument gc`

## 标的配置

在 [`OptionBackend/pipeline/instrument_config.py`](OptionBackend/pipeline/instrument_config.py) 中维护 `INSTRUMENT_REGISTRY`：

- **gc**：`gc_futures` / `gc_options`，筛选规则 OG+GC 前缀等
- **si**：`si_futures` / `si_options` 骨架（前缀 SO/SI，上线前需确认）

新增标的：增加 `InstrumentConfig` 并注册，无需改业务模块硬编码。

## 内存优化要点

- `MemoryMonitor`：RSS 采样 + JSONL（`--memory-log`）
- `IncrementalDefinitionSnapshots`：Stage 3 快照 O(1) 内存
- 分钟对齐：`align_schema_frame_chunked` 分批笛卡尔积
- `read_parquet_subset` / `parquet_has_columns`：列裁剪与 schema 检查
- 全链路 `downgrade_dtypes`：float32 / int 降级

## 验收建议

1. 改造前后各跑一次 `--memory-log`，对比 `logs/memory/memory_*.jsonl` 中 `global_peak_rss_mb`
2. 抽样对比 `merged/{leaf}/{date}.parquet` 行数与关键列
3. Stage 3 默认增量模式；`--no-incremental` 仅作回归对比

## 目录结构

```text
yibin-optionbackend/
├── OptionBackend/
│   ├── run_pipeline.py          # CLI 入口
│   ├── pipeline/                # 配置、筛选、内存、质量检查
│   ├── layer1/data_cleaning/    # Stage 2
│   ├── layer1/raw_data_fetch/   # Stage 1（占位）
│   └── layer2/data_clean_merge/ # Stage 3
├── docs/                        # 方案文档
├── pyproject.toml
├── requirements.txt
└── README.md
```

## Stage 1 说明

`layer1/raw_data_fetch` 当前为占位实现。生产下载请从 `OptionBackend/layer1/raw_data_fetch/datafetch_longterm_tbbo.ipynb`（原仓库）抽取逻辑，或先只运行 Stage 2/3。
