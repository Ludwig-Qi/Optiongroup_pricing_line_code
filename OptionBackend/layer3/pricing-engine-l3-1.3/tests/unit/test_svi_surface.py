"""
SVI 波动率曲面单元测试。

测试策略：
- Fixture 用合成 SVISlice，不依赖 parquet 数据。
- 用 SVI 公式手算验证引擎输出。
- 硬数学测试：w(k) 公式直接计算 vs vol()、ρ=0 对称性、偏斜方向。
- 目前 0 覆盖，这是整个系统的数学核心模块。
- 切片数不同的曲面插值已在 test_iv_analysis.py 中充分覆盖，此处不重复。
"""

import math
import pytest
import numpy as np
from datetime import datetime

from src.models.svi import SVISlice


# ═══════════════════════════════════════════════
# Fixtures
# ═══════════════════════════════════════════════

@pytest.fixture
def as_of():
    """
    基准日期（2027-06-01）。

    为什么用未来日期？
    → 保证所有切片到期日不早于 as_of，避免 τ≤0 触发参数校验失败。
    """
    return datetime(2027, 6, 1)


@pytest.fixture
def sample_slice(as_of):
    """
    标准 SVISlice（a=0.0025, b=0.002, ρ=0.0, m=0.0, σ=0.012, τ=30/365, F=100）。

    为什么这些参数？
    → a 控制 ATM 方差水平（~0.0025 → ATM IV ~17%）、b 控制 wings 曲率、
      ρ=0 保证平坦 smile、σ 控制曲率平滑度。
    """
    return SVISlice(
        a=0.0025, b=0.002, rho=0.0, m=0.0, sigma=0.012,
        tau=30 / 365, forward=100.0,
    )


@pytest.fixture
def skewed_slice(as_of):
    """
    负偏斜 SVISlice（ρ=-0.7），其余参数同 sample_slice。

    为什么需要这个？
    → ρ<0 意味着 put wing（k<0）的 IV 高于 call wing（k>0），
      这是市场最常见的偏斜形态。用来验证 vol(k) 的偏斜方向。
    """
    return SVISlice(
        a=0.0025, b=0.002, rho=-0.7, m=0.0, sigma=0.012,
        tau=30 / 365, forward=100.0,
    )


# ═══════════════════════════════════════════════
# TestSVISliceCore
# ═══════════════════════════════════════════════

class TestSVISliceCore:
    """
    测试 SVISlice 的核心数学计算。

    用 SVI 解析公式手算，独立验证引擎的 vol() / atm_vol() / total_variance() 输出。
    """

    def test_atm_vol_from_formula(self, sample_slice):
        """
        测试1：手算 w(0)/τ 验证 atm_vol。

        SVI 公式：w(k) = a + b × [ρ×(k-m) + √((k-m)² + σ²)]
        ATM（k=0）：w(0) = a + b × [ρ×(-m) + √(m² + σ²)]
        atm_iv = √(w(0) / τ)

        为什么这个测试是 SVI 的核心恒等式？
        → 用数学定义直接计算，不走引擎代码路径。
        → 如果 atm_vol() 的结果与手算不一致，说明公式实现有 bug。

        测试逻辑：
        1. 用切片参数手算 w(0) 和 expected_iv
        2. 调用 slice.atm_vol()
        3. 断言两者在 1e-12 容差内一致
        """
        s = sample_slice
        w0 = s.a + s.b * (s.rho * (0 - s.m) + math.sqrt((0 - s.m)**2 + s.sigma**2))
        expected_iv = math.sqrt(w0 / s.tau)

        actual = s.atm_vol()
        assert actual == pytest.approx(expected_iv, rel=1e-12), \
            f"手算 ATM IV={expected_iv:.10f}，引擎返回 {actual:.10f}"

    def test_flat_smile_vol_symmetric(self, sample_slice):
        """
        测试2：ρ=0 时 vol(k) = vol(-k)，波动率微笑对称。

        为什么这个测试很重要？
        → ρ=0 意味着 SVI 参数化中无偏斜项，w(k) 只依赖 √((k-m)²+σ²)。
        → 当 m=0 时，w(k) = a + b×√(k²+σ²)，显然是 k 的偶函数。
        → 这是 SVI 的基本对称性——如果不对称，说明核心计算有 bug。

        测试逻辑：
        1. 取 5 组正负 k 对（±0.1, ±0.2, ±0.3, ±0.5, ±1.0）
        2. 断言每对 vol(k) == vol(-k)
        """
        s = sample_slice
        for abs_k in [0.1, 0.2, 0.3, 0.5, 1.0]:
            vol_plus = s.vol(abs_k)
            vol_minus = s.vol(-abs_k)
            assert vol_plus == pytest.approx(vol_minus, rel=1e-12), \
                f"ρ=0 时 vol(+{abs_k})={vol_plus:.10f} 应等于 vol(-{abs_k})={vol_minus:.10f}"

    def test_negative_skew_put_wing_higher(self, skewed_slice):
        """
        测试3：ρ<0 时 put wing（k<0）波动率高于 call wing（k>0）。

        为什么这个测试很重要？
        → ρ<0 是市场最常见的偏斜形态：OTM put 比 OTM call 贵。
        → 验证引擎能正确反映偏斜方向。

        测试逻辑：
        1. 用 ρ=-0.7 的偏斜切片
        2. 取 5 组 k>0 vs k<0
        3. 断言 vol(-k) > vol(+k)
        """
        s = skewed_slice
        for abs_k in [0.1, 0.2, 0.3, 0.5, 1.0]:
            vol_put_wing = s.vol(-abs_k)
            vol_call_wing = s.vol(abs_k)
            assert vol_put_wing > vol_call_wing, \
                f"ρ=-0.7 时 vol(-{abs_k})={vol_put_wing:.6f} 应 > vol(+{abs_k})={vol_call_wing:.6f}"

    def test_total_variance_positive(self, sample_slice, skewed_slice):
        """
        测试4：w(k) 对任意 k 始终 > 0（方差必须为正）。

        为什么这个测试很重要？
        → w(k) ≤ 0 意味着方差非正，√(w/τ) 会返回 0 或 NaN。
        → 对于合理参数，w(k) 应该始终为正——这是 SVI 参数化的基本约束。

        测试逻辑：
        1. 在 k ∈ [-2, 2] 范围均匀采样 100 个点
        2. 分别测试平坦切片和偏斜切片
        3. 断言所有 w(k) > 0
        """
        ks = np.linspace(-2.0, 2.0, 100)
        for slc in [sample_slice, skewed_slice]:
            w = slc.total_variance(ks)
            assert np.all(w > 0), \
                f"w(k) 必须全部 > 0，但 min(w) = {np.min(w):.6e}"

    def test_invalid_params_raise(self, as_of):
        """
        测试5：非法 SVI 参数抛 ValueError。

        b<0、ρ>1、σ≤0、τ≤0 都应该在构造时被拦截。

        为什么这个测试很重要？
        → 参数校验是数据质量的最后防线。如果非法参数能悄悄通过，
          后续 vol() 可能返回无意义的数值。

        测试逻辑：
        1. b=-1 → ValueError
        2. ρ=2 → ValueError
        3. σ=0 → ValueError
        4. τ=0 → ValueError
        """
        base = dict(a=0.0025, b=0.002, rho=0.0, m=0.0, sigma=0.012,
                    tau=30/365, forward=100.0)

        with pytest.raises(ValueError):
            SVISlice(**{**base, 'b': -1.0})
        with pytest.raises(ValueError):
            SVISlice(**{**base, 'rho': 2.0})
        with pytest.raises(ValueError):
            SVISlice(**{**base, 'sigma': 0.0})
        with pytest.raises(ValueError):
            SVISlice(**{**base, 'tau': 0.0})
