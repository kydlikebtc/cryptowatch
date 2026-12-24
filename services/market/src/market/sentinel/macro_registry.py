"""宏观哨兵规则的注册：两条看经济日历，两条看日度数据（链上已实现亏损、稳定币总市值）。

它们有自己的规则文件与规则版本（见 `market.rules.macro_sentinels`），不进 `default_registry()`：
那一份必须与 `sentinels_v1.json` 恰好对上。两组规则写同一张事件表、进同一个事件流块、用同一套类别。
"""

from __future__ import annotations

from typing import Final

from market.sentinel.registry import Registry, RuleSpec, default_registry
from market.sentinel.rules.macro_reaction import macro_reaction
from market.sentinel.rules.macro_upcoming import macro_upcoming
from market.sentinel.rules.onchain_loss import onchain_loss
from market.sentinel.rules.stablecoin_shift import stablecoin_shift

__all__ = ["MACRO_RULE_IDS", "full_registry", "macro_registry"]

_SPECS: Final[tuple[RuleSpec, ...]] = (
    RuleSpec(
        "macro_upcoming",
        "market",
        frozenset({"macro"}),
        frozenset({"lead_min"}),
        macro_upcoming,
    ),
    RuleSpec(
        "macro_reaction",
        "market",
        frozenset({"macro", "bars"}),
        frozenset({"settle_min", "max_late_min", "base_days", "min_base_days"}),
        macro_reaction,
    ),
    RuleSpec(
        "onchain_loss",
        "market",
        frozenset({"macro"}),
        frozenset({"base_days", "min_base_days", "pctile", "min_usd", "max_age_days"}),
        onchain_loss,
    ),
    RuleSpec(
        "stablecoin_shift",
        "market",
        frozenset({"macro"}),
        frozenset({"change_days", "abs_pct", "publish_delay_h", "max_age_days"}),
        stablecoin_shift,
    ),
)

MACRO_RULE_IDS: Final[tuple[str, ...]] = tuple(spec.rule_id for spec in _SPECS)
"""宏观规则的标识，顺序即求值顺序。"""


def macro_registry() -> Registry:
    """全部宏观规则。"""
    return Registry(_SPECS)


def full_registry() -> Registry:
    """本服务的全部规则：`sentinels_v1.json` 那一组在前，宏观的在后。引擎按它查规则的类别。"""
    return Registry((*default_registry().specs, *_SPECS))
