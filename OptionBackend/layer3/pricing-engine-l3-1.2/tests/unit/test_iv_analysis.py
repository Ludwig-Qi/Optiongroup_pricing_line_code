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
    # 用未来日期，避免 QuantLib 认为期权已到期
    return datetime(2027, 6, 1)


@pytest.fixture
def sample_surface(as_of):
    """含 3 个到期日的 SVIVolSurface（平坦 smile，rho=0，ATM IV≈17%，小 b 避免翅膀膨胀）。"""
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
    """负偏斜曲面：rho=-0.7, m=0→put wing IV更高→rr_25<0。小b保证翅膀不过度膨胀。"""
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
    """只有一个到期日的曲面（边界情况）。b=0.015 保证 25Δ 在 K∈[0.3F, 3F] 内可收敛。"""
    slices = {
        as_of + timedelta(days=30): SVISlice(
            a=0.0015, b=0.015, rho=-0.3, m=0.0, sigma=0.015,
            tau=30 / 365, forward=100.0,
        ),
    }
    return SVIVolSurface(underlying="GC", as_of=as_of, slices=slices)


@pytest.fixture
def engine(sample_surface):
    return IVAnalysisEngine(surface=sample_surface, rate=0.03)


@pytest.fixture
def sample_log_returns():
    """100 天模拟对数收益。"""
    np.random.seed(42)
    return np.random.normal(0.0005, 0.015, size=100)


# ═══════════════════════════════════════════════
# TestInit
# ═══════════════════════════════════════════════

class TestInit:
    def test_construct_defaults(self, sample_surface):
        engine = IVAnalysisEngine(surface=sample_surface)
        assert engine.surface is sample_surface
        assert engine.iv_history == []

    def test_construct_custom_rate(self, sample_surface):
        engine = IVAnalysisEngine(surface=sample_surface, rate=0.05)

    def test_update_surface(self, engine, sample_surface):
        engine.update_surface(sample_surface)
        assert engine.surface is sample_surface

    def test_iv_history_is_copy(self, engine):
        """iv_history 返回副本，不暴露内部引用。"""
        engine.analyze()
        hist = engine.iv_history
        hist.append(999.0)
        assert 999.0 not in engine.iv_history


# ═══════════════════════════════════════════════
# Test30DATMIV
# ═══════════════════════════════════════════════

class Test30DATMIV:
    def test_returns_positive(self, engine):
        snapshot = engine.analyze()
        assert isinstance(snapshot.atm_iv_30d, float)
        assert snapshot.atm_iv_30d > 0

    def test_history_accumulates(self, engine):
        for _ in range(5):
            engine.analyze()
        assert len(engine.iv_history) == 5

    def test_max_history_truncates(self, sample_surface):
        engine = IVAnalysisEngine(surface=sample_surface, max_history=3)
        for _ in range(5):
            engine.analyze()
        assert len(engine.iv_history) == 3

    def test_single_expiry(self, single_slice_surface):
        engine = IVAnalysisEngine(surface=single_slice_surface)
        snapshot = engine.analyze()
        assert snapshot.atm_iv_30d > 0


# ═══════════════════════════════════════════════
# TestIVRank
# ═══════════════════════════════════════════════

class TestIVRank:
    def test_cold_start_returns_none(self, engine):
        snapshot = engine.analyze()
        assert snapshot.iv_rank is None
        assert snapshot.iv_percentile is None
        assert snapshot.iv_zscore is None

    def test_warmup_returns_values(self, engine):
        for _ in range(6):
            engine.analyze()
        snapshot = engine.analyze()
        assert snapshot.iv_rank is not None
        assert 0 <= snapshot.iv_rank <= 100
        assert snapshot.iv_percentile is not None
        assert 0 <= snapshot.iv_percentile <= 100

    def test_force_partial_two_points(self, sample_surface):
        engine = IVAnalysisEngine(surface=sample_surface)
        engine.analyze()
        engine.analyze()
        snapshot = engine.analyze(force_partial=True)
        assert snapshot.iv_rank is not None


# ═══════════════════════════════════════════════
# TestATMTermStructure
# ═══════════════════════════════════════════════

class TestATMTermStructure:
    def test_default_tenors(self, engine):
        snapshot = engine.analyze()
        assert len(snapshot.atm_term_structure) == 8
        assert set(snapshot.atm_term_structure.keys()) == set(
            IVAnalysisEngine._TENORS_DAYS
        )

    def test_custom_tenors(self, sample_surface):
        engine = IVAnalysisEngine(surface=sample_surface)
        custom = engine._compute_atm_term_structure(
            sample_surface, tenors=(10, 30, 60)
        )
        assert set(custom.keys()) == {10, 30, 60}
        for v in custom.values():
            assert v > 0

    def test_all_positive(self, engine):
        snapshot = engine.analyze()
        for v in snapshot.atm_term_structure.values():
            assert v > 0


# ═══════════════════════════════════════════════
# TestSmileSkew
# ═══════════════════════════════════════════════

class TestSmileSkew:
    def test_flat_smile_rr_near_zero(self, sample_surface):
        """rho=0 的平价 smile，RR25 应接近 0。"""
        engine = IVAnalysisEngine(surface=sample_surface)
        s = engine.analyze()
        assert s.rr_25 is not None
        assert abs(s.rr_25) < 0.1

    def test_negative_skew_rr_negative(self, skewed_surface):
        """负偏斜曲面（put wing 更贵）→ rr_25 为负。"""
        engine = IVAnalysisEngine(surface=skewed_surface)
        s = engine.analyze()
        assert s.rr_25 is not None
        assert s.rr_25 < 0

    def test_bf25_positive(self, engine):
        """Butterfly 通常为正（两翼高于 ATM）。"""
        s = engine.analyze()
        assert s.bf_25 is not None
        assert s.bf_25 > 0

    def test_smile_curve_100_points(self, engine):
        s = engine.analyze()
        c = s.smile_curve
        assert c is not None
        assert len(c["log_moneyness"]) == 100
        assert len(c["iv"]) == 100
        assert c["log_moneyness"][0] < 0 < c["log_moneyness"][-1]

    def test_single_slice_smile(self, single_slice_surface):
        engine = IVAnalysisEngine(surface=single_slice_surface)
        s = engine.analyze()
        assert s.smile_curve is not None
        assert s.rr_25 is not None


# ═══════════════════════════════════════════════
# TestIVvsRV
# ═══════════════════════════════════════════════

class TestIVvsRV:
    def test_without_log_returns(self, engine):
        s = engine.analyze()
        assert s.iv_rv_spreads is None
        assert s.iv_rv_ratios is None

    def test_with_log_returns(self, engine, sample_log_returns):
        s = engine.analyze(log_returns=sample_log_returns)
        assert s.iv_rv_spreads is not None
        assert len(s.iv_rv_spreads) == 5
        for w in (5, 10, 20, 30, 60):
            assert w in s.iv_rv_spreads


# ═══════════════════════════════════════════════
# TestVolCone
# ═══════════════════════════════════════════════

class TestVolCone:
    def test_without_log_returns(self, engine):
        s = engine.analyze()
        assert s.vol_cone is None
        assert s.cone_position is None

    def test_with_log_returns(self, engine, sample_log_returns):
        s = engine.analyze(log_returns=sample_log_returns)
        assert s.vol_cone is not None
        assert len(s.vol_cone) == 6
        for h in (5, 10, 20, 30, 60, 90):
            assert h in s.vol_cone
        assert s.cone_position is not None

    def test_percentiles_ordered(self, engine, sample_log_returns):
        s = engine.analyze(log_returns=sample_log_returns)
        for h in (5, 10, 20, 30, 60, 90):
            keys = sorted(s.vol_cone[h].keys())
            for i in range(len(keys) - 1):
                assert (
                    s.vol_cone[h][keys[i]]
                    <= s.vol_cone[h][keys[i + 1]] + 1e-10
                )


# ═══════════════════════════════════════════════
# TestAnalyzeUnified
# ═══════════════════════════════════════════════

class TestAnalyzeUnified:
    def test_all_indicators(self, engine, sample_log_returns):
        s = engine.analyze(log_returns=sample_log_returns)
        assert s.atm_iv_30d > 0
        assert s.atm_term_structure
        assert s.smile_curve is not None
        assert s.rr_25 is not None
        assert s.bf_25 is not None
        assert s.iv_rv_spreads is not None
        assert s.vol_cone is not None

    def test_partial_data(self, engine):
        """只传曲面，指标5/6 为 None，其他正常。"""
        s = engine.analyze()
        assert s.atm_iv_30d > 0
        assert s.atm_term_structure
        assert s.smile_curve is not None
        assert s.iv_rv_spreads is None
        assert s.vol_cone is None

    def test_frozen_immutable(self, engine):
        s = engine.analyze()
        with pytest.raises(Exception):
            s.atm_iv_30d = 0.5

    def test_metadata(self, engine):
        s = engine.analyze()
        assert s.underlying == "GC"
        assert isinstance(s.as_of, datetime)


# ═══════════════════════════════════════════════
# TestEdgeCases
# ═══════════════════════════════════════════════

class TestEdgeCases:
    def test_empty_log_returns(self, engine):
        s = engine.analyze(log_returns=np.array([]))
        assert s.iv_rv_spreads is None
        assert s.vol_cone is None

    def test_single_slice_all_good(self, single_slice_surface):
        engine = IVAnalysisEngine(surface=single_slice_surface)
        s = engine.analyze()
        assert s.atm_iv_30d > 0
        assert s.atm_term_structure
        assert s.smile_curve is not None

    def test_update_surface_mid_analysis(self, sample_surface, skewed_surface):
        """切换曲面后指标4 使用新曲面。"""
        engine = IVAnalysisEngine(surface=sample_surface)
        engine.analyze()
        engine.update_surface(skewed_surface)
        s2 = engine.analyze()
        assert s2.rr_25 is not None
        assert s2.rr_25 < 0  # 偏斜曲面 put wing 更贵
