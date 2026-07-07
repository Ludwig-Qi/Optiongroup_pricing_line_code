# Data Prepare

## 1. 文档目的

本文档说明当前工业化后的 `OptionBackend` 数据准备与清洗流程，覆盖以下代码范围：

- `OptionBackend/pipeline`
- `OptionBackend/layer1/raw_data_fetch`
- `OptionBackend/layer1/data_cleaning`
- `OptionBackend/layer2/data_clean_merge`

重点说明：

- 数据清洗全流程
- 每个阶段的输入、输出和职责
- 每个 Python 文件的具体功能
- `layer1`、`layer2` 与共享 `pipeline` 层的关系

## 2. 总体架构

这套工业化实现可以理解为三层：

1. `pipeline/`：共享基础设施层
2. `layer1/`：原始数据获取与清洗层
3. `layer2/`：定义快照与日级合并层

其中：

- `pipeline/` 不直接产出业务表，而是给 `layer1` 和 `layer2` 提供统一的路径配置、品种配置、过滤逻辑、内存治理和质量检查能力。
- `layer1` 负责把原始 DBN 数据整理成日级清洗数据。
- `layer2` 负责把清洗后的分钟市场数据和 definition 快照合并成研究可直接使用的日表。

## 3. 数据流流程图

```mermaid
flowchart TD
    A[source_root<br/>Databento 原始下载目录] --> B[raw sync<br/>增量复制 .dbn.zst 到 raw_root]
    B --> C[decode<br/>按 leaf/schema/date 解码为 daily parquet]
    C --> D[gold filter<br/>按 definition 过滤目标 instrument universe]
    D --> E[tbbo aggregate<br/>tick TBBO 聚合成 1 分钟]
    D --> F[minute align<br/>OHLCV/TBBO 统一分钟网格]
    E --> F
    D --> G[definition snapshots<br/>构建截至某日的累计最新 definition]
    F --> H[daily merge<br/>市场分钟表 + definition snapshot]
    G --> H
    H --> I[merged 日级研究表]
```

## 4. 目录与产物关系

### 4.1 共享路径配置

默认路径由 `OptionBackend/pipeline/config.py` 统一定义：

- `source_root`: `/srv/quant/research/options/data/tmp/databento`
- `raw_root`: `/srv/quant/shared_data/options/raw_data`
- `decoded_root`: `/srv/quant/shared_data/options/decoded_data`
- `daily_root`: `/srv/quant/shared_data/options/decoded_data/daily`
- `cleaned_root`: `/srv/quant/shared_data/options/cleaned_data`
- `merged_root`: `/srv/quant/shared_data/options/merged`
- `definition_root`: `/srv/quant/shared_data/options/merged/definitions`

### 4.2 主要数据阶段

1. 原始下载数据放在 `source_root`
2. `raw sync` 把新增或更新的 `.dbn.zst` 同步到 `raw_root`
3. `decode` 把 `raw_root` 中的 DBN 解码到 `daily_root`
4. `gold filter` 把 definition 和市场数据过滤后写到 `cleaned_root`
5. `tbbo aggregate` 在 `cleaned_root` 中生成 `tbbo_1m`
6. `minute align` 在 `cleaned_root` 中生成 `ohlcv_1m_aligned`、`tbbo_1m_aligned`
7. `layer2` 在 `definition_root` 中生成 definition 长表和 latest snapshot，并在 `merged_root/{leaf}` 中生成日级 merged 表

## 5. Stage 1: Raw Data Fetch

### 5.1 功能概述

Stage 1 负责从 Databento 拉取原始历史数据，并以批量 job 的方式落盘。

这一层输出的是原始 DBN 文件，不做业务清洗，只做：

- schema 组织
- futures / options universe 计算
- 批量下载
- checkpoint 去重
- retry 和错误恢复

### 5.2 文件说明

#### `layer1/raw_data_fetch/__init__.py`

包初始化文件，用于把当前目录作为 Python package 使用。

#### `layer1/raw_data_fetch/config.py`

定义 `FetchConfig`，负责 Stage 1 下载配置，包括：

- 时间区间
- API key
- 输出目录
- Databento dataset / product
- option universe 过滤参数
- chunk size、pending jobs 等运行参数

这是 Stage 1 的配置入口。

#### `layer1/raw_data_fetch/batch_downloader.py`

定义 `DatabentoBatchDownloader`，负责完整下载流程：

- 初始化 Databento client
- 获取 futures parent symbol
- 扫描 definition 以构造 option universe
- 按 schema 提交 batch job
- 等待 job 完成
- 下载 DBN 文件
- 使用 checkpoint 跳过已完成 chunk
- 对 429 / 5xx 做 retry

这是 Stage 1 的主执行文件。

## 6. Stage 2: Layer1 Data Cleaning

### 6.1 功能概述

Stage 2 是工业化后的核心清洗层，流程顺序如下：

1. `raw sync`
2. `decode`
3. `gold filter`
4. `tbbo aggregate`
5. `minute align`

这里的关键设计是：

- 以文件级增量同步驱动后续增量重算
- gold filter 前移到 TBBO 聚合和对齐之前
- 清洗过程受品种配置、内存预算和质量检查约束

### 6.2 Stage 2 主流程

主入口是 `layer1/data_cleaning/pipeline.py` 中的 `DataCleaningPipeline`。

执行逻辑：

1. `IncrementalRawSync.compare()` 找出新增/更新的原始文件
2. `IncrementalRawSync.apply()` 把这些文件复制到 `raw_root`
3. 根据同步结果构造 `impacted_group_keys` 和 `impacted_dates`
4. `DailyDecoder.build_daily_decoded_tree()` 只解码受影响分组
5. `GoldDefinitionFilter.build_cleaned_data()` 过滤 definition 和市场数据
6. `TbboMinuteAggregator.build_cleaned_data()` 聚合 TBBO 到 1 分钟
7. `MinuteDataAligner.build_aligned_data()` 生成统一分钟网格
8. `MemoryMonitor` 检查 Stage 2 内存预算

### 6.3 文件说明

#### `layer1/data_cleaning/__init__.py`

包初始化文件，用于导入当前目录下的清洗模块。

#### `layer1/data_cleaning/pipeline.py`

Stage 2 编排入口，定义 `DataCleaningPipeline`。

职责：

- 串联 sync、decode、filter、aggregate、align
- 将同步结果转换为受影响日期和分组
- 控制覆盖模式和增量模式
- 支持 `direct_aggregate_tbbo` 特殊路径
- 统一输出各步骤的 summary DataFrame

#### `layer1/data_cleaning/raw_sync.py`

定义 `IncrementalRawSync` 和 `SyncCandidate`。

职责：

- 扫描 `source_root` 中的 `.dbn.zst`
- 对比 `raw_root` 中同路径文件是否存在或是否发生变化
- 只复制新增或更新的文件
- 返回 `sync_summary` 作为后续增量处理依据

注意：

- 这一步只做文件级增量同步，不做内容级数据清洗。

#### `layer1/data_cleaning/daily_decode.py`

定义 `DailyDecoder`，负责从原始 DBN 文件生成日级 parquet。

职责：

- 解析原始路径结构中的 `schema / dataset / leaf / job / date`
- 按 `(leaf_name, schema, file_date)` 组织 daily groups
- 把原始 DBN 解码成 DataFrame
- 增加 `source_file`、`source_job_id`、`source_schema`、`file_date` 等来源字段
- 写入 `daily_root/{leaf}/{schema}/{date}.parquet`
- 支持 streaming decode 和 direct TBBO aggregate 路径
- 结合 dtype 降级、内存释放和质量检查

这是 Stage 2 中从原始文件走向结构化日表的核心转换器。

#### `layer1/data_cleaning/tbbo_aggregate.py`

定义 `TbboMinuteAggregator`，负责把 TBBO tick 数据聚合成 1 分钟表。

职责：

- 读取 TBBO 输入数据
- 优先使用 gold filter 后的 cleaned TBBO；必要时回退到 decoded daily TBBO
- 计算每分钟的 bid/ask、mid、spread、成交统计和 aggressor count
- 输出到 `cleaned_root/{leaf}/tbbo_1m/{date}.parquet`

这一层把 tick 级别 TBBO 压缩为分钟级市场特征。

#### `layer1/data_cleaning/minute_align.py`

定义 `MinuteDataAligner`，负责把 OHLCV 和 TBBO 对齐到统一分钟网格。

职责：

- 读取 `ohlcv-1m` 和 `tbbo_1m`
- 加载 gold filter 后 definition 中的 `instrument_id` 白名单
- 构建日级时间索引和 `instrument_id x datetime` 网格
- 对不同 schema 做统一对齐
- 支持 chunked 对齐以降低内存压力
- 输出：
  - `cleaned_root/{leaf}/ohlcv_1m_aligned/{date}.parquet`
  - `cleaned_root/{leaf}/tbbo_1m_aligned/{date}.parquet`

这一层的目标是把不同分钟表变成可直接 merge 的统一时间键结构。

## 7. 共享基础设施: pipeline

### 7.1 设计目的

`pipeline/` 放在 `layer1` 和 `layer2` 之外，是因为它承载的是跨阶段共享能力，而不是单一 stage 的业务实现。

如果把这些公共逻辑塞进 `layer1` 或 `layer2`，就会导致跨层依赖倒挂。

当前设计下的依赖方向是：

- `pipeline/` 提供共享能力
- `layer1/`、`layer2/` 调用这些共享能力

### 7.2 文件说明

#### `pipeline/__init__.py`

包初始化文件。

#### `pipeline/config.py`

定义 `PipelinePaths`，负责统一路径配置。

职责：

- 提供全链路路径定义
- 支持通过环境变量覆盖默认路径
- 暴露 `daily_root`、`definition_root` 等衍生路径
- 初始化目录并做磁盘空间检查

#### `pipeline/instrument_config.py`

定义 `InstrumentConfig`、`FilterRules` 和各类字段集合。

职责：

- 统一描述某个品种的 leaf 列表
- 定义 futures / options 的过滤规则
- 统一 definition / OHLCV / TBBO / merge 阶段的读列
- 定义对齐 chunk size、dtype map、内存预算

这是整个工业化流程的品种配置中心。

#### `pipeline/gold_filter.py`

定义 `GoldDefinitionFilter` 以及 definition / market 的过滤函数。

职责：

- 根据 `InstrumentConfig.filter_rules` 过滤 definition
- 生成 `instrument_id` 白名单
- 用白名单过滤对应市场数据
- 把过滤后的结果写入 `cleaned_root`

这是 Stage 2 和 Stage 3 共用的 universe 收敛逻辑。

#### `pipeline/memory_monitor.py`

负责内存监控和预算检查。

职责：

- 对阶段和子步骤做内存跟踪
- 在关键节点检查是否超出内存预算

#### `pipeline/memory_utils.py`

负责内存和 dtype 相关工具函数。

职责：

- dtype 降级
- parquet 子列读取
- 显式释放内存辅助逻辑

#### `pipeline/quality_checks.py`

负责统一数据质量检查。

职责：

- 对关键中间表和输出表记录质量问题
- 作为工业化运行中的质量保护层

#### `pipeline/logging_config.py`

负责日志配置。

职责：

- 统一日志输出格式和记录方式

## 8. Stage 3: Layer2 Data Clean Merge

### 8.1 功能概述

Stage 3 负责把 Stage 2 的清洗结果合并成研究使用的日级宽表。

流程顺序如下：

1. 可选重新执行 gold filter
2. 构建 definition 长表和 definition snapshots
3. 读取 aligned OHLCV / TBBO
4. 合并市场数据
5. 把市场数据与 definition snapshot 合并
6. 对 options 补充底层 futures definition 信息
7. 输出 merged 日表

### 8.2 Stage 3 主流程

主入口是 `layer2/data_clean_merge/pipeline.py` 中的 `DataMergePipeline`。

支持两种模式：

- `incremental=True`：增量快照模式，内存更友好
- `incremental=False`：批量快照模式，保留 legacy batch 行为

可选控制项包括：

- `overwrite_merge`
- `drop_na_market`
- `drop_na_definition`
- `fill_na_market`
- `fill_na_definition`

### 8.3 文件说明

#### `layer2/data_clean_merge/__init__.py`

包初始化文件。

#### `layer2/data_clean_merge/pipeline.py`

定义 `DataMergePipeline`，是 Stage 3 编排入口。

职责：

- 串联 gold filter、definition snapshot、daily merge
- 选择 incremental 或 batch 模式
- 汇总 `gold_filter_summary`、`definition_summary`、`merge_summary`
- 对 Stage 3 做内存预算控制

#### `layer2/data_clean_merge/definition_snapshots.py`

负责 definition 长表和 snapshot 构建。

包含两套实现：

- `DefinitionSnapshotBuilder`
- `IncrementalDefinitionSnapshots`

职责：

- 收集 `cleaned_root/{leaf}/definition/*.parquet`
- 生成 `*_definition_long.parquet`
- 生成“截至某个 market date 的最新 definition snapshot”
- 在 batch 模式下构造全量快照映射
- 在 incremental 模式下按时间推进滚动维护当前 snapshot

注意：

- snapshot 不是只看当天 definition
- 而是使用 `definition_date <= market_date` 的所有历史 definition 更新，按 `instrument_id` 覆盖后得到当日有效定义集

#### `layer2/data_clean_merge/data_merger.py`

定义 `DailyMergedTableBuilder`，负责最终日表合并。

职责：

- 读取对齐后的 OHLCV 和 TBBO
- 对两类市场数据做 outer join
- 可选前向填充市场价格列和 0 填充计数列
- 把市场数据与 definition snapshot 按 `instrument_id` 连接
- 对 options 根据 `underlying_id` 补充 futures definition 字段
- 生成并写出：
  - `merged_root/{leaf}/{date}.parquet`
- 在 `definition_root` 下管理：
  - `*_definition_long.parquet`
  - `*_definition_latest.parquet`

这是 Stage 3 中最终研究表产出的核心文件。

## 9. merged/definitions 文件组织

`definition_root = merged_root / "definitions"`

默认目录：

- `/srv/quant/shared_data/options/merged/definitions`

该目录下按 `leaf_name` 组织两类文件：

- `{leaf_name}_definition_long.parquet`
- `{leaf_name}_definition_latest.parquet`

例如：

- `gc_futures_definition_long.parquet`
- `gc_futures_definition_latest.parquet`
- `gc_options_definition_long.parquet`
- `gc_options_definition_latest.parquet`

含义：

- `definition_long`：所有日级 definition 文件拼接后的历史长表
- `definition_latest`：本次构建过程中最后一个非空 snapshot，对应截至当前最大 market date 的最新定义快照

注意：

- 每天的 snapshot 并不会逐日单独落盘到 `merged/definitions/`
- 每天真正用于研究的结果在 `merged_root/{leaf}/{YYYY-MM-DD}.parquet`

## 10. 工业化版本相对于原型版的关键变化

相对于早期 notebook / 脚本式流程，当前工业化版本的关键增强包括：

1. 把原始原型拆成明确的 Stage 1 / Stage 2 / Stage 3
2. 引入共享 `pipeline/` 基础设施层
3. 用 `raw sync` 驱动增量重算，而不是默认全量重跑
4. 把 gold filter 前移到 Stage 2
5. 对 TBBO 聚合和 minute align 做内存友好的实现
6. 引入 definition snapshot 的 batch / incremental 双模式
7. 引入 dtype 降级、内存预算和质量检查

这些改动让整套流程从研究型原型升级为可重复运行、可增量、可监控、可面向生产的工业化数据准备系统。

## 11. 推荐阅读顺序

如果第一次阅读这套代码，建议按下面顺序看：

1. `pipeline/config.py`
2. `pipeline/instrument_config.py`
3. `layer1/data_cleaning/pipeline.py`
4. `layer1/data_cleaning/raw_sync.py`
5. `layer1/data_cleaning/daily_decode.py`
6. `pipeline/gold_filter.py`
7. `layer1/data_cleaning/tbbo_aggregate.py`
8. `layer1/data_cleaning/minute_align.py`
9. `layer2/data_clean_merge/pipeline.py`
10. `layer2/data_clean_merge/definition_snapshots.py`
11. `layer2/data_clean_merge/data_merger.py`

按这个顺序读，最容易建立从原始文件到研究表的全链路心智模型。