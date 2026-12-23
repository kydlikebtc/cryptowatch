"""`UniverseCore` 测试的公共小工具。"""

from __future__ import annotations

from typing import Any

from chain.domain import BUDGET_CATEGORIES, BudgetCategory, HlAddress
from chain.rules import HlUniverseRules
from chain.testing import (
    NOW_MS,
    default_rules,
    make_account,
    make_position,
    synthetic_address,
)
from chain.universe import BudgetState, Task
from chain.universe.core import UniverseCore

__all__ = [
    "DAY",
    "HOUR",
    "MINUTE",
    "PLENTY",
    "RULES",
    "SECOND",
    "addr",
    "new_core",
    "next_tasks",
    "poll_ok",
    "task_for",
    "tier_of",
]

RULES: HlUniverseRules = default_rules().universe
PLENTY = BudgetState(200, tuple((name, 0) for name in BUDGET_CATEGORIES), None, 1)
SECOND, MINUTE, HOUR, DAY = 1_000, 60_000, 3_600_000, 86_400_000


def new_core(
    rules: HlUniverseRules = RULES, *rows: HlAddress, now_ms: int = NOW_MS
) -> UniverseCore:
    core = UniverseCore("BTC", rules, default_rules().profiles)
    core.load(rows, (), now_ms)
    return core


def addr(index: int) -> str:
    return synthetic_address(index)


def task_for(index: int, category: BudgetCategory = "hot") -> Task:
    return Task(category, "account", addr(index), 2, 0)


def poll_ok(
    core: UniverseCore, index: int, size: float, now_ms: int = NOW_MS, category: Any = "hot"
) -> Any:
    position = make_position(index, size, ts_ms=now_ms) if size else None
    return core.complete(
        task_for(index, category), make_account(index, position, ts_ms=now_ms), now_ms
    )


def next_tasks(core: UniverseCore, now_ms: int = NOW_MS, **kwargs: Any) -> list[Task]:
    return core.next_tasks(now_ms, PLENTY, room=100, **kwargs)


def tier_of(core: UniverseCore, index: int) -> str | None:
    row = core.registry.get(addr(index))
    return None if row is None else row.tier
