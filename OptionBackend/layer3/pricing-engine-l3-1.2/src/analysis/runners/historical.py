"""
历史批量分析 —— 对多个时间点依次调用 IVAnalysisEngine，收集 Snapshots。

数据源：merged parquet（gc_options + gc_futures），路径通过 CONFIG 配置。

用法：
    cd OptionBackend/layer3/pricing-engine-l3-1.2
    poetry run python -m src.analysis.runners.historical
"""

import sys
from pathlib import Path
_SRC = Path(__file__).resolve().parents[2]  # src/
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import os
from datetime import datetime, date, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from src.analysis.iv_analysis import IVAnalysisEngine
from src.data.parquet_reader import ParquetReader
from src.data.options_chain import OptionChainExtractor
from src.data.forward_calculator import ForwardCalculator
from src.data.rate_provider import RateProvider
from src.fitting.fitting_pipeline import CalibrationPipeline
from src.analysis.runners.visualization import (
    plot_30d_atm_iv_series,
    plot_iv_rank,
    plot_term_structure,
    plot_smile_curve,
    plot_iv_vs_rv,
    plot_vol_cone,
)

# ═══════════════════════════════════════════════
# 运行配置
# ═══════════════════════════════════════════════

CONFIG = {
    # 数据路径：本地用 data/tmp，服务器改为 /srv/quant/shared_data/options/merged
    "merged_dir": str(
        Path(__file__).resolve().parents[6] / "data" / "tmp" / "Layer3_sample" / "merged"
    ),
    # 分析目标日期：改为你要分析的任意交易日，期权数据需存在于 merged/gc_options/ 下
    "target_date": date(2026, 5, 1),
    # time_points 决定在哪些时刻做分析，可按需切换粒度：
    #   小时：[datetime(2026,5,1,h,0,0) for h in range(10,16)]        → 6 个整点
    #   分钟：[datetime(2026,5,1,h,m,0) for h in range(10,16) for m in range(0,60)] → 360 个分钟
    #   多天：[datetime(2026,5,d,15,0,0) for d in range(1,11)]         → 每天收盘
    "time_points": [
        datetime(2026, 5, 1, h, 0, 0) for h in range(10, 16)
    ],
    "rate": 0.05,
    "show_plots": True,
}


def compute_log_returns(futures_df: pd.DataFrame) -> np.ndarray:
    """从 gc_futures DataFrame 计算对数收益率。过滤非正价格防止 log(0/负) 报错。"""
    daily = (
        futures_df.groupby(futures_df["datetime"].dt.date)["close"]
        .last()
        .sort_index()
    )
    daily = daily[daily > 0]  # 过滤 0 或负数
    if len(daily) < 2:
        return np.array([], dtype=float)
    return np.diff(np.log(daily.values))


def calibrate_surface_at(
    df_opt: pd.DataFrame,
    as_of: datetime,
    rate: float,
) -> "SVIVolSurface":
    """在某个时刻校准 SVI 曲面。"""
    # 时区处理
    minute = as_of
    df_tz = df_opt["datetime"].dt.tz
    if df_tz is not None:
        minute = pd.Timestamp(as_of).tz_localize(df_tz)
    else:
        minute = pd.Timestamp(as_of)

    chain = OptionChainExtractor().extract(df_options=df_opt, as_of=minute)
    df_chain = chain.to_dataframe()
    calls = df_chain[df_chain["option_type"] == 1]
    puts = df_chain[df_chain["option_type"] == -1]

    fc = ForwardCalculator()
    forwards = {}
    for expiry in set(df_chain["expiry"]):
        exp_naive = pd.Timestamp(expiry).tz_localize(None)
        as_of_naive = pd.Timestamp(minute).tz_localize(None)
        dt = (exp_naive - as_of_naive).total_seconds()
        tau = max(dt / (365.25 * 86400), 1e-6)
        forwards[expiry] = fc.compute_forward_quick(
            calls=calls, puts=puts, tau=tau, rate=rate,
        )

    quotes = [
        {
            "strike": r["strike"],
            "price": r["mid"],
            "expiry": r["expiry"],
            "is_call": r["option_type"] == 1,
        }
        for _, r in df_chain.iterrows()
    ]

    # spot 是 CalibrationPipeline 的预留参数（当前未使用，但未来可能激活），
    # 取 forwards 中位数作为近似 spot，确保量纲正确；无 forward 时回退到 rate。
    _sorted_fwds = sorted(forwards.values())
    approx_spot = _sorted_fwds[len(_sorted_fwds) // 2] if _sorted_fwds else 2600.0  # 无 forward 时回退到 GC 黄金期货合理量纲
    return CalibrationPipeline(minute).calibrate_surface(
        option_quotes=quotes, forwards=forwards, spot=approx_spot,
    )


def main():
    cfg = CONFIG
    merged_dir = cfg["merged_dir"]
    target_date = cfg["target_date"]
    time_points = cfg["time_points"]

    print(f"数据目录: {merged_dir}")
    print(f"目标日期: {target_date}")
    print(f"时间点数量: {len(time_points)}")

    # ── 读取数据 ──
    reader = ParquetReader(base_dir=merged_dir)
    df_opt = reader.read_day("gc_options", target_date)

    # 期货数据：读取所有可用日期的历史数据（不限于 target_date），
    # 确保 log_returns 有足够长度支撑指标 5/6 的 RV 计算。
    fut_dates = reader.available_dates("gc_futures")
    fut_dates_before = [d for d in fut_dates if d <= target_date]
    if fut_dates_before:
        df_fut = reader.read_date_range(
            "gc_futures", min(fut_dates_before), max(fut_dates_before)
        )
    else:
        df_fut = reader.read_day("gc_futures", target_date)

    # ── 全量日频收益率序列（一次性计算，后续按 as_of 切片）──
    all_log_returns = compute_log_returns(df_fut)
    print(f"期货数据日期范围: {min(fut_dates_before) if fut_dates_before else target_date} ~ {target_date}")
    print(f"全量 log_returns 长度: {len(all_log_returns)}")

    # ── 遍历时间点 ──
    rate_provider = RateProvider(fixed_rate=cfg["rate"])
    rate = rate_provider.get_rate(as_of=time_points[0])

    engine = None
    results = []

    for i, as_of in enumerate(time_points):
        print(f"\n[{i+1}/{len(time_points)}] {as_of}")

        surface = calibrate_surface_at(df_opt, as_of, rate)

        if engine is None:
            engine = IVAnalysisEngine(surface=surface, rate=rate)
        else:
            engine.update_surface(surface)

        # 截取截至当前时刻的 log_returns
        fut_date = as_of.date()
        daily_dates = (
            df_fut.groupby(df_fut["datetime"].dt.date)["close"]
            .last().sort_index().index
        )
        # 严格小于 as_of 的日期：盘中不应包含当天未收盘的日收益率（未来数据泄露）
        n_days = sum(1 for d in daily_dates if d < fut_date)
        current_returns = all_log_returns[: max(n_days - 1, 0)]

        snapshot = engine.analyze(
            log_returns=current_returns if len(current_returns) > 0 else None,
        )
        results.append(snapshot)

        print(f"  30D ATM IV: {snapshot.atm_iv_30d:.4f}")
        print(f"  IV Rank:    {snapshot.iv_rank}")
        if snapshot.rr_25 is not None:
            print(f"  RR25: {snapshot.rr_25:.4f}, BF25: {snapshot.bf_25:.4f}")

    # ── 最终结果 ──
    print(f"\n=== 完成，共 {len(results)} 个快照 ===")
    print(f"IV 历史序列长度: {len(engine.iv_history)}")

    last = results[-1]
    def _f(v, p=4):
        return f"{v:.{p}f}" if v is not None else "N/A"

    print(f"\n最后一个快照 ({last.as_of}):")
    print(f"  ① IV_30D = {last.atm_iv_30d:.4f}")
    print(f"  ② Rank={_f(last.iv_rank,1)}  |  Pct={_f(last.iv_percentile,1)}  |  Z={_f(last.iv_zscore,2)}")
    # 指标3：4 个关键期限
    ts = "  ".join(f"{d}D={last.atm_term_structure.get(d, float('nan')):.4f}"
                   for d in [7, 30, 60, 90] if d in last.atm_term_structure)
    print(f"  ③ Term Structure: {ts}")
    print(f"  ④ RR25={_f(last.rr_25)}  |  BF25={_f(last.bf_25)}")
    # 指标5：Spread + Ratio
    if last.iv_rv_spreads:
        sp = "  ".join(f"{w}d={last.iv_rv_spreads[w]:.4f}" for w in [5, 10, 20, 30] if w in last.iv_rv_spreads)
        ra = "  ".join(f"{w}d={last.iv_rv_ratios[w]:.4f}" for w in [5, 10, 20, 30] if w in last.iv_rv_ratios)
        print(f"  ⑤ Spreads: {sp}")
        print(f"     Ratios:  {ra}")
    else:
        print(f"  ⑤ IV vs RV: N/A（缺历史收益率）")
    print(f"  ⑥ Cone Position: {last.cone_position or 'N/A（缺历史收益率）'}")

    # ── 可视化：$2 \times 3$ 网格汇总大图 ──
    if cfg["show_plots"] and engine is not None and engine.iv_history:
        try:
            import matplotlib.pyplot as plt
            fig, axes = plt.subplots(2, 3, figsize=(18, 10))
            plot_30d_atm_iv_series(engine.iv_history, ax=axes[0, 0])
            if len(engine.iv_history) >= 5:
                plot_iv_rank(engine.iv_history, ax=axes[0, 1])
            else:
                axes[0, 1].text(0.5, 0.5, "IV Rank 不可用（需 ≥5 点）",
                                transform=axes[0, 1].transAxes, ha="center", va="center")
            plot_term_structure(last.atm_term_structure, ax=axes[0, 2])
            if last.smile_curve:
                plot_smile_curve(last.smile_curve, last.rr_25, last.bf_25, ax=axes[1, 0])
            else:
                axes[1, 0].text(0.5, 0.5, "无 Smile 数据",
                                transform=axes[1, 0].transAxes, ha="center", va="center")
            if last.iv_rv_spreads:
                plot_iv_vs_rv(last.iv_rv_spreads, last.iv_rv_ratios, ax=axes[1, 1])
            else:
                axes[1, 1].text(0.5, 0.5, "无 IV/RV 数据（需历史收益率）",
                                transform=axes[1, 1].transAxes, ha="center", va="center")
            if last.vol_cone:
                plot_vol_cone(last.vol_cone, last.atm_iv_30d, last.cone_position, ax=axes[1, 2])
            else:
                axes[1, 2].text(0.5, 0.5, "无波动率锥数据（需历史收益率）",
                                transform=axes[1, 2].transAxes, ha="center", va="center")
            fig.set_layout_engine('constrained')  # 比 tight_layout 更好地处理 twinx 双 Y 轴
            plt.show()
        except Exception as e:
            print(f"可视化出错（非致命）: {e}")


if __name__ == "__main__":
    main()
