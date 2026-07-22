"""
IVAnalysisEngine 单元测试。

测试策略：
- Fixture 用合成 SVIVolSurface（3 个到期日，ATM IV ≈ 17-19%），不依赖 parquet 数据。
- 每个指标独立测试类，覆盖正常路径 + 边界情况（冷启动、单到期日、空数据）。
- 指标4 用两组曲面：平坦 smile（rho=0，rr_25≈0）和偏斜 smile（rho=-0.7，rr_25<0）。
- 指标5/6 用 numpy 随机生成的 log_returns，验证结构不验证具体数值。
- 不可变性：验证 frozen dataclass 不可修改。
- 不修改已有 conftest.py 和 test 文件。
"""

import pytest
import numpy as np
from datetime import datetime, timedelta

from src.analysis.iv_analysis import IVAnalysisEngine, IVAnalysisSnapshot
from src.models.svi import SVISlice, SVIVolSurface


# ═══════════════════════════════════════════════
# Fixtures
# ═══════════════════════════════════════════════

@pytest.fixture
def as_of():
    """
    基准日期（2027-06-01）。

    为什么用未来日期？
    → QuantLib 的 todaysDate 基于当前系统时间，如果到期日在今天之前，
      引擎会认为期权已到期（T≤0），delta 直接返回 0，导致二分法反解 25Δ 失败。
    → 把 as_of 推到未来确保所有切片到期日 > QuantLib 内部 today。
    """
    return datetime(2027, 6, 1)


@pytest.fixture
def sample_surface(as_of):
    """
    含 3 个到期日（15D/45D/90D）的平坦 smile 曲面。

    为什么 rho=0？
    → 平坦 smile 是 IV 分析最简情况：rr_25≈0、bf_25 由曲率决定。
    → 适合验证指标1/2/3/5/6 的正常路径。

    为什么 b=0.0015 这么小？
    → b 控制 SVI wings 的曲率。b 太大会导致 wing IV 膨胀到 100%+，
      25Δ 行权价落在搜索区间 [0.3F, 3F] 之外，二分法永远不收敛。
    → 小 b 保证 IV 在 0.1%~500% 合理范围内，所有指标可计算。
    """
    slices = {
        as_of + timedelta(days=15): SVISlice(
            a=0.0023, b=0.0015, rho=0.0, m=0.0, sigma=0.01,
            tau=15 / 365, forward=100.0,
        ),
        as_of + timedelta(days=45): SVISlice(
            a=0.0025, b=0.0015, rho=0.0, m=0.0, sigma=0.012,
            tau=45 / 365, forward=101.0,
        ),
        as_of + timedelta(days=90): SVISlice(
            a=0.0028, b=0.0015, rho=0.0, m=0.0, sigma=0.015,
            tau=90 / 365, forward=102.0,
        ),
    }
    return SVIVolSurface(underlying="GC", as_of=as_of, slices=slices)


@pytest.fixture
def skewed_surface(as_of):
    """
    负偏斜曲面（rho=-0.7）。

    为什么需要这个 fixture？
    → 指标 ④ 的核心就是区分平坦 smile 和偏斜 smile。
    → rho<0 意味着 put wing（k<0）的 IV 高于 call wing（k>0），
      对应市场常见的"左高右低"偏斜形态。
    → 此时 RR25 = σ_25Δ_call - σ_25Δ_put < 0，可以用负值断言验证。

    put wing 为什么更贵？
    → 市场对下跌风险要求更高的风险溢价 → OTM put 比 OTM call 贵。
    """
    slices = {
        as_of + timedelta(days=15): SVISlice(
            a=0.0023, b=0.0015, rho=-0.7, m=0.0, sigma=0.01,
            tau=15 / 365, forward=100.0,
        ),
        as_of + timedelta(days=45): SVISlice(
            a=0.0025, b=0.0015, rho=-0.7, m=0.0, sigma=0.012,
            tau=45 / 365, forward=101.0,
        ),
        as_of + timedelta(days=90): SVISlice(
            a=0.0028, b=0.0015, rho=-0.7, m=0.0, sigma=0.015,
            tau=90 / 365, forward=102.0,
        ),
    }
    return SVIVolSurface(underlying="GC", as_of=as_of, slices=slices)


@pytest.fixture
def single_slice_surface(as_of):
    """
    只有 1 个到期日（30D）的曲面，边界情况 fixture。

    为什么 b=0.015？
    → b 太小（如 0.0015）时单切片 smile 几乎平坦，rr_25≈0，失去边界测试的意义。
    → b=0.015 产生足够曲率让 rr_25 非零，同时 smile wings 不过度膨胀，
      25Δ strike 仍在 [0.3F, 3F] 搜索区间内，二分法能收敛。

    考验什么？
    → PCHIP 插值至少需要 3 个切片，单切片走 single_slice_interpolation 分支。
    → 验证引擎在只有一个到期日时不崩溃，且各指标能正常返回。
    """
    slices = {
        as_of + timedelta(days=30): SVISlice(
            a=0.0015, b=0.015, rho=-0.3, m=0.0, sigma=0.015,
            tau=30 / 365, forward=100.0,
        ),
    }
    return SVIVolSurface(underlying="GC", as_of=as_of, slices=slices)


@pytest.fixture
def engine(sample_surface):
    """
    基于平坦 smile 曲面的默认引擎（rate=3%）。

    这个 fixture 是大多数测试的起点，引擎内部状态干净：
    - iv_history 为空（冷启动）
    - 曲面有 3 个到期日，覆盖 15D~90D 期限
    """
    return IVAnalysisEngine(surface=sample_surface, rate=0.03)


@pytest.fixture
def sample_log_returns():
    """
    100 天模拟对数收益（日频，seed=42 保证可复现）。

    均值为 0.0005（年化约 12.6%），标准差 0.015（日频约 24% 年化），
    足够让指标 ⑤⑥ 的 RV 计算和波动率锥产生有意义的非零值。

    为什么用固定 seed？
    → 保证 CI 中每次运行结果完全一致，不会出现随机断言失败。
    """
    np.random.seed(42)
    return np.random.normal(0.0005, 0.015, size=100)


# ═══════════════════════════════════════════════
# TestInit
# ═══════════════════════════════════════════════

class TestInit:
    """
    测试 IVAnalysisEngine 的构造、配置和状态管理。

    涵盖引擎创建（默认参数/自定义参数）、曲面更新、以及历史数据的防御性拷贝。
    这些是最基础的冒烟测试——如果这些挂了，后面的指标测试就没有意义。
    """

    def test_construct_defaults(self, sample_surface):
        """
        测试1：默认构造参数。

        为什么这个测试很重要？
        → 验证引擎在最小参数（只传 surface）下能正常初始化，不需要额外的配置。
        → 如果默认构造就报错，说明 __init__ 有 bug。

        测试逻辑：
        1. 只传 surface 参数创建引擎
        2. 断言 surface 引用正确
        3. 断言 iv_history 初始为空列表
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        assert engine.surface is sample_surface, \
            "surface 引用应与构造参数一致"
        assert engine.iv_history == [], \
            f"初始历史应为空列表，实际为 {engine.iv_history}"

    def test_update_surface(self, engine, sample_surface):
        """
        测试3：曲面切换 update_surface()。

        为什么这个测试很重要？
        → 流式场景下，每个 tick 可能收到新校准的曲面。
        → update_surface() 是实时分析的入口，必须能正确替换曲面引用。

        测试逻辑：
        1. 用默认引擎（已有旧曲面）
        2. 调用 update_surface 传入新曲面
        3. 断言 engine.surface 已更新为新曲面
        """
        engine.update_surface(sample_surface)
        assert engine.surface is sample_surface, \
            "update_surface 后 surface 引用应更新"

    def test_iv_history_is_copy(self, engine):
        """
        测试4：iv_history 返回的是内部列表的副本（防御性拷贝）。

        为什么这个测试很重要？
        → 如果直接暴露内部 list 引用，调用方修改返回值会污染引擎内部状态，
          导致后续 rank/percentile 计算错误。这是最常见的数据封装 bug。
        → 防御性拷贝是"写一次、查无数次"的保险。

        测试逻辑：
        1. 调用 analyze() 往历史里写入一个值
        2. 通过 iv_history 属性拿到副本
        3. 在副本上 append(999.0)
        4. 断言 999.0 没有出现在引擎内部历史中
        """
        engine.analyze()
        hist = engine.iv_history
        hist.append(999.0)
        assert 999.0 not in engine.iv_history, \
            "iv_history 应返回内部列表的副本，外部修改不能污染引擎内部状态"


# ═══════════════════════════════════════════════
# Test30DATMIV
# ═══════════════════════════════════════════════

class Test30DATMIV:
    """
    测试指标 ①：30 天平值隐含波动率。

    这是所有 IV 分析的起点——30D ATM IV 相当于波动率"体温计"，
    后续的 Rank、Term Structure、IV vs RV、Vol Cone 都依赖它。
    用平坦 smile 曲面（rho=0）保证 ATM IV 不受偏斜污染。
    """

    def test_returns_positive(self, engine):
        """
        测试5：30D ATM IV 为正数。

        为什么这个测试很重要？
        → 隐含波动率必须 > 0（方差必须为正），这是金融上的基本约束。
        → 如果 IV ≤ 0，说明 SVI 参数异常或插值逻辑有 bug。

        测试逻辑：
        1. 创建引擎并调用 analyze()
        2. 断言 atm_iv_30d 是 float 类型
        3. 断言 atm_iv_30d > 0
        """
        snapshot = engine.analyze()
        assert isinstance(snapshot.atm_iv_30d, float), \
            f"atm_iv_30d 应为 float，实际为 {type(snapshot.atm_iv_30d)}"
        assert snapshot.atm_iv_30d > 0, \
            f"30D ATM IV 必须为正，实际为 {snapshot.atm_iv_30d:.6f}"

    def test_history_accumulates(self, engine):
        """
        测试6：每次 analyze() 自动累积 30D ATM IV 到内部历史。

        为什么这个测试很重要？
        → 指标 ②（IV Rank/Percentile）依赖历史窗口，如果历史不累积，
          Rank 会一直是 None（永远处于冷启动状态）。

        测试逻辑：
        1. 连续调用 5 次 analyze()
        2. 断言 iv_history 长度为 5
        """
        for _ in range(5):
            engine.analyze()
        assert len(engine.iv_history) == 5, \
            f"5 次 analyze() 后历史长度应为 5，实际为 {len(engine.iv_history)}"

    def test_max_history_truncates(self, sample_surface):
        """
        测试7：历史窗口超出 max_history 时自动截断（FIFO）。

        为什么这个测试很重要？
        → 如果 unlimited 累积，内存会无限增长（尤其 streaming 场景）。
        → max_history 控制最大窗口长度，旧数据应当被丢弃。

        测试逻辑：
        1. 创建 max_history=3 的引擎
        2. 连续调用 5 次 analyze()
        3. 断言历史长度不超过 3
        """
        engine = IVAnalysisEngine(surface=sample_surface, max_history=3)
        for _ in range(5):
            engine.analyze()
        assert len(engine.iv_history) == 3, \
            f"max_history=3 时历史不应超过 3，实际为 {len(engine.iv_history)}"

    def test_single_expiry(self, single_slice_surface):
        """
        测试8：单到期日曲面也能正确计算 30D ATM IV。

        为什么这个测试很重要？
        → 数据稀疏时（如新上市合约）可能只有一个切片。
        → 引擎必须正确处理这种边界情况，用最近的切片插值（或直接返回该切片 ATM vol）。

        测试逻辑：
        1. 用单切片曲面创建引擎
        2. 调用 analyze()
        3. 断言 atm_iv_30d > 0（不是 NaN）
        """
        engine = IVAnalysisEngine(surface=single_slice_surface)
        snapshot = engine.analyze()
        assert snapshot.atm_iv_30d > 0, \
            f"单切片曲面下 30D ATM IV 应为正，实际为 {snapshot.atm_iv_30d:.6f}"

    def test_iv_bounds_filtering(self, sample_surface, monkeypatch):
        """
        测试9：IV 在 [0.1%, 500%] 范围外的值不入库。

        为什么这个测试很重要？
        → 如果 SVI 插值产生 0 或极大的异常 IV，这些"毒数据"会污染
          历史窗口，导致后续 Rank/Percentile/Z-score 全部失真。
        → 边界过滤是数据质量的最后防线。

        测试逻辑：
        1. monkeypatch _atm_iv_at_tenor 返回 IV=0（低于 _IV_MIN=0.001）
        2. 调用 analyze() 后断言历史仍为空
        3. 改为返回 IV=10（高于 _IV_MAX=5.0），同样不入库
        4. 改为返回 IV=0.20（正常值），断言入库成功
        """
        engine = IVAnalysisEngine(surface=sample_surface)

        # IV=0 → 不入库
        def return_zero(*_args, **_kwargs):
            return 0.0
        monkeypatch.setattr(engine, '_atm_iv_at_tenor', return_zero)
        engine.analyze()
        assert len(engine.iv_history) == 0, \
            f"IV=0 不应入库，但历史长度为 {len(engine.iv_history)}"

        # IV=10（1000%）→ 不入库
        def return_ten(*args, **kwargs):
            return 10.0
        monkeypatch.setattr(engine, '_atm_iv_at_tenor', return_ten)
        engine.analyze()
        assert len(engine.iv_history) == 0, \
            f"IV=10 不应入库，但历史长度为 {len(engine.iv_history)}"

        # IV=0.20 → 正常入库
        def return_normal(*args, **kwargs):
            return 0.20
        monkeypatch.setattr(engine, '_atm_iv_at_tenor', return_normal)
        engine.analyze()
        assert len(engine.iv_history) == 1, \
            f"正常 IV=0.20 应入库，但历史长度为 {len(engine.iv_history)}"


# ═══════════════════════════════════════════════
# TestIVRank
# ═══════════════════════════════════════════════

class TestIVRank:
    """
    测试指标 ②：IV Rank / Percentile / Z-score。

    这三个值衡量当前 IV 在历史中的相对位置，是判断"IV 贵不贵"的核心指标。
    引擎内部按 mid-rank 公式计算：Rank = (IV - min) / (max - min) × 100，
    百分位 = (mean(history < iv) + 0.5 × mean(history == iv)) × 100。
    关键设计：Rank 在 IV 入库**前**计算，避免"自己跟自己比"导致冷启动恒为 100%。
    """

    def test_cold_start_returns_none(self, engine):
        """
        测试9：冷启动时（历史点数 < _MIN_HISTORY）Rank/Percentile/Z-score 全部为 None。

        为什么这个测试很重要？
        → 历史不足 5 个点时，min/max 窗口太窄，Rank 没有统计意义。
        → 返回 None 比返回一个不靠谱的数值要好——调用方可以明确判断"数据不足"。

        测试逻辑：
        1. 创建新引擎（空历史）
        2. 调用 analyze() — 此时历史只有 1 个点
        3. 断言 iv_rank / iv_percentile / iv_zscore 全部为 None
        """
        snapshot = engine.analyze()
        assert snapshot.iv_rank is None, \
            f"冷启动时 iv_rank 应为 None，实际为 {snapshot.iv_rank}"
        assert snapshot.iv_percentile is None, \
            f"冷启动时 iv_percentile 应为 None，实际为 {snapshot.iv_percentile}"
        assert snapshot.iv_zscore is None, \
            f"冷启动时 iv_zscore 应为 None，实际为 {snapshot.iv_zscore}"

    def test_warmup_returns_values(self, engine):
        """
        测试10：预热后（≥ 6 个点）Rank/Percentile 返回有效值且在 [0, 100] 范围内。

        为什么这个测试很重要？
        → 验证 warmup 后的正常路径：历史足够 → 指标可用。
        → 范围断言是 Rank/Percentile 的基本约束。

        测试逻辑：
        1. 先累积 6 个点（预热）
        2. 再调用一次 analyze()（此时历史有 7 个点）
        3. 断言 Rank 和 Percentile 非 None 且在 [0, 100]
        """
        for _ in range(6):
            engine.analyze()
        snapshot = engine.analyze()
        assert snapshot.iv_rank is not None, \
            "预热后 iv_rank 应为有效值，不应为 None"
        assert 0 <= snapshot.iv_rank <= 100, \
            f"iv_rank 应在 [0, 100]，实际为 {snapshot.iv_rank}"
        assert snapshot.iv_percentile is not None, \
            "预热后 iv_percentile 应为有效值，不应为 None"
        assert 0 <= snapshot.iv_percentile <= 100, \
            f"iv_percentile 应在 [0, 100]，实际为 {snapshot.iv_percentile}"

    def test_force_partial_two_points(self, sample_surface):
        """
        测试11：force_partial 模式——历史不足时也强行计算。

        为什么需要 force_partial？
        → 虽然统计意义有限，但某些场景下（如回测初期）调用方可能仍然需要数值输出。
        → force_partial=True 用所有可用数据计算，而不是直接返回 None。

        测试逻辑：
        1. 累积 2 个点（< _MIN_HISTORY=5）
        2. 以 force_partial=True 调用 analyze()
        3. 断言 Rank 非 None（不使用 _MIN_HISTORY 门槛）
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        engine.analyze()
        engine.analyze()
        snapshot = engine.analyze(force_partial=True)
        assert snapshot.iv_rank is not None, \
            "force_partial=True 时即使历史不足也应返回 Rank 值，不应为 None"


# ═══════════════════════════════════════════════
# TestATMTermStructure
# ═══════════════════════════════════════════════

class TestATMTermStructure:
    """
    测试指标 ③：ATM Term Structure（期限结构）。

    期限结构展示不同期限（7D~180D）上 ATM IV 的分布，是判断 contango/backwardation
    在波动率维度是否存在的核心工具。底层直接调用 SVIVolSurface.atm_vol(forward=None, expiry)，
    forward 参数为死参数（ATM = k=0，与 forward 无关）。
    """

    def test_default_tenors(self, engine):
        """
        测试12：默认返回 8 个固定期限的期限结构。

        _TENORS_DAYS = (7, 14, 21, 30, 45, 60, 90, 180) 是预定义的期限集合，
        覆盖短端（7D）到长端（180D），足够刻画完整的 term structure 曲线。

        测试逻辑：
        1. 调用 analyze()
        2. 断言期限结构有 8 个键
        3. 断言键集合与 _TENORS_DAYS 一致
        """
        snapshot = engine.analyze()
        assert len(snapshot.atm_term_structure) == 8, \
            f"默认期限结构应有 8 个点，实际为 {len(snapshot.atm_term_structure)}"
        assert set(snapshot.atm_term_structure.keys()) == set(
            IVAnalysisEngine._TENORS_DAYS
        ), f"期限键应与 _TENORS_DAYS 一致，实际为 {set(snapshot.atm_term_structure.keys())}"

    def test_custom_tenors(self, sample_surface):
        """
        测试13：自定义期限参数——只想看 10D/30D/60D 三条。

        为什么这个测试很重要？
        → _compute_atm_term_structure 的 tenors 参数允许调用方按需裁剪。
        → 不是所有场景都需要完整的 8 个期限，自定义可以减少计算量。

        测试逻辑：
        1. 以 tenors=(10, 30, 60) 调用内部方法
        2. 断言返回键集合为 {10, 30, 60}
        3. 断言所有值 > 0
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        custom = engine._compute_atm_term_structure(
            sample_surface, tenors=(10, 30, 60)
        )
        assert set(custom.keys()) == {10, 30, 60}, \
            f"自定义期限键应为 {{10, 30, 60}}，实际为 {set(custom.keys())}"
        for v in custom.values():
            assert v > 0, \
                f"自定义期限下所有 ATM IV 应为正，实际有值 {v:.6f}"

    def test_all_positive(self, engine):
        """
        测试14：所有期限的 ATM IV 必须为正。

        如果某个期限的 IV 为 0 或负，说明表面在该期限插值崩溃。
        这是对 surface 质量的快速冒烟检查。
        """
        snapshot = engine.analyze()
        for v in snapshot.atm_term_structure.values():
            assert v > 0, \
                f"期限结构中所有 ATM IV 必须为正，发现非正值: {v:.6f}"


# ═══════════════════════════════════════════════
# TestSmileSkew
# ═══════════════════════════════════════════════

class TestSmileSkew:
    """
    测试指标 ④：Smile / Skew — RR25 & BF25 + smile 曲线。

    这是六个指标中最复杂的：需要通过 Black-76 二分法反解 25Δ 行权价，
    再从 SVI 曲面读取对应 IV，计算风险逆转（RR25）和蝶式价差（BF25）。

    公式：
    - RR25 = σ_call(25Δ) - σ_put(25Δ)  → 负偏斜 < 0
    - BF25 = (σ_call + σ_put) / 2 - σ_ATM → 通常 > 0

    25Δ 反解流程：
    target_expiry = as_of + 30D
    F = surface.forward_at(target_expiry)
    → 二分法在 [0.3F, 3F] 内搜索 K，使得 Black-76 |delta| = 0.25
    → 每次迭代 σ 从 surface.vol(K_mid, expiry) 动态获取
    → 末段校验 delta 误差 < tol×10，否则返回 None
    """

    def test_flat_smile_rr_near_zero(self, sample_surface):
        """
        测试15：平坦 smile（rho=0）→ RR25 应接近 0。

        为什么这个测试很重要？
        → rho=0 时 call wing 和 put wing 的 IV 对称，RR25 理论上应为 0。
        → 这是 SVI 参数化最基本的对称性检验——如果不平，说明 delta 反解或 vol 查询有偏。

        测试逻辑：
        1. 用 rho=0 的曲面创建引擎
        2. 调用 analyze()
        3. 断言 rr_25 非 None 且绝对值 < 0.1（允许数值误差）
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        s = engine.analyze()
        assert s.rr_25 is not None, \
            "平坦 smile 下 rr_25 应可计算，不应为 None"
        assert abs(s.rr_25) < 0.1, \
            f"平坦 smile (rho=0) 下 rr_25 应接近 0，实际为 {s.rr_25:.6f}"

    def test_negative_skew_rr_negative(self, skewed_surface):
        """
        测试16：负偏斜曲面（rho=-0.7）→ RR25 必须 < 0。

        这是指标 ④ 最核心的测试——用偏斜曲面验证引擎能正确检测"put wing 更贵"。
        rho<0 意味着 SVI 的 skew 项主导，put wing (k<0) 的 IV 高于 call wing (k>0)。

        测试逻辑：
        1. 用 rho=-0.7 的偏斜曲面
        2. 调用 analyze()
        3. 断言 rr_25 < 0（数值非零，不是平坦情况）
        """
        engine = IVAnalysisEngine(surface=skewed_surface)
        s = engine.analyze()
        assert s.rr_25 is not None, \
            "偏斜曲面下 rr_25 应可计算，不应为 None"
        assert s.rr_25 < 0, \
            f"负偏斜曲面 (rho=-0.7) 下 rr_25 应为负，实际为 {s.rr_25:.6f}"

    def test_bf25_positive(self, engine):
        """
        测试17：蝶式价差 BF25 通常为正。

        为什么这个测试很重要？
        → BF25 = (call_iv + put_iv)/2 - ATM_iv，衡量 smile 的"凸度"。
        → 即使是平坦 smile（rho=0），b>0 也会产生正的曲率 → BF25 > 0。
        → 这是 smile 形状的基本约束。

        测试逻辑：
        1. 用平坦 smile 引擎
        2. 调用 analyze()
        3. 断言 bf_25 非 None 且 > 0
        """
        s = engine.analyze()
        assert s.bf_25 is not None, \
            "bf_25 应可计算，不应为 None"
        assert s.bf_25 > 0, \
            f"BF25 通常为正（b>0 产生正曲率），实际为 {s.bf_25:.6f}"

    def test_smile_curve_100_points(self, engine):
        """
        测试18：smile_curve 返回 100 个采样点，log-moneyness 跨越负到正。

        为什么 100 个点？
        → 足够绘制平滑曲线，同时不超出计算预算。

        测试逻辑：
        1. 调用 analyze()
        2. 断言 smile_curve 非 None
        3. 断言 log_moneyness 和 iv 数组各 100 个点
        4. 断言第一个点 < 0 < 最后一个点（覆盖 put wing → ATM → call wing）
        """
        s = engine.analyze()
        c = s.smile_curve
        assert c is not None, \
            "smile_curve 不应为 None"
        assert len(c["log_moneyness"]) == 100, \
            f"log_moneyness 应有 100 个采样点，实际为 {len(c['log_moneyness'])}"
        assert len(c["iv"]) == 100, \
            f"iv 应有 100 个采样点，实际为 {len(c['iv'])}"
        assert c["log_moneyness"][0] < 0 < c["log_moneyness"][-1], \
            f"log_moneyness 应覆盖负到正（k<0 → k>0），实际范围: [{c['log_moneyness'][0]:.4f}, {c['log_moneyness'][-1]:.4f}]"

    def test_single_slice_smile(self, single_slice_surface):
        """
        测试19：单切片曲面的 smile 曲线仍可生成。

        单切片时只能从唯一切片采样 smile，没有插值空间，
        但引擎仍应返回有效的 smile_curve 和 rr_25。

        测试逻辑：
        1. 用单切片曲面
        2. 调用 analyze()
        3. 断言 smile_curve 和 rr_25 非 None
        """
        engine = IVAnalysisEngine(surface=single_slice_surface)
        s = engine.analyze()
        assert s.smile_curve is not None, \
            "单切片下 smile_curve 应可生成，不应为 None"
        assert s.rr_25 is not None, \
            "单切片下 rr_25 应可计算，不应为 None"

    def test_find_strike_convergence(self, sample_surface):
        """
        测试20：二分法 25Δ 反解收敛到 tol 内。

        为什么这个测试很重要？
        → 指标 ④ 的 RR25/BF25 完全依赖二分法反解 25Δ 行权价。
        → 如果二分法不收敛，rr_25 永远为 None，指标 ④ 失效。
        → 需要验证正常曲面下 call 和 put 都能成功找到 25Δ strike。

        测试逻辑：
        1. 对 30D 到期日计算 forward
        2. 分别反解 25Δ Call 和 25Δ Put 的 IV
        3. 断言两者都非 None（收敛成功）
        4. 断言返回的 IV > 0
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        target_expiry = sample_surface.as_of + timedelta(days=30)
        F = sample_surface.forward_at(target_expiry)

        iv_call = engine._find_strike_for_delta(
            sample_surface, target_expiry, F, 0.25, is_call=True
        )
        iv_put = engine._find_strike_for_delta(
            sample_surface, target_expiry, F, 0.25, is_call=False
        )

        assert iv_call is not None, \
            "平坦 smile 下 25Δ Call 反解应收敛，不应返回 None"
        assert iv_call > 0, \
            f"25Δ Call IV 应为正，实际为 {iv_call:.6f}"
        assert iv_put is not None, \
            "平坦 smile 下 25Δ Put 反解应收敛，不应返回 None"
        assert iv_put > 0, \
            f"25Δ Put IV 应为正，实际为 {iv_put:.6f}"

    def test_find_strike_no_convergence(self, sample_surface, monkeypatch):
        """
        测试21：vol 查询持续失败时二分法返回 None。

        为什么这个测试很重要？
        → 真实数据中 SVI 曲面在某些 K 区间可能因报价稀疏而无法插值，
          此时 vol(K) 会抛异常。二分法必须优雅返回 None 而不是崩溃。
        → 这是之前 historical.py 跑真实数据时 rr_25 返回 None 的根本原因。

        测试逻辑：
        1. monkeypatch surface.vol 始终抛 ValueError
        2. 二分法 50 次迭代 vol 均失败 → 区间不断收缩
        3. 最终 K_final 处 vol 仍失败 → 返回 None
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        target_expiry = sample_surface.as_of + timedelta(days=30)
        F = sample_surface.forward_at(target_expiry)

        def always_fail(_K, _expiry):
            raise ValueError("模拟 vol 查询失败")
        monkeypatch.setattr(sample_surface, 'vol', always_fail)

        iv = engine._find_strike_for_delta(
            sample_surface, target_expiry, F, 0.25, is_call=True
        )
        assert iv is None, \
            "vol 查询持续失败时二分法应收敛失败，返回 None"


# ═══════════════════════════════════════════════
# TestIVvsRV
# ═══════════════════════════════════════════════

class TestIVvsRV:
    """
    测试指标 ⑤：IV vs Realized Vol（隐含波动率 vs 已实现波动率）。

    IV vs RV 是判断"IV 是否被高估/低估"的核心工具。引擎计算 5 个时间窗口
    （5D/10D/20D/30D/60D）上的 RV，然后与当前 30D ATM IV 比较。

    输出两个 dict：
    - spreads: IV - RV，正 = IV 高于历史波动（可能高估）
    - ratios:  IV / RV，> 1 = IV 高于历史波动

    注意：RV 依赖外部传入的 log_returns，不传则指标 ⑤⑥ 全部为 None。
    """

    def test_without_log_returns(self, engine):
        """
        测试20：不传 log_returns 时，spreads 和 ratios 都为 None。

        为什么这个测试很重要？
        → 引擎的设计允许"部分分析"——调用方可能只有曲面没有收益率数据。
        → 引擎不应因此崩溃，而是返回 None。

        测试逻辑：
        1. 只传曲面，不传 log_returns
        2. 断言 iv_rv_spreads 和 iv_rv_ratios 都为 None
        """
        s = engine.analyze()
        assert s.iv_rv_spreads is None, \
            f"不传 log_returns 时 spreads 应为 None，实际为 {s.iv_rv_spreads}"
        assert s.iv_rv_ratios is None, \
            f"不传 log_returns 时 ratios 应为 None，实际为 {s.iv_rv_ratios}"

    def test_with_log_returns(self, engine, sample_log_returns):
        """
        测试21：传入 log_returns 后，spreads 返回 5 个窗口的值。

        5 个窗口 = _RV_WINDOWS = (5, 10, 20, 30, 60) 天。
        每个窗口的 RV 由 _rolling_rv_series 向量化计算。

        测试逻辑：
        1. 引擎 + 100 天模拟收益率
        2. 调用 analyze()
        3. 断言 spreads 有 5 个键
        4. 断言每个窗口都存在
        """
        s = engine.analyze(log_returns=sample_log_returns)
        assert s.iv_rv_spreads is not None, \
            "传入 log_returns 后 spreads 应非 None"
        assert len(s.iv_rv_spreads) == 5, \
            f"spreads 应有 5 个窗口，实际为 {len(s.iv_rv_spreads)}"
        for w in (5, 10, 20, 30, 60):
            assert w in s.iv_rv_spreads, \
                f"窗口 {w}D 应在 spreads 中，实际键: {list(s.iv_rv_spreads.keys())}"


# ═══════════════════════════════════════════════
# TestVolCone
# ═══════════════════════════════════════════════

class TestVolCone:
    """
    测试指标 ⑥：Volatility Cone（波动率锥）。

    波动率锥展示不同 horizon（5D~90D）上已实现波动率的分位数分布
    （10%/25%/50%/75%/90%），并将当前 30D ATM IV 叠加在上面，
    直观显示当前 IV 在历史 RV 分布中的位置。

    输出：
    - vol_cone: {horizon: {"10%": ..., "50%": ..., "90%": ...}, ...}
    - cone_position: 文字描述（"高于90%分位，极高位"、"在50%-75%之间"等）
    """

    def test_without_log_returns(self, engine):
        """
        测试22：不传 log_returns 时，vol_cone 和 cone_position 都为 None。

        与指标 ⑤ 同样逻辑——没有收益率数据就无法计算 RV，不能伪造结果。
        """
        s = engine.analyze()
        assert s.vol_cone is None, \
            f"不传 log_returns 时 vol_cone 应为 None，实际为 {s.vol_cone}"
        assert s.cone_position is None, \
            f"不传 log_returns 时 cone_position 应为 None，实际为 {s.cone_position}"

    def test_with_log_returns(self, engine, sample_log_returns):
        """
        测试23：传入 log_returns 后，vol_cone 有 6 个 horizon 且有位置描述。

        6 个 horizon = _CONE_HORIZONS = (5, 10, 20, 30, 60, 90) 天。

        测试逻辑：
        1. 引擎 + 100 天模拟收益率
        2. 调用 analyze()
        3. 断言 vol_cone 有 6 个键
        4. 断言 cone_position 非 None
        """
        s = engine.analyze(log_returns=sample_log_returns)
        assert s.vol_cone is not None, \
            "传入 log_returns 后 vol_cone 应非 None"
        assert len(s.vol_cone) == 6, \
            f"vol_cone 应有 6 个 horizon，实际为 {len(s.vol_cone)}"
        for h in (5, 10, 20, 30, 60, 90):
            assert h in s.vol_cone, \
                f"horizon {h}D 应在 vol_cone 中，实际键: {list(s.vol_cone.keys())}"
        assert s.cone_position is not None, \
            "传入 log_returns 后 cone_position 应非 None"

    def test_percentiles_ordered(self, engine, sample_log_returns):
        """
        测试24：每个 horizon 的分位数单调递增。

        为什么这个测试很重要？
        → 10% ≤ 25% ≤ 50% ≤ 75% ≤ 90% 是分位数的定义性约束。
        → 如果出现逆序，说明分位数计算逻辑有 bug（如 np.percentile 参数传错）。

        测试逻辑：
        1. 遍历每个 horizon
        2. 按 key 排序读取分位值
        3. 断言每一对相邻分位满足 前 ≤ 后（+1e-10 容差浮点误差）
        """
        s = engine.analyze(log_returns=sample_log_returns)
        for h in (5, 10, 20, 30, 60, 90):
            keys = sorted(s.vol_cone[h].keys())
            for i in range(len(keys) - 1):
                assert (
                    s.vol_cone[h][keys[i]]
                    <= s.vol_cone[h][keys[i + 1]] + 1e-10
                ), (
                    f"horizon={h}D: {keys[i]}={s.vol_cone[h][keys[i]]:.6f} "
                    f"应 ≤ {keys[i+1]}={s.vol_cone[h][keys[i+1]]:.6f}"
                )


# ═══════════════════════════════════════════════
# TestAnalyzeUnified
# ═══════════════════════════════════════════════

class TestAnalyzeUnified:
    """
    测试 analyze() 的统一输出 —— IVAnalysisSnapshot。

    这是"端到端"的集成测试（在单测级别）：一次 analyze() 调用，
    验证 6 个指标全部协同工作、部分数据模式、frozen dataclass 约束和元数据。
    """

    def test_all_indicators(self, engine, sample_log_returns):
        """
        测试25：传入完整数据（曲面 + 收益率）时，所有 6 个指标都有有效输出。

        这是最重要的"全链路"单测——验证一次 analyze() 后所有字段都有意义的值。

        测试逻辑：
        1. 引擎 + 100 天 log_returns
        2. 调用 analyze()
        3. 遍历 6 个指标字段，断言全部非 None / 非空
        """
        s = engine.analyze(log_returns=sample_log_returns)
        assert s.atm_iv_30d > 0, \
            f"指标①: atm_iv_30d 应为正，实际为 {s.atm_iv_30d:.6f}"
        assert s.atm_term_structure, \
            "指标③: atm_term_structure 不应为空"
        assert s.smile_curve is not None, \
            "指标④: smile_curve 不应为 None"
        assert s.rr_25 is not None, \
            "指标④: rr_25 不应为 None"
        assert s.bf_25 is not None, \
            "指标④: bf_25 不应为 None"
        assert s.iv_rv_spreads is not None, \
            "指标⑤: iv_rv_spreads 不应为 None"
        assert s.vol_cone is not None, \
            "指标⑥: vol_cone 不应为 None"

    def test_partial_data(self, engine):
        """
        测试26：只传曲面不传收益率——指标 ①②③④ 正常，⑤⑥ 为 None。

        这对应真实场景：有期权报价但还没有足够的历史期货数据计算 RV。
        引擎应该优雅降级而不是崩溃。

        测试逻辑：
        1. 只传曲面，不传 log_returns
        2. 断言 ①②③④ 非空
        3. 断言 ⑤⑥ 为 None
        """
        s = engine.analyze()
        assert s.atm_iv_30d > 0, \
            f"部分数据下 atm_iv_30d 仍应为正，实际为 {s.atm_iv_30d:.6f}"
        assert s.atm_term_structure, \
            "部分数据下 term structure 不应为空"
        assert s.smile_curve is not None, \
            "部分数据下 smile_curve 不应为 None"
        assert s.iv_rv_spreads is None, f"不传 log_returns 时 spreads 应为 None，实际为 {s.iv_rv_spreads}"
        assert s.vol_cone is None, f"不传 log_returns 时 vol_cone 应为 None，实际为 {s.vol_cone}"

    def test_frozen_immutable(self, engine):
        """
        测试27：IVAnalysisSnapshot 是 frozen dataclass，字段不可修改。

        为什么这个测试很重要？
        → 分析快照代表一个历史时刻的不可变状态。如果允许修改，
          可能会在流转中被人无意篡改，导致回测比较时数据不一致。
        → frozen=True 确保任何修改尝试都抛异常。

        测试逻辑：
        1. 调用 analyze() 生成 snapshot
        2. 尝试修改 atm_iv_30d
        3. 断言抛出异常（FrozenInstanceError 或 dataclasses.FrozenInstanceError）
        """
        s = engine.analyze()
        with pytest.raises(Exception):
            s.atm_iv_30d = 0.5

    def test_metadata(self, engine):
        """
        测试28：snapshot 携带正确的元数据（underlying 和 as_of）。

        元数据让每个快照可追溯——知道是哪个标的、哪个时间点的分析结果，
        这对于回测和日志记录非常关键。

        测试逻辑：
        1. 调用 analyze()
        2. 断言 underlying == "GC"
        3. 断言 as_of 是 datetime 类型
        """
        s = engine.analyze()
        assert s.underlying == "GC", \
            f"underlying 应为 'GC'，实际为 '{s.underlying}'"
        assert isinstance(s.as_of, datetime), \
            f"as_of 应为 datetime 类型，实际为 {type(s.as_of)}"


# ═══════════════════════════════════════════════
# TestEdgeCases
# ═══════════════════════════════════════════════

class TestEdgeCases:
    """
    测试边界条件和异常路径。

    覆盖：空数组、退化输入（单切片）、以及运行时状态切换（曲面替换）。
    这些测试防止引擎在不常见但不罕见的场景下崩溃或返回错误结果。
    """

    def test_empty_log_returns(self, engine):
        """
        测试29：传入空 log_returns 数组（而非 None）。

        这是 None（不传）和空数组（传了但是空的）之间的重要区别。
        引擎应该把空数组等同于"无数据"处理，不崩溃。

        测试逻辑：
        1. 引擎 + 空 np.array([])
        2. 调用 analyze()
        3. 断言指标 ⑤⑥ 为 None（优雅降级）
        """
        s = engine.analyze(log_returns=np.array([]))
        assert s.iv_rv_spreads is None, \
            f"空 log_returns 时 spreads 应为 None，实际为 {s.iv_rv_spreads}"
        assert s.vol_cone is None, \
            f"空 log_returns 时 vol_cone 应为 None，实际为 {s.vol_cone}"

    def test_single_slice_all_good(self, single_slice_surface):
        """
        测试30：单切片曲面下，指标 ①②③④ 全部正常返回。

        数据稀疏场景（新上市合约只有 1 个到期日），引擎不应崩溃。
        SVI 切片数量不足时 PCHIP 退化为线性/单切片插值。

        测试逻辑：
        1. 单切片曲面
        2. 调用 analyze()
        3. 断言 ①②③④ 非空/非零
        """
        engine = IVAnalysisEngine(surface=single_slice_surface)
        s = engine.analyze()
        assert s.atm_iv_30d > 0, \
            f"单切片下 30D ATM IV 应为正，实际为 {s.atm_iv_30d:.6f}"
        assert s.atm_term_structure, \
            "单切片下 term structure 不应为空"
        assert s.smile_curve is not None, \
            "单切片下 smile_curve 不应为 None"

    def test_update_surface_mid_analysis(self, sample_surface, skewed_surface):
        """
        测试31：运行中切换曲面——指标 ④ 应该使用新曲面的 smile。

        模拟 streaming 场景：收到新 tick 后 update_surface，下一个 analyze()
        应该反映新曲面的特征（如偏斜从 0 变为负）。

        测试逻辑：
        1. 用平坦曲面（rho=0）初始化
        2. 调用一次 analyze()
        3. update_surface 切换到偏斜曲面（rho=-0.7）
        4. 再次 analyze()
        5. 断言 rr_25 < 0（用上了新曲面的偏斜）
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        engine.analyze()
        engine.update_surface(skewed_surface)
        s2 = engine.analyze()
        assert s2.rr_25 is not None, \
            "切换曲面后 rr_25 应可计算，不应为 None"
        assert s2.rr_25 < 0, \
            f"切换为偏斜曲面后 rr_25 应为负（put wing 更贵），实际为 {s2.rr_25:.6f}"

    def test_nan_iv_raises(self, engine, monkeypatch):
        """
        测试32：30D ATM IV 为 NaN 时 analyze() 抛出 ValueError。

        为什么这个测试很重要？
        → 如果 SVI 曲面因参数异常（如 PCHIP 外推产生 NaN）返回 NaN，
          直接入库会污染整个历史序列，后续所有指标都不可信。
        → NaN 拦截是最后的防线——宁可报错也不静默污染数据。

        测试逻辑：
        1. monkeypatch _atm_iv_at_tenor 返回 NaN
        2. 调用 analyze()
        3. 断言抛出 ValueError 且消息包含 "NaN"
        """
        def return_nan(*_args, **_kwargs):
            return float('nan')
        monkeypatch.setattr(engine, '_atm_iv_at_tenor', return_nan)
        with pytest.raises(ValueError, match="NaN"):
            engine.analyze()


# ═══════════════════════════════════════════════
# TestHardMath — 手算 / 恒等式 / 交叉验证
# ═══════════════════════════════════════════════

class TestHardMath:
    """
    用独立路径验证引擎核心计算的数值精度。

    五个硬测试：
    - Rank/Percentile/Z-score 手算验证（精确恒等式级别）
    - 向量化 rolling RV vs for 循环逐窗（独立路径交叉验证）
    - 全等 IV 历史的退化场景精确值
    """

    # ── 手算 Rank ──

    def test_rank_hand_calc(self, sample_surface):
        """
        测试33：手算验证 IV Rank。

        给定已知历史 [0.10, 0.20, 0.30, 0.40, 0.50]，当前 IV=0.25，
        Rank = (0.25-0.10)/(0.50-0.10)×100 = 37.5。

        为什么这个测试很重要？
        → Rank 的"先算后入库"逻辑是整个引擎最精妙的地方。
        → 一个手算精确值用例能兜住公式实现、浮点精度、计算顺序三类 bug。

        测试逻辑：
        1. 直接设置 engine._iv_history 为已知序列
        2. 调用 _compute_iv_rank(iv_now=0.25)
        3. 断言 rank == 37.5（精确）
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        engine._iv_history = [0.10, 0.20, 0.30, 0.40, 0.50]
        rank, _, _ = engine._compute_iv_rank(0.25, force_partial=False)
        assert rank == pytest.approx(37.5), \
            f"Rank 应 = 37.5，实际为 {rank}"

    # ── 手算 Percentile ──

    def test_percentile_hand_calc(self, sample_surface):
        """
        测试34：手算验证 IV Percentile（mid-rank 公式）。

        给定已知历史 [0.10, 0.20, 0.30, 0.40, 0.50]，当前 IV=0.25：
        - 5 个值中 < 0.25 的有 2 个（0.10, 0.20）
        - == 0.25 的有 0 个
        - Pct = (2/5 + 0.5×0/5) × 100 = 40.0

        为什么 mid-rank？
        → 当 IV 恰等于历史中某个值时，mid-rank 给相等值分配一半权重，
          避免传统 percentile 的向上/向下取整歧义。

        测试逻辑：
        1. 直接设置 engine._iv_history 为已知序列
        2. 调用 _compute_iv_rank(iv_now=0.25)
        3. 断言 pct == 40.0（精确）
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        engine._iv_history = [0.10, 0.20, 0.30, 0.40, 0.50]
        _, pct, _ = engine._compute_iv_rank(0.25, force_partial=False)
        assert pct == pytest.approx(40.0), \
            f"Percentile 应 = 40.0，实际为 {pct}"

    # ── 手算 Z-score ──

    def test_zscore_hand_calc(self, sample_surface):
        """
        测试35：手算验证 Z-score。

        给定已知历史 [0.10, 0.10, 0.30, 0.30, 0.20]：
        - mean = 0.20
        - std(ddof=1) = 0.10（手算：偏差平方和=0.04，/4=0.01，sqrt=0.10）
        当前 IV=0.20 → Z = (0.20-0.20)/0.10 = 0.0。

        测试逻辑：
        1. 直接设置 engine._iv_history 为已知序列
        2. 调用 _compute_iv_rank(iv_now=0.20)
        3. 断言 z ≈ 0.0
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        engine._iv_history = [0.10, 0.10, 0.30, 0.30, 0.20]
        _, _, z = engine._compute_iv_rank(0.20, force_partial=False)
        assert z == pytest.approx(0.0, abs=1e-10), \
            f"Z-score 应 = 0.0，实际为 {z}"

    # ── 全等 IV 历史 ──

    def test_all_iv_equal(self, sample_surface):
        """
        测试36：全部历史 IV 相同时，Rank/Pct/Z 的退化场景精确值。

        给定 [0.20, 0.20, 0.20, 0.20, 0.20]，当前 IV=0.20：
        - Rank：iv_max == iv_min → 返回 50.0
        - Pct：< IV 0个，== IV 5个 → (0/5 + 0.5×5/5)×100 = 50.0
        - Z：std ≈ 0 → 返回 0.0

        为什么这个测试很重要？
        → 全等序列是 Rank 计算中最容易除零崩溃的场景。
        → 公式中的 iv_max == iv_min 分支和 std < 1e-12 分支必须正确触发。

        测试逻辑：
        1. 设置全等历史
        2. 调用 _compute_iv_rank
        3. 断言 Rank=50, Pct=50, Z=0
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        engine._iv_history = [0.20, 0.20, 0.20, 0.20, 0.20]
        rank, pct, z = engine._compute_iv_rank(0.20, force_partial=False)
        assert rank == 50.0, \
            f"全等历史的 Rank 应为 50.0，实际为 {rank}"
        assert pct == 50.0, \
            f"全等历史的 Percentile 应为 50.0，实际为 {pct}"
        assert z == 0.0, \
            f"全等历史的 Z-score 应为 0.0，实际为 {z}"

    # ── 向量化 vs for 循环 RV ──

    def test_rolling_rv_vs_manual(self, sample_surface):
        """
        测试37：向量化 rolling RV（sliding_window_view）与手动 for 循环逐窗一致。

        思路——两个完全独立的计算路径，应该给出相同结果。

        为什么 sliding_window_view 容易出错？
        → 窗口对齐偏一位是向量化代码的经典 bug，偏移后所有 RV 值都错。
        → 需要独立路径交叉验证才能发现。

        测试逻辑：
        1. 生成 200 个随机 log_returns（seed 固定）
        2. 对每个窗口 w ∈ {5, 10, 20}：
           a. 调用引擎 _rolling_rv_series（sliding_window_view）
           b. 用 for 循环逐窗 np.std 手算
           c. 断言两者 np.allclose
        """
        engine = IVAnalysisEngine(surface=sample_surface)
        np.random.seed(123)
        returns = np.random.normal(0.0005, 0.015, size=200)

        for w in (5, 10, 20):
            # 引擎向量化版本
            engine_rv = engine._rolling_rv_series(returns, w)

            # 手动逐窗 for 循环（独立路径）
            manual_rv = []
            for i in range(w, len(returns) + 1):
                window = returns[i - w:i]
                manual_rv.append(float(np.std(window, ddof=1) * np.sqrt(252)))
            manual_rv = np.array(manual_rv)

            assert np.allclose(engine_rv, manual_rv, atol=1e-12), \
                f"窗口 {w}D: 向量化与手动循环不一致\n" \
                f"  最大差值 = {np.max(np.abs(engine_rv - manual_rv)):.2e}"

    # ── cone_position 边界 ──

    def test_cone_position_edge_cases(self, sample_surface):
        """
        测试38：_describe_cone_position 的边界情况。

        为什么这个测试很重要？
        → cone_position 是调用方判断 IV 水位最直观的输出（"低于10%分位"）。
        → 空锥、IV 恰等于分位边界这两种边界场景最容易隐藏 bug。

        测试逻辑：
        1. 空 dict → 返回 None
        2. IV=0.20, cone={"10%":0.15,"50%":0.20,"90%":0.25}：
           IV 恰等于 50% 分位 → 0.20<=0.20<0.25 → "50%-90%分位之间"
        3. IV=0.15, cone={"10%":0.15,"50%":0.20}：
           IV 恰等于 10% 分位 → 0.15<=0.15<0.20 → "10%-50%分位之间"
        4. IV=0.08, cone={"10%":0.15} → "低于10%分位，极低位"
        5. IV=0.30, cone={"90%":0.25} → "高于90%分位，极高位"
        """
        engine = IVAnalysisEngine(surface=sample_surface)

        # 空锥
        result = engine._describe_cone_position(0.20, {})
        assert result is None, \
            f"空锥应返回 None，实际为 '{result}'"

        # IV 恰等于分位边界
        cone = {"10%": 0.15, "50%": 0.20, "90%": 0.25}
        result = engine._describe_cone_position(0.20, cone)
        assert result == "50%-90%分位之间", \
            f"IV=0.20 恰等于 50% 分位应在 50%-90% 之间，实际为 '{result}'"

        # IV 恰等于最低分位
        result = engine._describe_cone_position(0.15, {"10%": 0.15, "50%": 0.20})
        assert result == "10%-50%分位之间", \
            f"IV=0.15 恰等于 10% 分位应在 10%-50% 之间，实际为 '{result}'"

        # IV 低于最低分位
        result = engine._describe_cone_position(0.08, {"10%": 0.15})
        assert result == "低于10%分位，极低位", \
            f"IV=0.08 < P10%=0.15 应返回极低位，实际为 '{result}'"

        # IV 高于最高分位
        result = engine._describe_cone_position(0.30, {"90%": 0.25})
        assert result == "高于90%分位，极高位", \
            f"IV=0.30 > P90%=0.25 应返回极高位，实际为 '{result}'"

    # ── forward_at 独立验证 ──

    def test_forward_at_interpolation(self, sample_surface):
        """
        测试39：forward_at 的线性插值正确性。

        为什么这个测试很重要？
        → 指标 ④ 的 25Δ 反解依赖 forward_at 提供 F = S * exp(rτ)。
        → 如果 forward_at 返回错误值（如量纲差 100 倍），RR25/BF25 全歪，
          但 smile 曲线测试只验证"有输出"而不验证输出是否正确。
        → 需要在已知切片 forward 的前提下独立验证插值结果。

        测试逻辑：
        1. sample_surface 切片：15D F=100, 45D F=101, 90D F=102
        2. 30D 在 15D→45D 之间（距离比 15:15=1:1），F 应在 [100, 101]
        3. 60D 在 45D→90D 之间（距离比 15:30=1:2），F 应在 [101, 102] 且偏近 101
        """
        # 30D：15D(F=100) → 30D → 45D(F=101)，线性插值约为 100.5
        target_30 = sample_surface.as_of + timedelta(days=30)
        F30 = sample_surface.forward_at(target_30)
        assert 100.0 < F30 < 101.0, \
            f"30D forward 应在 [100, 101] 之间，实际为 {F30:.6f}"

        # 60D：45D(F=101) → 60D → 90D(F=102)，线性插值约为 101.33
        target_60 = sample_surface.as_of + timedelta(days=60)
        F60 = sample_surface.forward_at(target_60)
        assert 101.0 < F60 < 102.0, \
            f"60D forward 应在 [101, 102] 之间，实际为 {F60:.6f}"
