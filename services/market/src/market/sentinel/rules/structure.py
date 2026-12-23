"""结构类规则的注册（P2 规格 4.3）。注册信息在地基阶段定稿；每条规则的实现各占一个模块。"""

from __future__ import annotations

from market.sentinel.registry import RuleSpec
from market.sentinel.rules.box_breakout import box_breakout
from market.sentinel.rules.breakout_failed import breakout_failed
from market.sentinel.rules.pivot_confirmed import pivot_confirmed
from market.sentinel.rules.target_hit import target_hit
from market.sentinel.rules.wave_phase import wave_phase

__all__ = [
    "RULES",
    "box_breakout",
    "breakout_failed",
    "pivot_confirmed",
    "target_hit",
    "wave_phase",
]

RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        "box_breakout",
        "structure",
        frozenset({"structure"}),
        frozenset({"hot_severity_alert"}),
        box_breakout,
    ),
    RuleSpec(
        "breakout_failed", "structure", frozenset({"structure"}), frozenset(), breakout_failed
    ),
    RuleSpec("target_hit", "structure", frozenset({"structure"}), frozenset(), target_hit),
    RuleSpec("wave_phase", "structure", frozenset({"structure"}), frozenset(), wave_phase),
    RuleSpec(
        "pivot_confirmed", "structure", frozenset({"structure"}), frozenset(), pivot_confirmed
    ),
)
