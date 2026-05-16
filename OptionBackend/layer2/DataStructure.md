# `layer2` 数据说明

这份文档主要说明 `/srv/quant/shared_data/options` 下面的数据分层、`cleaned_data` 的生成方式，以及最终 `merged` 表中 futures 和 options 字段的来源与含义。

## 1. 目录结构

下面是 `/srv/quant/shared_data/options` 的文件夹架构。这里只列文件夹，不展开具体文件；原始层里重复出现的大量 job 目录统一用 `<job_id>/` 表示。

```text
/srv/quant/shared_data/options/
├── raw_data/
│   ├── definition/
│   │   └── glbx_mdp3/
│   │       ├── gc_futures/
│   │       │   └── <job_id>/
│   │       └── gc_options/
│   │           ├── _checkpoints/
│   │           └── <job_id>/
│   ├── ohlcv-1m/
│   │   └── glbx_mdp3/
│   │       ├── gc_futures/
│   │       │   ├── _checkpoints/
│   │       │   └── <job_id>/
│   │       └── gc_options/
│   │           ├── _checkpoints/
│   │           └── <job_id>/
│   ├── tbbo/
│   │   └── glbx_mdp3/
│   │       ├── gc_futures/
│   │       │   ├── _checkpoints/
│   │       │   └── <job_id>/
│   │       └── gc_options/
│   │           ├── _checkpoints/
│   │           └── <job_id>/
│   └── statistics/
│       └── glbx_mdp3/
│           └── gc_futures/
│               └── _checkpoints/
├── decoded_data/
│   ├── definition/
│   └── daily/
│       ├── gc_futures/
│       │   ├── definition/
│       │   ├── ohlcv-1m/
│       │   └── tbbo/
│       └── gc_options/
│           ├── definition/
│           ├── ohlcv-1m/
│           └── tbbo/
├── cleaned_data/
│   ├── definition_merge_report/
│   ├── gc_futures/
│   │   ├── definition/
│   │   ├── ohlcv-1m/
│   │   └── tbbo_1m/
│   └── gc_options/
│       ├── definition/
│       ├── ohlcv-1m/
│       └── tbbo_1m/
└── merged/
    ├── definitions/
    ├── gc_futures/
    └── gc_options/
```

## 2. 各层的作用

| 层级 | 作用 | 粒度 | 说明 |
| --- | --- | --- | --- |
| `raw_data` | 保存 Databento 原始批量下载结果 | job 目录级 | 保留原始下载目录、sidecar 文件、checkpoint |
| `decoded_data/daily` | 稳定的日级解码层 | leaf/schema/date | 不再依赖 job id，而是按品种和日期组织 |
| `cleaned_data` | 下游直接使用的清洗层 | leaf/type/date | 保留 `definition`、保留 `ohlcv-1m`、把原始 `tbbo` 聚合成 `tbbo_1m` |
| `merged` | 最终研究用合并表 | leaf/date | 把分钟行情与 definition 快照合并到同一张表 |

## 3. `cleaned_data` 是怎么生成的

`cleaned_data` 是最终 `merged` 之前的最后一层标准化数据。

### 3.1 `definition`

- 来源：`decoded_data/daily/{gc_futures|gc_options}/definition/{YYYY-MM-DD}.parquet`
- 生成方式：直接复制到 `cleaned_data/{gc_futures|gc_options}/definition/`
- 含义：每个交易日一份 definition 快照

### 3.2 `ohlcv-1m`

- 来源：`decoded_data/daily/{gc_futures|gc_options}/ohlcv-1m/{YYYY-MM-DD}.parquet`
- 生成方式：直接复制到 `cleaned_data/{gc_futures|gc_options}/ohlcv-1m/`
- 含义：Databento 原生 1 分钟 OHLCV 数据，后续合并时把 `ts_event` 作为分钟时间戳

### 3.3 `tbbo_1m`

- 来源：`decoded_data/daily/{gc_futures|gc_options}/tbbo/{YYYY-MM-DD}.parquet`
- 生成方式：先把原始 `tbbo` 聚合到 1 分钟，再写到 `cleaned_data/{gc_futures|gc_options}/tbbo_1m/`
- 聚合键：`instrument_id + floor(ts_event, 'minute')`

关键聚合规则如下：

| 输出列 | 聚合方式 |
| --- | --- |
| `bid_px_close`, `ask_px_close` | 该分钟最后一笔买一/卖一报价 |
| `bid_sz_last`, `ask_sz_last` | 该分钟最后一笔买一/卖一尺寸 |
| `bid_ct_last`, `ask_ct_last` | 该分钟最后一笔买一/卖一档位数量 |
| `mid_px_close`, `spread_px_close` | 该分钟最后一个 mid/spread |
| `trade_count` | 该分钟内成交笔数 |
| `trade_price_close` | 该分钟最后一笔成交价 |
| `trade_size_sum` | 该分钟成交量合计 |
| `trade_notional_sum` | 该分钟成交额合计 |

注意：原始 `tbbo` 不再复制到 `cleaned_data`，这里只保留 `tbbo_1m`。

## 4. 最终 `merged` 表的合并逻辑

最终输出文件位置：

- `/srv/quant/shared_data/options/merged/gc_futures/{YYYY-MM-DD}.parquet`
- `/srv/quant/shared_data/options/merged/gc_options/{YYYY-MM-DD}.parquet`

### 4.1 三个合并源

| 数据源 | 输入路径 | 时间粒度 | 在合并中的用途 |
| --- | --- | --- | --- |
| `ohlcv-1m` | `cleaned_data/{leaf}/ohlcv-1m/` | 1 分钟 | 将 `ts_event` 重命名成 `datetime`，提供 `open/high/low/close/volume` |
| `tbbo_1m` | `cleaned_data/{leaf}/tbbo_1m/` | 1 分钟 | 将 `ts_minute` 重命名成 `datetime`，提供 bid/ask/size/spread/trade 汇总列 |
| `definition` | `cleaned_data/{leaf}/definition/` | 按日更新 | 先拼成长表，再为每个交易日构造“截至当日最新”的 definition 快照 |

### 4.2 合并步骤

1. 把所有日级 `definition` 文件拼成一张长表。
2. 对每个交易日，构造一张“截至当日最新 definition”的快照表。
3. 如果是 `gc_options`，再用 `underlying_id -> gc_futures.instrument_id` 把底层期货 definition 补进去。
4. 把 `ohlcv-1m` 和 `tbbo_1m` 按 `instrument_id + datetime` 做 `outer join`。
5. 再把当天的 definition 快照按 `instrument_id` 左连接进去。
6. 每个 leaf、每个交易日写出一份 merged parquet。

## 5. Futures 最终表字段说明

当前 futures merged 文件包含以下列。

| 字段 | 来源 | 含义 |
| --- | --- | --- |
| `datetime` | `ohlcv-1m.ts_event` 或 `tbbo_1m.ts_minute` | 最终行的分钟时间键 |
| `file_date` | merge 过程生成 | 输出文件所属交易日 |
| `leaf_name` | merge 过程生成 | 业务叶子节点，这里固定为 `gc_futures` |
| `instrument_id` | 三个源表共同键 | Databento 的合约唯一标识 |
| `symbol` | 优先用市场数据，缺失时回退到 definition | 合约标准符号 |
| `raw_symbol` | definition | Databento 原始符号 |
| `instrument_class` | definition | 合约类别，例如 futures、spread |
| `asset` | definition | 资产家族代码 |
| `exchange` | definition | 交易所代码 |
| `security_type` | definition | 证券类型 |
| `currency` | definition | 交易货币 |
| `settl_currency` | definition | 结算货币 |
| `underlying` | definition | 如果有的话，对应底层符号文本 |
| `underlying_id` | definition | 如果有的话，对应底层 instrument id |
| `expiration` | definition | 到期时间 |
| `strike_price` | definition | 行权价，futures 基本为空 |
| `strike_price_currency` | definition | 行权价货币，futures 基本为空 |
| `contract_multiplier` | definition | 合约乘数 |
| `min_price_increment` | definition | 最小报价单位 |
| `unit_of_measure` | definition | 交易单位 |
| `cfi` | definition | 产品分类码 |
| `md_security_trading_status` | definition | 交易状态码 |
| `definition_date` | definition 快照 | 本行使用的 definition 更新日期 |
| `open` | `ohlcv-1m` | 1 分钟开盘价 |
| `high` | `ohlcv-1m` | 1 分钟最高价 |
| `low` | `ohlcv-1m` | 1 分钟最低价 |
| `close` | `ohlcv-1m` | 1 分钟收盘价 |
| `volume` | `ohlcv-1m` | 1 分钟成交量 |
| `bid_px` | `tbbo_1m.bid_px_close` | 该分钟最后一个买一价 |
| `ask_px` | `tbbo_1m.ask_px_close` | 该分钟最后一个卖一价 |
| `bid_sz` | `tbbo_1m.bid_sz_last` | 该分钟最后一个买一量 |
| `ask_sz` | `tbbo_1m.ask_sz_last` | 该分钟最后一个卖一量 |
| `bid_ct` | `tbbo_1m.bid_ct_last` | 该分钟最后一个买一档位计数 |
| `ask_ct` | `tbbo_1m.ask_ct_last` | 该分钟最后一个卖一档位计数 |
| `mid_px` | `tbbo_1m.mid_px_close` | 该分钟最后一个中间价 |
| `spread_px` | `tbbo_1m.spread_px_close` | 该分钟最后一个买卖价差 |
| `trade_count` | `tbbo_1m` | 该分钟成交笔数 |
| `last_trade_price` | `tbbo_1m.trade_price_close` | 该分钟最后一笔成交价 |
| `last_trade_size_sum` | `tbbo_1m.trade_size_sum` | 该分钟成交量合计 |
| `trade_notional_sum` | `tbbo_1m.trade_notional_sum` | 该分钟成交额合计 |
| `publisher_id` | 市场数据 | Databento publisher id |
| `definition_file` | definition 快照 | 本行对应 definition 来自哪一天的原始快照文件 |

## 6. Options 最终表字段说明

options merged 文件包含上面 futures 的公共字段，另外多出一组“底层期货补充字段”。

| 字段 | 来源 | 含义 |
| --- | --- | --- |
| `datetime` | `ohlcv-1m.ts_event` 或 `tbbo_1m.ts_minute` | 最终行的分钟时间键 |
| `file_date` | merge 过程生成 | 输出文件所属交易日 |
| `leaf_name` | merge 过程生成 | 业务叶子节点，这里固定为 `gc_options` |
| `instrument_id` | 三个源表共同键 | Databento 的期权 instrument id |
| `symbol` | 优先用市场数据，缺失时回退到 definition | 期权标准符号 |
| `raw_symbol` | definition | Databento 原始期权符号 |
| `instrument_class` | definition | 期权类别，通常是 call/put |
| `asset` | definition | 期权产品资产家族 |
| `exchange` | definition | 交易所代码 |
| `security_type` | definition | 证券类型 |
| `currency` | definition | 交易货币 |
| `settl_currency` | definition | 结算货币 |
| `underlying` | definition | 底层期货符号文本 |
| `underlying_id` | definition | 底层期货 instrument id |
| `expiration` | definition | 期权到期时间 |
| `strike_price` | definition | 行权价 |
| `strike_price_currency` | definition | 行权价货币 |
| `contract_multiplier` | definition | 期权合约乘数 |
| `min_price_increment` | definition | 期权最小报价单位 |
| `unit_of_measure` | definition | 交易单位 |
| `cfi` | definition | 期权分类码 |
| `md_security_trading_status` | definition | 交易状态码 |
| `definition_date` | definition 快照 | 本行使用的 option definition 更新日期 |
| `fut_instrument_id` | futures definition 快照补充 | 底层期货的 instrument id |
| `fut_symbol` | futures definition 快照补充 | 底层期货符号 |
| `fut_raw_symbol` | futures definition 快照补充 | 底层期货原始符号 |
| `fut_expiration` | futures definition 快照补充 | 底层期货到期时间 |
| `fut_contract_multiplier` | futures definition 快照补充 | 底层期货合约乘数 |
| `fut_min_price_increment` | futures definition 快照补充 | 底层期货最小报价单位 |
| `fut_asset` | futures definition 快照补充 | 底层期货资产家族 |
| `fut_exchange` | futures definition 快照补充 | 底层期货交易所 |
| `open` | `ohlcv-1m` | 1 分钟开盘价 |
| `high` | `ohlcv-1m` | 1 分钟最高价 |
| `low` | `ohlcv-1m` | 1 分钟最低价 |
| `close` | `ohlcv-1m` | 1 分钟收盘价 |
| `volume` | `ohlcv-1m` | 1 分钟成交量 |
| `bid_px` | `tbbo_1m.bid_px_close` | 该分钟最后一个买一价 |
| `ask_px` | `tbbo_1m.ask_px_close` | 该分钟最后一个卖一价 |
| `bid_sz` | `tbbo_1m.bid_sz_last` | 该分钟最后一个买一量 |
| `ask_sz` | `tbbo_1m.ask_sz_last` | 该分钟最后一个卖一量 |
| `bid_ct` | `tbbo_1m.bid_ct_last` | 该分钟最后一个买一档位计数 |
| `ask_ct` | `tbbo_1m.ask_ct_last` | 该分钟最后一个卖一档位计数 |
| `mid_px` | `tbbo_1m.mid_px_close` | 该分钟最后一个中间价 |
| `spread_px` | `tbbo_1m.spread_px_close` | 该分钟最后一个买卖价差 |
| `trade_count` | `tbbo_1m` | 该分钟成交笔数 |
| `last_trade_price` | `tbbo_1m.trade_price_close` | 该分钟最后一笔成交价 |
| `last_trade_size_sum` | `tbbo_1m.trade_size_sum` | 该分钟成交量合计 |
| `trade_notional_sum` | `tbbo_1m.trade_notional_sum` | 该分钟成交额合计 |
| `publisher_id` | 市场数据 | Databento publisher id |
| `definition_file` | definition 快照 | 本行对应的 option definition 原始快照文件 |

## 7. 其他说明

- `merged/definitions/*_definition_long.parquet` 保存的是全量拼接后的 definition 历史长表。
- `merged/definitions/*_definition_latest.parquet` 保存的是 merge 流程构造出的最新非空 definition 快照。
- `cleaned_data/definition_merge_report/` 是之前做 definition 检查时生成的辅助报告。
- `statistics` 目前只保存在原始归档层，没有进入本文描述的最终 merged 表。