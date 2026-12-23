"""系统类规则的注册（P2 规格 4.3）。签名与注册信息在地基阶段定稿；实现各占一个模块。"""

from __future__ import annotations

from market.sentinel.registry import RuleSpec
from market.sentinel.rules.data_health import data_health

__all__ = ["RULES", "data_health"]

RULES: tuple[RuleSpec, ...] = (
    RuleSpec("data_health", "system", frozenset({"health"}), frozenset({"down_min"}), data_health),
)
