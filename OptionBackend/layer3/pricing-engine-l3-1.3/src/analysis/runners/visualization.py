"""
可视化工具 —— 六个指标各一张图。
"""

from typing import Dict, List, Optional

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.ticker import MaxNLocator

# ── 服务器中文兼容（Linux 没有 macOS 自带中文字体）──
plt.rcParams['font.sans-serif'] = [
    'PingFang SC', 'Heiti SC', 'STHeiti',           # macOS
    'SimHei', 'WenQuanYi Micro Hei', 'Noto Sans CJK SC',  # Windows / Linux
    'DejaVu Sans',                                    # 纯英文 fallback
]
plt.rcParams['axes.unicode_minus'] = False


# ═══════════════════════════════════════════════
# 指标1：30D ATM IV Time Series
# ═══════════════════════════════════════════════

def plot_30d_atm_iv_series(
    iv_history: List[float],
    title: str = "30D ATM IV Time Series",
    ax: Optional[plt.Axes] = None,
) -> plt.Axes:
    """指标1：30D ATM IV 时间序列折线图。"""
    if ax is None:
        _, ax = plt.subplots(figsize=(10, 4))

    n = len(iv_history)
    if n == 0:
        ax.text(0.5, 0.5, "无历史数据", transform=ax.transAxes,
                ha="center", va="center", fontsize=12)
        ax.set_title(title)
        return ax

    ax.plot(range(n), iv_history, marker="o", markersize=3, linewidth=1.2, color="#1f77b4")
    ax.axhline(y=iv_history[-1], color="red", linestyle="--", linewidth=0.8,
               label=f"当前: {iv_history[-1]:.4f}")
    ax.scatter([n - 1], [iv_history[-1]], color="red", s=30, zorder=5)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_xlabel("时间点序号")
    ax.set_ylabel("30D ATM IV")
    ax.set_title(title)
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.3)
    return ax


# ═══════════════════════════════════════════════
# 指标2：IV Rank / Percentile
# ═══════════════════════════════════════════════

def plot_iv_rank(
    iv_history: List[float],
    title: str = "IV Rank & Percentile",
    ax: Optional[plt.Axes] = None,
) -> plt.Axes:
    """指标2：IV Rank / Percentile 滚动计算 + 分位参考线。"""
    if ax is None:
        _, ax = plt.subplots(figsize=(10, 4))

    n = len(iv_history)
    if n < 5:
        ax.text(0.5, 0.5, "IV Rank 不可用（需 ≥5 个历史点）",
                transform=ax.transAxes, ha="center", va="center", fontsize=12)
        ax.set_title(title)
        return ax

    ranks, pcts = [], []
    for i in range(5, n + 1):
        window = np.array(iv_history[:i])
        iv_now = iv_history[i - 1]
        vmin, vmax = np.min(window), np.max(window)
        ranks.append(((iv_now - vmin) / (vmax - vmin) * 100) if (vmax - vmin) > 1e-9 else 50)
        pcts.append((np.mean(window < iv_now) + 0.5 * np.mean(window == iv_now)) * 100)

    x = range(5, n + 1)
    ax.plot(x, ranks, marker=".", label="IV Rank", color="#ff7f0e")
    ax.plot(x, pcts, marker=".", label="IV Percentile", color="#2ca02c")

    for y, label, ls in [(20, "20% 低位", "dotted"), (50, "50% 中位", "dashed"),
                           (80, "80% 高位", "dotted"), (90, "90% 极高位", "dashdot")]:
        ax.axhline(y=y, color="gray", linestyle=ls, linewidth=0.7, alpha=0.5)
        ax.text(1.01, y, label, fontsize=7, va="bottom", ha="left",
                alpha=0.6, transform=ax.get_yaxis_transform())

    ax.set_ylim(-5, 105)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_xlabel("时间点序号")
    ax.set_ylabel("%")
    ax.set_title(title)
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.3)
    return ax


# ═══════════════════════════════════════════════
# 指标3：ATM Term Structure
# ═══════════════════════════════════════════════

def plot_term_structure(
    term_structure: Dict[int, float],
    title: str = "ATM Term Structure",
    ax: Optional[plt.Axes] = None,
) -> plt.Axes:
    """指标3：ATM Term Structure 折线图。横轴=期限天数，纵轴=ATM IV。"""
    if ax is None:
        _, ax = plt.subplots(figsize=(8, 4))

    if not term_structure:
        ax.text(0.5, 0.5, "无期限结构数据", transform=ax.transAxes,
                ha="center", va="center", fontsize=12)
        ax.set_title(title)
        return ax

    tenors = sorted(term_structure.keys())
    ivs = [term_structure[t] for t in tenors]
    ax.plot(tenors, ivs, marker="o", linewidth=1.5, color="#1f77b4")
    ax.set_xticks(tenors)
    ax.set_xticklabels([f"{t}D" for t in tenors], rotation=45, ha="right", fontsize=7)
    ax.set_xlabel("期限（天）")
    ax.set_ylabel("ATM IV")
    ax.set_title(title)
    ax.grid(True, alpha=0.3)
    return ax


# ═══════════════════════════════════════════════
# 指标4：Smile / Skew
# ═══════════════════════════════════════════════

def plot_smile_curve(
    smile_curve: Dict[str, List[float]],
    rr_25: Optional[float] = None,
    bf_25: Optional[float] = None,
    title: str = "Smile Curve (30D)",
    ax: Optional[plt.Axes] = None,
) -> plt.Axes:
    """指标4：Smile 曲线 + RR25/BF25 标注。横轴=log-moneyness。"""
    if ax is None:
        _, ax = plt.subplots(figsize=(8, 5))

    xs = smile_curve.get("log_moneyness", [])
    ivs = smile_curve.get("iv", [])
    if not xs:
        ax.text(0.5, 0.5, "无 Smile 数据", transform=ax.transAxes,
                ha="center", va="center", fontsize=12)
        ax.set_title(title)
        return ax

    ax.plot(xs, ivs, linewidth=1.5, color="#1f77b4")
    ax.axvline(x=0, color="gray", linestyle="--", linewidth=0.6, alpha=0.5, label="ATM (k=0)")
    ax.set_xlabel("log-moneyness  k = ln(K/F)")
    ax.set_ylabel("Implied Volatility")

    info_parts = []
    if rr_25 is not None:
        info_parts.append(f"RR25 = {rr_25:.4f}")
    if bf_25 is not None:
        info_parts.append(f"BF25 = {bf_25:.4f}")
    if info_parts:
        ax.text(0.02, 0.98, " | ".join(info_parts), transform=ax.transAxes,
                fontsize=9, va="top", bbox=dict(boxstyle="round", facecolor="wheat", alpha=0.5))

    ax.set_title(title)
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.3)
    return ax


# ═══════════════════════════════════════════════
# 指标5：IV vs Realized Vol
# ═══════════════════════════════════════════════

def plot_iv_vs_rv(
    spreads: Dict[int, Optional[float]],
    ratios: Dict[int, Optional[float]],
    title: str = "IV vs Realized Vol",
    ax: Optional[plt.Axes] = None,
) -> plt.Axes:
    """指标5：IV vs RV。
    不传 ax：新建双面板图（上=Spread 柱状图，下=Ratio 柱状图）。
    传入 ax：双 Y 轴浓缩图（左轴 Spread 柱状图 + 右轴 Ratio 折线图）。
    """
    windows = sorted(spreads.keys())
    spread_vals = [spreads[w] or 0 for w in windows]
    ratio_vals = [ratios.get(w) or 0 for w in windows]
    spread_colors = ["green" if s > 0 else "red" for s in spread_vals]

    if ax is None:
        # ── 双面板（默认）──
        _, (ax1, ax2) = plt.subplots(2, 1, figsize=(8, 6), sharex=True)
    else:
        # ── 双 Y 轴浓缩图（传入 ax）──
        ax1 = ax
        ax2 = ax.twinx()

    # ── 空数据 ──
    if not windows:
        ax1.text(0.5, 0.5, "无 IV/RV 对比数据", transform=ax1.transAxes,
                 ha="center", va="center", fontsize=12)
        ax1.set_title(title)
        return ax1

    # ── Spread 柱状图（左轴）──
    ax1.bar([str(w) for w in windows], spread_vals, color=spread_colors, alpha=0.7,
            label="Spread (IV - RV)")
    ax1.axhline(y=0, color="black", linewidth=0.5)
    ax1.set_ylabel("Spread (IV - RV)")
    ax1.set_title(title)
    ax1.grid(True, alpha=0.3)

    if ax is not None:
        # ── 双 Y 轴模式：Ratio 折线图（右轴）──
        ax2.plot([str(w) for w in windows], ratio_vals, marker="s", color="#ff7f0e",
                 linewidth=1.5, label="Ratio (IV / RV)")
        ax2.axhline(y=1, color="orange", linewidth=0.5, linestyle="--")
        ax2.set_ylabel("Ratio (IV / RV)", color="#ff7f0e", labelpad=12)
        ax2.tick_params(axis="y", labelcolor="#ff7f0e")
        ax2.yaxis.set_major_formatter(plt.FormatStrFormatter("%.2f"))
        ax2.xaxis.set_visible(False)  # 隐藏右轴 X 轴，避免 FixedLocator 警告
        ax1.set_xlabel("窗口（天）")
        # 合并图例
        lines1, labels1 = ax1.get_legend_handles_labels()
        lines2, labels2 = ax2.get_legend_handles_labels()
        ax1.legend(lines1 + lines2, labels1 + labels2, fontsize=8, loc="upper left")
        return ax1

    # ── 双面板模式：下半 Ratio 柱状图 ──
    ax2.bar([str(w) for w in windows], ratio_vals, color=spread_colors, alpha=0.7)
    ax2.axhline(y=1, color="black", linewidth=0.5, linestyle="--", label="Ratio = 1")
    ax2.set_xlabel("窗口（天）")
    ax2.set_ylabel("Ratio (IV / RV)")
    ax2.legend(fontsize=8)
    ax2.grid(True, alpha=0.3)
    return ax1


# ═══════════════════════════════════════════════
# 指标6：Volatility Cone
# ═══════════════════════════════════════════════

def plot_vol_cone(
    vol_cone: Dict[int, Dict[str, float]],
    atm_iv_30d: float,
    cone_position: Optional[str] = None,
    title: str = "Volatility Cone",
    ax: Optional[plt.Axes] = None,
) -> plt.Axes:
    """指标6：波动率锥。填充分位带 + 当前 30D ATM IV 散点。"""
    if ax is None:
        _, ax = plt.subplots(figsize=(8, 5))

    if not vol_cone:
        ax.text(0.5, 0.5, "无波动率锥数据", transform=ax.transAxes,
                ha="center", va="center", fontsize=12)
        ax.set_title(title)
        return ax

    horizons = sorted(vol_cone.keys())
    bands: Dict[str, List[float]] = {"10%": [], "25%": [], "50%": [], "75%": [], "90%": []}
    for h in horizons:
        for key in bands:
            bands[key].append(vol_cone[h].get(key, float("nan")))

    ax.fill_between(horizons, bands["10%"], bands["90%"], alpha=0.10, color="blue",
                    label="10%-90%")
    ax.fill_between(horizons, bands["25%"], bands["75%"], alpha=0.15, color="blue",
                    label="25%-75%")
    ax.plot(horizons, bands["50%"], color="blue", linewidth=1.2, marker=".",
            label="Median RV")

    if 30 in horizons:
        ax.scatter([30], [atm_iv_30d], color="red", s=80, zorder=10,
                   label=f"Current 30D IV: {atm_iv_30d:.4f}")

    ax.set_xticks(horizons)
    ax.set_xticklabels([f"{h}D" for h in horizons], rotation=45, ha="right", fontsize=7)
    ax.set_xlabel("Horizon（天）")
    ax.set_ylabel("Volatility")
    full_title = title
    if cone_position:
        full_title += f"\n位置: {cone_position}"
    ax.set_title(full_title, fontsize=10)
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.3)
    return ax
