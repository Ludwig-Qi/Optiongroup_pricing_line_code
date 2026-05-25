# 远程已有数据运行方案（不上传、不下载新 DBN）

仅使用服务器上**已经存在**的 Databento 数据，从**桌面代码上传**到 **Stage 2 + Stage 3** 跑通为止。不扩大日期、不跑 Notebook 下载。

---

## 适用条件


| 项      | 要求                                                                                                           |
| ------ | ------------------------------------------------------------------------------------------------------------ |
| 服务器    | `yibinqin@150.109.79.42`（`qs-compute-research-hk-01`）                                                        |
| 已有原始数据 | `/srv/quant/research/options/data/tmp/databento` 下已有 `*.dbn.zst`                                             |
| 本机代码   | `C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend`（或 `%USERPROFILE%\Desktop\...`） |
| 不做     | 新下载 DBN、拷贝更多历史、扩大 `START/END`                                                                                |


---

## 流程一览

```text
[1] 本机 PowerShell 上传代码
[2] SSH 登录 → venv → pip install
[3] 自检（含 tbbo_aggregate 修复版）
[4] 配置 OPTION_*（指向已有 databento）
[5] dry-run
[6] tmux 跑 Stage 2（处理已有全部 DBN）
[7] 跑 Stage 3（合并已有清洗结果对应日期）
[8] 验收 merged 目录
```

---

## 第一步：本机上传代码（Windows PowerShell）

**新开 PowerShell**，不要先 `ssh`。

### 方式 A — 上传整个项目（推荐）

```powershell
scp -i "C:\Users\Administrator\.ssh\options_server_key" -r "C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend" yibinqin@150.109.79.42:/srv/quant/research/options/
```

上传后服务器路径：

`/srv/quant/research/options/yibin-optionbackend/`

### 方式 B — 只覆盖代码目录（已有旧上传时）

```powershell
$SRC = "C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend"
$DST = "yibinqin@150.109.79.42:/srv/quant/research/options/yibin-optionbackend"
$key = "C:\Users\Administrator\.ssh\options_server_key"
scp -i $key -r "$SRC\OptionBackend" "$SRC\scripts" "$SRC\pyproject.toml" "$SRC\requirements.txt" "$SRC\README.md" "$SRC\docs" "$SRC\run_pipeline.sh" "${DST}/"
```

### 粘贴技巧

- Windows Terminal：**Ctrl + Shift + V**
- 命令尽量**一行**，不要用 SSH 窗口粘贴 `C:\...`

### 上传成功标志

无红色报错；本机执行 `echo $LASTEXITCODE` 为 `0`。

---

## 第二步：SSH 登录并安装环境

```bash
ssh -i ~/.ssh/options_server_key yibinqin@150.109.79.42

export PROJ=/srv/quant/research/options/yibin-optionbackend
cd "$PROJ"
ls pyproject.toml OptionBackend/run_pipeline.py
```

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -e .

python -c "import pandas; from OptionBackend.pipeline.quality_checks import DataQualityChecker; print('OK')"
```

---

## 第三步：确认 TBBO 修复（避免 KeyError: ts_minute）

```bash
cd "$PROJ"
grep "_side_aggressor_counts" OptionBackend/layer1/data_cleaning/tbbo_aggregate.py && echo "tbbo OK"
grep "df.assign(side=df" OptionBackend/layer1/data_cleaning/tbbo_aggregate.py && echo "仍是旧文件!" || true
```

若仍是旧文件：

```bash
bash scripts/deploy_tbbo_aggregate_fix.sh
# 或本机 scp 单独上传 tbbo_aggregate.py
```

---

## 第四步：绑定「已有数据」路径（不要改 source）

```bash
export OPTION_SOURCE_ROOT=/srv/quant/research/options/data/tmp/databento
export OPTION_RAW_ROOT=/srv/quant/shared_data/options/raw_data
export OPTION_DECODED_ROOT=/srv/quant/shared_data/options/decoded_data
export OPTION_CLEANED_ROOT=/srv/quant/shared_data/options/cleaned_data
export OPTION_MERGED_ROOT=/srv/quant/shared_data/options/merged

mkdir -p "$OPTION_RAW_ROOT" "$OPTION_DECODED_ROOT" "$OPTION_CLEANED_ROOT" "$OPTION_MERGED_ROOT"
```

确认**只用已有 DBN**（不看数量多少，确认存在即可）：

```bash
find "$OPTION_SOURCE_ROOT" -name "*.dbn.zst" | head -3
find "$OPTION_SOURCE_ROOT" -name "*.dbn.zst" | wc -l
```

---

## 第五步：冒烟（不跑大数据）

```bash
source .venv/bin/activate
python -m OptionBackend.run_pipeline --dry-run --stage 2 --instrument gc
python -m OptionBackend.run_pipeline --dry-run --stage 3 --instrument gc
```

日志里 `source_root` 应为 `/srv/quant/research/options/data/tmp/databento`。

---

## 第六步：正式跑 Stage 2（tmux，处理已有全部 DBN）

```bash
tmux new -s gc-existing
cd "$PROJ" && source .venv/bin/activate
# 重新 export 第四步 OPTION_*

time python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
  2>&1 | tee ~/gc-stage2-existing.log
```

说明：

- **不会**从本机或 Databento 拉新数据，只对 `OPTION_SOURCE_ROOT` 里**已有**文件同步、解码、清洗。
- 首次在该环境跑可能较久；SSH 断开用 **Ctrl+b** 再 **d** 脱离 tmux。
- 若之前 Stage 2 部分成功，可不加 overwrite；若需从头重算 TBBO：`--overwrite-tbbo`（仍不增加新 DBN）。

---

## 第七步：Stage 3（合并已有清洗结果）

先看 Stage 2 产出了哪些交易日：

```bash
ls "$OPTION_CLEANED_ROOT"/gc_futures/ohlcv_1m_aligned/
ls "$OPTION_CLEANED_ROOT"/gc_options/ohlcv_1m_aligned/
```

**合并所有这些已有日期**（不指定 dates，处理 cleaned 里全部可用日）：

```bash
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log \
  2>&1 | tee ~/gc-stage3-existing.log
```

若只想合并其中几天，再显式写：

```bash
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log \
  --target-dates 2026-05-07 2026-05-08
```

---

## 第八步：验收

```bash
ls -lh "$OPTION_MERGED_ROOT"/gc_futures/
ls -lh "$OPTION_MERGED_ROOT"/gc_options/

python3 << 'PY'
import os, glob, pandas as pd
root = os.environ["OPTION_MERGED_ROOT"]
for leaf in ("gc_futures", "gc_options"):
    files = sorted(glob.glob(f"{root}/{leaf}/*.parquet"))
    print(leaf, "files:", len(files))
    if files:
        df = pd.read_parquet(files[-1])
        print("  latest", files[-1], "shape", df.shape)
PY
```

内存日志（可选）：

```bash
ls -lt /srv/quant/shared_data/options/logs/memory/*.jsonl 2>/dev/null | head -3
```

---

## 一键命令（环境准备好之后）

```bash
cd /srv/quant/research/options/yibin-optionbackend
source .venv/bin/activate
export OPTION_SOURCE_ROOT=/srv/quant/research/options/data/tmp/databento
export OPTION_RAW_ROOT=/srv/quant/shared_data/options/raw_data
export OPTION_DECODED_ROOT=/srv/quant/shared_data/options/decoded_data
export OPTION_CLEANED_ROOT=/srv/quant/shared_data/options/cleaned_data
export OPTION_MERGED_ROOT=/srv/quant/shared_data/options/merged

tmux new -s gc
./run_pipeline.sh incr
```

`incr` = Stage 2 处理已有 source 全部 DBN + Stage 3 合并全部已清洗日期（**不下载新数据**）。

---

## 常见问题


| 问题                                | 处理                                                                   |
| --------------------------------- | -------------------------------------------------------------------- |
| `KeyError: ts_minute`             | 更新 `tbbo_aggregate.py`（见第三步）                                         |
| `quality_checks` 缺失               | 重新 scp 整个项目或 `OptionBackend/pipeline/`                               |
| `Permission denied` 写 shared_data | 联系管理员或改 `OPTION_DATA_BASE=$HOME/...` + `source scripts/setup_env.sh` |
| Stage 3 无输出                       | Stage 2 未完成或 `ohlcv_1m_aligned` 为空                                   |
| 想「少跑点」但不加新 DBN                    | 无法让 Stage 2 只跑部分天（除非临时移走 source 里部分 DBN 文件）                          |


---

## 明确不做的事（本方案）

- 不执行 `datafetch_longterm_tbbo.ipynb`
- 不设置新的 `START/END` 下载
- 不从桌面 scp `.dbn.zst` 或 `quant-data`
- 不使用 `bootstrap_fixtures.py`（除非 source 完全为空、仅做环境测试）

