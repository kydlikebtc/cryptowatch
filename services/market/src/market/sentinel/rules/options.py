"""期权类规则的注册（P2 规格 4.3）。签名与注册信息在地基阶段定稿；实现各占一个模块。"""

from __future__ import annotations

from market.sentinel.registry import RuleSpec
from market.sentinel.rules.maxpain_shift import maxpain_shift

__all__ = ["RULES", "maxpain_shift"]

RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        "maxpain_shift",
        "options",
        frozenset({"options"}),
        frozenset({"lookback_h", "tolerance_min", "mp_change_pct", "oi_change_pct"}),
        maxpain_shift,
    ),
)
