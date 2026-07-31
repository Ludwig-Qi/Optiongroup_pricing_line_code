"""
实时流分析 —— 逐 tick 接收行情，调用 IVAnalysisEngine.update_surface() + analyze()。

IBKR 接口接入后替换 FakePriceFeed + build_fake_surface 为真实数据源。

用法：
    cd OptionBackend/layer3/pricing-engine-l3-1.2
    poetry run python -m src.analysis.runners.streaming
"""

import sys
from pathlib import Path
_SRC = Path(__file__).resolve().parents[2]  # src/
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from datetime import datetime, timedelta
from typing import Optional

import numpy as np

from src.analysis.iv_analysis import IVAnalysisEngine
from src.models.svi import SVISlice, SVIVolSurface


# ═══════════════════════════════════════════════
# 行情源（TODO: IBKR 接入后替换为真实行情推送）
# ═══════════════════════════════════════════════

class FakePriceFeed:
    """
    模拟期货价格推送（随机游走）。IBKR 接入后替换为真实行情源。

    TODO: 替换为 ibkr_client.subscribe("GC") → Tick(price, timestamp)
    """

    def __init__(
        self,
        start_price: float = 2600.0,
        n_ticks: int = 100,
        volatility: float = 0.002,
        seed: int = 42,
    ):
        self._start_price = start_price
        self._n_ticks = n_ticks
        self._volatility = volatility
        self._rng = np.random.default_rng(seed)
        self._returns = self._rng.normal(0, volatility, n_ticks)

    def __len__(self):
        return self._n_ticks

    def __iter__(self):
        price = self._start_price
        for i, r in enumerate(self._returns):
            price *= (1 + r)
            yield {"index": i, "price": price, "timestamp": None}  # timestamp 用 None，实际接入后填真实时间


# ═══════════════════════════════════════════════
# 主流程
# ═══════════════════════════════════════════════

def build_fake_surface(as_of: datetime, spot: float = 2600.0) -> SVIVolSurface:
    """TODO: IBKR 接入后替换为从实时行情校准曲面的逻辑。当前用合成曲面占位。

    spot 需与价格源的标的价格保持量纲一致，否则二分法反解 25Δ 会因 forward 错配而失败。
    """
    F = spot
    slices = {
        as_of + timedelta(days=15): SVISlice(
            a=0.0023, b=0.0015, rho=-0.7, m=0.0, sigma=0.01,
            tau=15 / 365, forward=F,
        ),
        as_of + timedelta(days=45): SVISlice(
            a=0.0025, b=0.0015, rho=-0.7, m=0.0, sigma=0.012,
            tau=45 / 365, forward=F * 1.01,
        ),
        as_of + timedelta(days=90): SVISlice(
            a=0.0028, b=0.0015, rho=-0.7, m=0.0, sigma=0.015,
            tau=90 / 365, forward=F * 1.02,
        ),
    }
    return SVIVolSurface(underlying="GC", as_of=as_of, slices=slices)


def main():
    print("=== Streaming 实时分析 ===\n")
    print("[当前使用 FakePriceFeed 占位，IBKR 接入后替换]\n")

    # 初始曲面
    as_of = datetime(2027, 6, 1)
    feed = FakePriceFeed(start_price=2600.0, n_ticks=20, seed=42)
    surface = build_fake_surface(as_of, spot=feed._start_price)
    engine = IVAnalysisEngine(surface=surface, rate=0.03)

    log_returns: list[float] = []
    last_price: Optional[float] = None

    for tick in feed:
        # 更新曲面（实际接入时用真实数据校准）
        new_as_of = as_of + timedelta(minutes=tick["index"])
        new_surface = build_fake_surface(new_as_of, spot=tick["price"])
        engine.update_surface(new_surface)

        # 累积 log_returns
        # 注意：当前 FakePriceFeed 为 tick 级价格，log_returns 是 tick 级收益率。
        # 真实接入 IBKR 后，此处应替换为日度（或固定 K 线周期）收益率序列，
        # 与引擎的 annual_factor 匹配，否则指标 5/6 的 RV 计算会失真。
        if last_price is not None:
            log_returns.append(np.log(tick["price"] / last_price))
            # 仅保留最大窗口长度，防止长期运行时内存无限增长
            max_rv_window = max(IVAnalysisEngine._RV_WINDOWS)
            if len(log_returns) > max_rv_window:
                log_returns = log_returns[-max_rv_window:]
        last_price = tick["price"]

        # 分析
        snapshot = engine.analyze(
            log_returns=np.array(log_returns) if log_returns else None,
        )

        rank_str = f"{snapshot.iv_rank:.1f}" if snapshot.iv_rank is not None else "N/A"
        rr_str = f"{snapshot.rr_25:.4f}" if snapshot.rr_25 is not None else "N/A"
        print(
            f"[{tick['index']:3d}] "
            f"price={tick['price']:.2f}  "
            f"IV_30D={snapshot.atm_iv_30d:.4f}  "
            f"Rank={rank_str}  "
            f"RR25={rr_str}"
        )

    print(f"\n累计 IV 历史: {len(engine.iv_history)} 个点")
    if len(engine.iv_history) >= 5:
        print(f"IV 范围: [{min(engine.iv_history):.4f}, {max(engine.iv_history):.4f}]")


if __name__ == "__main__":
    main()
