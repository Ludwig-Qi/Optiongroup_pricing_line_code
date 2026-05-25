# yibin-optionbackend 远程服务器跑通手册

适用于：`yibinqin@150.109.79.42`（`qs-compute-research-hk-01`）及同布局的 `/srv/quant` 环境。

---

## 0. 目标与前提

| 项 | 说明 |
|----|------|
| 跑通范围 | **Stage 2**（清洗）+ **Stage 3**（合并宽表） |
| 标的 | `--instrument gc`（勿写成 `g`） |
| 原始数据 | `/srv/quant/research/options/data/tmp/databento`（团队已下载 DBN） |
| Stage 1 CLI | 占位未实现；下载用父仓库 Notebook |

**必须包含的修复版文件**（上传前确认本机有）：

- `OptionBackend/pipeline/quality_checks.py`
- `OptionBackend/pipeline/logging_config.py`
- `OptionBackend/layer1/data_cleaning/tbbo_aggregate.py`（`ts_minute`：用 `working` 做 pivot，勿用 `df`）
- `OptionBackend/layer1/data_cleaning/minute_align.py`（同时有 `ts_event` 与 `datetime` 时勿重复列）

---

## 1. 路径对照

| 角色 | 路径 |
|------|------|
| 本机代码 | `C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend` |
| SSH 密钥 | `C:\Users\Administrator\.ssh\options_server_key` |
| 服务器项目 | `/srv/quant/research/options/yibin-optionbackend` |
| 原始 DBN | `/srv/quant/research/options/data/tmp/databento` |
| 共享产出 | `/srv/quant/shared_data/options/{raw_data,decoded_data,cleaned_data,merged}` |

---

## 2. 本机：上传代码（仅 Windows PowerShell，勿在 SSH 里 scp）

```powershell
# 整包上传
scp -i "C:\Users\Administrator\.ssh\options_server_key" -r `
  "C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend" `
  yibinqin@150.109.79.42:/srv/quant/research/options/
```

仅更新关键文件（已上传过整包时）：

```powershell
$SRC = "C:\Users\Administrator\Desktop\quant-server-option-main\yibin-optionbackend"
$DST = "yibinqin@150.109.79.42:/srv/quant/research/options/yibin-optionbackend"
scp -i "C:\Users\Administrator\.ssh\options_server_key" `
  "$SRC\OptionBackend\pipeline\quality_checks.py" `
  "$SRC\OptionBackend\pipeline\logging_config.py" `
  "$SRC\OptionBackend\layer1\data_cleaning\tbbo_aggregate.py" `
  "$SRC\OptionBackend\layer1\data_cleaning\minute_align.py" `
  "${DST}/OptionBackend/pipeline/" `
  "${DST}/OptionBackend/layer1/data_cleaning/"
```

保存上传日志（可选）：

```powershell
scp ... 2>&1 | Tee-Object -FilePath "$env:USERPROFILE\Desktop\scp-upload.log"
```

成功：无红字，`echo $LASTEXITCODE` 为 `0`。

---

## 3. 服务器：环境与自检

```bash
ssh -i ~/.ssh/options_server_key yibinqin@150.109.79.42

export PROJ=/srv/quant/research/options/yibin-optionbackend
cd "$PROJ"

# 一键自检（上传 scripts 后）
bash scripts/check_remote_ready.sh
```

手动步骤：

```bash
python3 --version          # >= 3.10
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip && pip install -e .

python -c "import pandas; from OptionBackend.pipeline.quality_checks import DataQualityChecker; print('import OK')"

grep -n "working.assign(side=working" OptionBackend/layer1/data_cleaning/tbbo_aggregate.py \
  || echo "ERROR: tbbo_aggregate 未修复，见下文补丁"
```

### 3.1 环境变量

```bash
export OPTION_SOURCE_ROOT=/srv/quant/research/options/data/tmp/databento
export OPTION_RAW_ROOT=/srv/quant/shared_data/options/raw_data
export OPTION_DECODED_ROOT=/srv/quant/shared_data/options/decoded_data
export OPTION_CLEANED_ROOT=/srv/quant/shared_data/options/cleaned_data
export OPTION_MERGED_ROOT=/srv/quant/shared_data/options/merged
mkdir -p "$OPTION_RAW_ROOT" "$OPTION_DECODED_ROOT" "$OPTION_CLEANED_ROOT" "$OPTION_MERGED_ROOT"
```

`shared_data` 无写权限时：

```bash
export OPTION_DATA_BASE=$HOME/quant-options-run
source "$PROJ/scripts/setup_env.sh"
```

### 3.2 数据检查（Stage 2 前）

```bash
find "$OPTION_SOURCE_ROOT" -name "*.dbn.zst" | wc -l
find "$OPTION_SOURCE_ROOT" -name "*.dbn.zst" | sed 's|.*/databento/||;s|/glbx_mdp3.*||' | cut -d/ -f1 | sort -u
ls "$OPTION_SOURCE_ROOT"/definition/glbx_mdp3/ 2>/dev/null
```

至少需要 schema：`definition`、`ohlcv-1m`、`tbbo`，leaf：`gc_futures`、`gc_options`。

DBN 路径格式：

```text
{OPTION_SOURCE_ROOT}/{schema}/glbx_mdp3/{gc_futures|gc_options}/{job_id}/*.dbn.zst
```

---

## 4. 服务器：补丁 tbbo_aggregate（若自检失败）

```bash
cd "$PROJ"
python3 scripts/patch_tbbo_aggregate.py
grep -n "working.assign(side=working" OptionBackend/layer1/data_cleaning/tbbo_aggregate.py
```

---

## 5. 运行流水线

### 5.1 冒烟

```bash
cd "$PROJ" && source .venv/bin/activate
python -m OptionBackend.run_pipeline --dry-run --stage 2 --instrument gc
python -m OptionBackend.run_pipeline --dry-run --stage 3 --instrument gc --target-dates 2026-05-07
```

### 5.2 Stage 2（tmux 长跑）

```bash
tmux new -s gc-pipeline
cd "$PROJ" && source .venv/bin/activate
# 重新 export OPTION_*（新 session 必须）

time python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log \
  2>&1 | tee ~/gc-stage2.log
```

- 分离 tmux：`Ctrl+b` 然后 `d`
- 回来：`tmux attach -t gc-pipeline`
- 内存紧：`export ALIGN_INSTRUMENT_CHUNK=3000`，可加 `--direct-aggregate-tbbo --no-keep-decoded-tbbo`
- 若 TBBO 报错后已打补丁：加 `--overwrite-tbbo` 重跑

**说明**：`--target-dates` 不限制 Stage 2；试跑可先保留 source 中少量日期 DBN。

### 5.3 Stage 3

```bash
ls "$OPTION_CLEANED_ROOT"/gc_futures/ohlcv_1m_aligned/

python -m OptionBackend.run_pipeline --stage 3 --instrument gc \
  --target-dates 2026-05-07 2026-05-08 --memory-log \
  2>&1 | tee ~/gc-stage3.log
```

### 5.4 验收

```bash
ls -lh "$OPTION_MERGED_ROOT"/gc_futures/ "$OPTION_MERGED_ROOT"/gc_options/

python3 << 'PY'
import os, glob, pandas as pd
root = os.environ["OPTION_MERGED_ROOT"]
for leaf in ("gc_futures", "gc_options"):
    for p in sorted(glob.glob(f"{root}/{leaf}/*.parquet"))[-2:]:
        df = pd.read_parquet(p)
        print(p, df.shape, "instrument_id null", df["instrument_id"].isna().sum())
PY
```

---

## 6. 一键脚本（可选）

```bash
cat > "$PROJ/run_gc_remote.sh" << 'EOF'
#!/bin/bash
set -euo pipefail
cd /srv/quant/research/options/yibin-optionbackend
source .venv/bin/activate
export OPTION_SOURCE_ROOT=/srv/quant/research/options/data/tmp/databento
export OPTION_RAW_ROOT=/srv/quant/shared_data/options/raw_data
export OPTION_DECODED_ROOT=/srv/quant/shared_data/options/decoded_data
export OPTION_CLEANED_ROOT=/srv/quant/shared_data/options/cleaned_data
export OPTION_MERGED_ROOT=/srv/quant/shared_data/options/merged
DATES="${1:-2026-05-07}"
python3 scripts/patch_tbbo_aggregate.py || true
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --target-dates $DATES --memory-log
EOF
chmod +x "$PROJ/run_gc_remote.sh"
# tmux 内: ./run_gc_remote.sh 2026-05-07 2026-05-08
```

---

## 7. 退出与环境

| 场景 | 命令 |
|------|------|
| 退出 Python venv | `deactivate` |
| 脱离 tmux（任务继续） | `Ctrl+b` `d` |
| 退出 SSH | `exit` |

---

## 8. 常见错误

| 报错 | 处理 |
|------|------|
| `No module named 'pandas'` | `source .venv` + `pip install -e .` |
| `No module named 'quality_checks'` | 补传 `pipeline/quality_checks.py` |
| `KeyError: 'ts_minute'` | 运行 `scripts/patch_tbbo_aggregate.py` 或 scp 新 `tbbo_aggregate.py` |
| `duplicate keys`（minute_align） | 更新 `minute_align.py` |
| 在 SSH 里 `scp C:\...` | 改在本机 PowerShell 执行 scp |
| `--instrument g` | 改为 `gc` |

---

## 9. 无 DBN 时冒烟（仅验流程）

```bash
source "$PROJ/scripts/setup_env.sh"
python "$PROJ/scripts/bootstrap_fixtures.py"
python -m OptionBackend.run_pipeline --stage 2 --instrument gc --memory-log
python -m OptionBackend.run_pipeline --stage 3 --instrument gc --target-dates 2026-05-01 --memory-log
```

---

## 10. Stage 1 补数据（可选）

```bash
export DATABENTO_API_KEY=db-xxxx   # 勿提交 Git
python scripts/stage1_status.py
```

Notebook：`quant-server-option-main/OptionBackend/layer1/raw_data_fetch/datafetch_longterm_tbbo.ipynb`，`ROOT_DIR` = `OPTION_SOURCE_ROOT`。
