"""calc/hl 测试共用的小工具：默认规则、取日志、紧凑的仓位构造。"""

from __future__ import annotations

from typing import Any, Final

import pytest

from chain.domain import HlTag, HlTier, TrackedPosition
from chain.rules import FreshnessRules, HlCalcRules, ProfileRules
from chain.testing import NOW_MS, default_rules, make_position, make_tracked

_ALL: Final = default_rules()
RULES: Final[HlCalcRules] = _ALL.hl_calc
PROFILE_RULES: Final[ProfileRules] = _ALL.profiles
FRESHNESS: Final[FreshnessRules] = _ALL.universe.freshness_s
PRICE: Final = 97_405.0
HOUR_MS: Final = 3_600_000
SECOND_MS: Final = 1_000


def tracked(
    index: int,
    size: float,
    entry: float = PRICE,
    liq: float | None = None,
    *,
    tier: HlTier = "hot",
    tag: HlTag | None = None,
    is_whale: bool = False,
    age_s: float = 0,
) -> TrackedPosition:
    """第 index 个合成地址的仓位；`age_s` 是距最近一次轮询成功的秒数。"""
    position = make_position(index, size, entry, liq_price=liq, mark_price=PRICE)
    ok_ms = NOW_MS - round(age_s * SECOND_MS)
    return make_tracked(position, tier=tier, tag=tag, is_whale=is_whale, last_ok_ms=ok_ms)


def logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    """某个日志事件的全部上下文，按发生顺序。"""
    return [vars(r).get("ctx", {}) for r in caplog.records if r.getMessage() == event]
