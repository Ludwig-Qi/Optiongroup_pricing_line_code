# yibin-optionbackend 全量 / 增量运行方案（v2）

适用环境：`yibinqin@150.109.79.42`，项目路径 `/srv/quant/research/options/yibin-optionbackend`。

---

## 方案总览

```mermaid
flowchart TB
  subgraph prep [准备]
    A[上传/更新代码] --> B[venv + pip install -e .]
    B --> C[自检 check_remote_ready.sh]
    C --> D[确认 DBN 三类 schema]
  end
  subgraph s2 [Stage 2 清洗]
    D --> E[tmux 跑 Stage 2]
    E --> F[cleaned_data + decoded]
  end
  subgraph s3 [Stage 3 合并]
    F --> G[按日期跑 Stage 3]
    G --> H[merged 宽表]
  end
```

| 模式 | 何时用 | Stage 2 | Stage 3 |
|------|--------|---------|---------|
| **冒烟** | 首次验环境 | fixture 或 1 天 DBN | 1 个 `--target-dates` |
| **增量** | 每周/每日新数据 | 不加 overwrite | 只合并新日期 |
| **全量** | 换逻辑或重跑历史 | `--overwrite-*` | 不传 dates 或列全量 |
| **扩区间** | 新下载一段历史 | 先补 source 再 Stage 2 | `--target-dates` 或全量 |

---

## 一、一次性准备（每台机器做一次）

### 1.1 本机上传（PowerShell，未 SSH）

```powershell
scp -i "C:\Users\Administrator\.ssh\options_server_key" -r "C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend" yibinqin@150.109.79.42:/srv/quant/research/options/
```

或仅更新关键文件：

```powershell
$R="C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend"
$H="yibinqin@150.109.79.42:/srv/quant/research/options/yibin-optionbackend"
scp -i "C:\Users\Administrator\.ssh\options_server_key" "$R\OptionBackend\layer1\data_cleaning\tbbo_aggregate.py" "$H/OptionBackend/layer1/data_cleaning/tbbo_aggregate.py"
```

### 1.2 服务器环境

```bash
export PROJ=/srv/quant/research/options/yibin-optionbackend
cd "$PROJ"

python3 -m venv .venv
source .venv/bin/activate
pip install -U pip && pip install -e .

# 必须：修复版 tbbo（无 df.assign）
bash scripts/check_remote_ready.sh || bash scripts/deploy_tbbo_aggregate_fix.sh
grep -q "_side_aggressor_counts" OptionBackend/layer1/data_cleaning/tbbo_aggregate.py
! grep -q "df.assign(side=df" OptionBackend/layer1/data_cleaning/tbbo_aggregate.py
```

### 1.3 数据路径（写入 ~/.bashrc 推荐）

```bash
export OPTION_SOURCE_ROOT=/srv/quant/research/options/data/tmp/databento
export OPTION_RAW_ROOT=/srv/quant/shared_data/options/raw_data
export OPTION_DECODED_ROOT=/srv/quant/shared_data/options/decoded_data
export OPTION_CLEANED_ROOT=/srv/quant/shared_data/options/cleaned_data
export OPTION_MERGED_ROOT=/srv/quant/shared_data/options/merged
```

### 1.4 扩数据前检查

```bash
# 三类 schema + 两个 leaf
for s in definition ohlcv-1m tbbo; do echo -n "$s: "; find "$OPTION_SOURCE_ROOT/$s" -name "*.dbn.zst" 2>/dev/null | wc -l; done
ls "$OPTION_SOURCE_ROOT"/definition/glbx_mdp3/

df -h /srv/quant/shared_data
```

---

## 二、模式 A — 冒烟（10 分钟级）

```bash
source "$PROJ/scripts/setup_env.sh"   # 若用个人目录
# 或继续用 /srv/quant 默认路径

python scripts/bootstrap_fixtures.py   # 无 DBN 时

python -m OptionBackend.run_pipeline --dry-run --stage 2 --instrument gc
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --target-dates 2026-05-01 --memory-log
```

---

## 三、模式 B — 增量（日常推荐：新日期 DBN 到了再跑）

**前提**：`OPTION_SOURCE_ROOT` 里**只新增**新交易日目录/文件，旧文件不动。

```bash
tmux new -s gc-incr
cd "$PROJ" && source .venv/bin/activate
# export OPTION_* ...

python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
  2>&1 | tee -a ~/gc-stage2-incr.log

# 仅合并新日（把日期改成 cleaned 里新增的）
python -m OptionBackend.run_pipeline --stage 3 --instrument gc \
  --target-dates 2026-05-20 2026-05-21 --memory-log \
  2>&1 | tee -a ~/gc-stage3-incr.log
```

**不要**加 `--overwrite-*`，否则会重算全部历史。

---

## 四、模式 C — 全量重跑（换代码 / 修 bug 后）

```bash
tmux new -s gc-full
cd "$PROJ" && source .venv/bin/activate

python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
  --overwrite-decode --overwrite-tbbo --overwrite-align \
  2>&1 | tee ~/gc-stage2-full.log

# 合并所有已对齐日期
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log \
  2>&1 | tee ~/gc-stage3-full.log
```

TBBO 重、内存紧：

```bash
export ALIGN_INSTRUMENT_CHUNK=3000
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
  --overwrite-tbbo --direct-aggregate-tbbo --no-keep-decoded-tbbo
```

---

## 五、模式 D — 扩历史区间（更多天数据）

### 步骤 1：补原始 DBN

- Notebook：`quant-server-option-main/.../datafetch_longterm_tbbo.ipynb`
- `START` / `END` 设为新区间，`ROOT_DIR` = `OPTION_SOURCE_ROOT`
- 必须：`definition`、`ohlcv-1m`、`tbbo`，`gc_futures` + `gc_options`

### 步骤 2：Stage 2（处理 source 内全部 DBN）

同模式 C，或增量（若仅新增文件）。

### 步骤 3：Stage 3（指定区间）

```bash
# 列出可对齐日期
ls "$OPTION_CLEANED_ROOT"/gc_futures/ohlcv_1m_aligned/

# 合并一段区间（示例）
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log \
  --target-dates $(ls "$OPTION_CLEANED_ROOT"/gc_futures/ohlcv_1m_aligned/*.parquet | xargs -n1 basename | sed 's/.parquet//' | tr '\n' ' ')
```

日期很多时，可写脚本生成日期列表，或**不传 `--target-dates`** 让 Stage 3 处理全部可用日。

### 步骤 4：验收

```bash
ls "$OPTION_MERGED_ROOT"/gc_options/ | wc -l
python3 -c "
import glob, pandas as pd, os
r=os.environ['OPTION_MERGED_ROOT']
for p in sorted(glob.glob(f'{r}/gc_options/*.parquet'))[-3:]:
    print(p, pd.read_parquet(p).shape)
"
```

---

## 六、一键脚本（服务器）

将以下内容保存为 `$PROJ/run_pipeline.sh`：

```bash
#!/bin/bash
set -euo pipefail
PROJ=/srv/quant/research/options/yibin-optionbackend
cd "$PROJ"
source .venv/bin/activate

export OPTION_SOURCE_ROOT=/srv/quant/research/options/data/tmp/databento
export OPTION_RAW_ROOT=/srv/quant/shared_data/options/raw_data
export OPTION_DECODED_ROOT=/srv/quant/shared_data/options/decoded_data
export OPTION_CLEANED_ROOT=/srv/quant/shared_data/options/cleaned_data
export OPTION_MERGED_ROOT=/srv/quant/shared_data/options/merged

MODE="${1:-incr}"   # smoke | incr | full | s2only | s3only
shift || true

case "$MODE" in
  smoke)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --target-dates 2026-05-01 --memory-log
    ;;
  incr)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log "$@"
    ;;
  full)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
      --overwrite-decode --overwrite-tbbo --overwrite-align
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log "$@"
    ;;
  s2only)
    python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log "$@"
    ;;
  s3only)
    python -m OptionBackend.run_pipeline --stage 3 --instrument gc --memory-log "$@"
    ;;
  *)
    echo "Usage: $0 {smoke|incr|full|s2only|s3only} [--target-dates ...]"
    exit 1
    ;;
esac
```

用法示例：

```bash
chmod +x run_pipeline.sh
tmux new -s gc
./run_pipeline.sh incr --target-dates 2026-05-07 2026-05-08
./run_pipeline.sh full
./run_pipeline.sh s3only --target-dates 2026-05-01
```

---

## 七、关键规则（避免踩坑）

| 规则 | 说明 |
|------|------|
| `--target-dates` | **仅 Stage 3**；Stage 2 始终按 source/raw 全量或增量 |
| `--instrument` | 必须 `gc`，不是 `g` |
| TBBO 报错 `ts_minute` | 更新 `tbbo_aggregate.py`，见 `deploy_tbbo_aggregate_fix.sh` |
| scp | 仅在本机 PowerShell，不在 SSH 里 `scp C:\...` |
| 长任务 | 必须 `tmux`；日志 `tee ~/gc-*.log` |
| 产物 | 宽表在 `$OPTION_MERGED_ROOT/{gc_futures,gc_options}/` |

---

## 八、推荐默认路径（团队日常）

1. 每周新 DBN 落盘 → `./run_pipeline.sh incr`（Stage 3 自动跟 `--target-dates` 新日）  
2. 改代码后 → `./run_pipeline.sh full`  
3. 新同事机器 → 第一节准备 + `./run_pipeline.sh smoke`  

更细的远程上传说明见 [RUNBOOK_REMOTE.md](RUNBOOK_REMOTE.md)。
