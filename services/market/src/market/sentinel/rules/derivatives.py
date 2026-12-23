"""衍生品类规则的注册（P2 规格 4.3）。签名与注册信息在地基阶段定稿；实现各占一个模块。"""

from __future__ import annotations

from market.sentinel.registry import RuleSpec
from market.sentinel.rules.basis_extreme import basis_extreme
from market.sentinel.rules.spot_cvd_extreme import spot_cvd_extreme

__all__ = ["RULES", "basis_extreme", "spot_cvd_extreme"]

RULES: tuple[RuleSpec, ...] = (
    RuleSpec("basis_extreme", "derivatives", frozenset({"basis"}), frozenset(), basis_extreme),
    RuleSpec(
        "spot_cvd_extreme",
        "derivatives",
        frozenset({"spot_flow"}),
        frozenset({"window_h", "abs_z", "base_days", "min_base_days"}),
        spot_cvd_extreme,
    ),
)
