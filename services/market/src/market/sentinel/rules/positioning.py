"""持仓类规则的注册（P2 规格 4.3）。签名与注册信息在地基阶段定稿；实现各占一个模块。"""

from __future__ import annotations

from market.sentinel.registry import RuleSpec
from market.sentinel.rules.cvd_divergence import cvd_divergence
from market.sentinel.rules.divergence_confirmed import divergence_confirmed
from market.sentinel.rules.new_trap import new_trap
from market.sentinel.rules.trap_state import trap_state

__all__ = ["RULES", "cvd_divergence", "divergence_confirmed", "new_trap", "trap_state"]

RULES: tuple[RuleSpec, ...] = (
    RuleSpec("new_trap", "positioning", frozenset({"traps"}), frozenset(), new_trap),
    RuleSpec("trap_state", "positioning", frozenset({"traps"}), frozenset(), trap_state),
    RuleSpec(
        "cvd_divergence", "positioning", frozenset({"structure"}), frozenset(), cvd_divergence
    ),
    RuleSpec(
        "divergence_confirmed",
        "positioning",
        frozenset({"structure"}),
        frozenset(),
        divergence_confirmed,
    ),
)
