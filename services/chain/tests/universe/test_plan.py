"""调度纯函数：优先级、配额、到期顺序、让路与确定性。"""

from __future__ import annotations

import math
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from chain.domain import BUDGET_CATEGORIES, BudgetCategory, HlAddress
from chain.rules import HlUniverseRules
from chain.testing import NOW_MS, default_rules, make_address_row, synthetic_address
from chain.universe import BudgetState, QueueState, Task, plan

RULES: HlUniverseRules = default_rules().universe
HOT_MS, WARM_MS, TAIL_MS = 120_000, 600_000, 1_800_000


def _budget(available: float = 200, *, factor: float = 1, **spent: int) -> BudgetState:
    by_name: tuple[tuple[BudgetCategory, int], ...] = tuple(
        (name, spent.get(name, 0)) for name in BUDGET_CATEGORIES
    )
    return BudgetState(available, by_name, None, factor)


def _addr(*indexes: int) -> tuple[str, ...]:
    return tuple(synthetic_address(i) for i in indexes)


def _run(
    addresses: Sequence[HlAddress] = (),
    budget: BudgetState | None = None,
    rules: HlUniverseRules = RULES,
    **queues: Any,
) -> list[Task]:
    return plan(NOW_MS, addresses, budget or _budget(), QueueState(**queues), rules)


def _ago(index: int, ms: int, tier: Any = "hot", **fields: Any) -> HlAddress:
    return make_address_row(index, tier=tier, last_polled_ms=NOW_MS - ms, **fields)


def test_categories_come_out_in_priority_order() -> None:
    rows = [_ago(1, TAIL_MS, "tail"), _ago(2, WARM_MS, "warm"), _ago(3, HOT_MS), _ago(4, 0)]
    tasks = _run(
        rows, events=_addr(10), probes=_addr(11), profiles=_addr(12), census=_addr(13)
    )  # fmt: skip
    assert [(t.category, t.kind, t.cost) for t in tasks] == [
        ("event", "account", 2),
        ("hot", "account", 2),
        ("probe", "account", 2),
        ("warm", "account", 2),
        ("profile", "fills", 20),
        ("tail", "account", 2),
        ("cold", "account", 2),
    ]
    assert tasks[1].due_ms == NOW_MS
    assert tasks[0].due_ms == 0


def test_custom_priority_is_honoured() -> None:
    order = ("cold", "tail", "profile", "warm", "probe", "hot", "event")
    rules = RULES.model_copy(
        update={"budget": RULES.budget.model_copy(update={"priority": order})}
    )  # fmt: skip
    tasks = _run([_ago(3, HOT_MS)], rules=rules, events=_addr(10), census=_addr(13))
    assert [t.category for t in tasks] == ["cold", "hot", "event"]


def test_only_due_addresses_oldest_first_ties_by_address() -> None:
    fresh = _ago(1, HOT_MS - 1)
    never = make_address_row(2)
    same = sorted([_ago(3, HOT_MS + 5), _ago(4, HOT_MS + 5)], key=lambda r: r.address)
    older = _ago(5, HOT_MS + 9_000)
    tasks = _run([fresh, same[1], never, same[0], older])
    expected = [never, older, same[0], same[1]]
    assert [t.address for t in tasks] == [r.address for r in expected]
    assert [t.due_ms for t in tasks] == [0, NOW_MS - 9_000, NOW_MS - 5, NOW_MS - 5]


def test_quota_counts_what_was_spent_in_the_last_minute() -> None:
    rows = [_ago(i, WARM_MS, "warm") for i in range(50)]
    assert len(_run(rows, _budget(warm=200))) == 20
    assert len(_run(rows, _budget(warm=239))) == 0
    assert len(_run(rows, _budget(factor=0.5, warm=90))) == 15


def test_hot_borrows_what_the_other_categories_leave() -> None:
    """热层配额用完而额度还闲着：先给热层，再给普查；半速期间不借。"""
    rows = [_ago(i, HOT_MS) for i in range(30)]
    tasks = _run(rows, _budget(70, hot=300), events=_addr(90), census=_addr(91))
    assert Counter(t.category for t in tasks) == {"event": 1, "hot": 30, "cold": 1}
    assert [tasks[0].category, tasks[-1].category] == ["event", "cold"]
    tail = [_ago(i, TAIL_MS, "tail") for i in range(50, 60)]
    tasks = _run([*rows, *tail], _budget(30, hot=300))
    assert Counter(t.category for t in tasks) == {"tail": 10, "hot": 5}
    assert len(_run(rows, _budget(factor=0.5, hot=120))) == 15


def test_top_positions_stay_fresh_with_hundreds_of_tagged_addresses() -> None:
    """热层 300 个大仓位加 250 个带标签的小仓位：最大的 300 个始终在 180 秒之内。"""
    rows = [_ago(i, i * 400, btc_ntl_usd=1e9 - i * 1e6 if i < 300 else 1e3) for i in range(550)]
    grants: deque[tuple[int, int]] = deque()
    level, worst = 200.0, 0
    for now_ms in range(NOW_MS, NOW_MS + 900_000, 2_000):
        level = min(200.0, level + 2 * RULES.budget.rate_per_s)
        while grants and grants[0][0] <= now_ms - 60_000:
            grants.popleft()
        state = _budget(level, hot=sum(cost for _, cost in grants))
        tasks = plan(now_ms, rows, state, QueueState(), RULES)
        level -= sum(task.cost for task in tasks)
        grants.extend((now_ms, task.cost) for task in tasks)
        done = {task.address for task in tasks}
        rows = [replace(r, last_polled_ms=now_ms) if r.address in done else r for r in rows]
        if now_ms > NOW_MS + 300_000:
            worst = max(worst, *(now_ms - (r.last_polled_ms or 0) for r in rows[:300]))
    assert worst <= RULES.freshness_s.hot * 1000


def test_probe_quota_also_respects_the_per_minute_count() -> None:
    probe = RULES.probe.model_copy(update={"max_per_min": 3})
    rules = RULES.model_copy(update={"probe": probe})
    tasks = _run(rules=rules, probes=_addr(*range(10)), budget=_budget(probe=2))
    assert len(tasks) == 2


def test_total_never_exceeds_what_is_available() -> None:
    rows = [_ago(i, HOT_MS) for i in range(30)]
    tasks = _run(rows, _budget(21.9), events=_addr(*range(100, 105)))
    assert Counter(t.category for t in tasks) == {"event": 5, "hot": 5}


def test_cold_uses_only_the_leftover_census_before_recheck() -> None:
    week_ms = 7 * 86_400_000
    rows = [_ago(1, week_ms, "cold"), _ago(2, week_ms - 1, "cold")]
    tasks = _run(rows, _budget(9), events=_addr(10), census=_addr(13, 14))
    assert [t.address for t in tasks] == list(_addr(10, 13, 14, 1))
    assert _run(rows, _budget(math.inf, cold=10_000), census=_addr(13)) != []


def test_expensive_task_is_not_starved_by_cheaper_lower_priority_ones() -> None:
    """画像一次 20 点、尾层一次 2 点：额度不够 20 时先攒着，不让尾层与普查把它花掉。"""
    rows = [_ago(i, TAIL_MS, "tail") for i in range(10)]
    assert _run(rows, _budget(14), profiles=_addr(50), census=_addr(60)) == []
    tasks = _run(rows, _budget(21), profiles=_addr(50), census=_addr(60))
    assert [t.category for t in tasks] == ["profile"]
    # 画像这一分钟的配额用掉之后就不再占着额度。
    after = _run(rows, _budget(14, profile=20), profiles=_addr(50))
    assert {t.category for t in after} == {"tail"}


def test_half_speed_leaves_no_room_for_profiles() -> None:
    tasks = _run([], _budget(factor=0.5), profiles=_addr(50), census=_addr(60))
    assert [t.category for t in tasks] == ["cold"]


def test_paused_budget_returns_nothing() -> None:
    state = replace(_budget(), paused_until_ms=NOW_MS + 1)
    assert plan(NOW_MS, [_ago(1, HOT_MS)], state, QueueState(events=_addr(2)), RULES) == []
    assert plan(NOW_MS + 1, [_ago(1, HOT_MS)], state, QueueState(), RULES) != []


def test_in_flight_and_suspended_addresses_are_not_dispatched() -> None:
    suspended = _ago(1, HOT_MS, suspended_until_ms=NOW_MS + 1)
    resumed = _ago(2, HOT_MS, suspended_until_ms=NOW_MS)
    busy = _ago(3, HOT_MS)
    tasks = _run(
        [suspended, resumed, busy], events=_addr(1, 3), profiles=_addr(1),
        in_flight=frozenset(_addr(3)),
    )  # fmt: skip
    assert [t.address for t in tasks] == list(_addr(2))


def test_one_account_task_per_address_but_profile_may_ride_along() -> None:
    tasks = _run([_ago(1, HOT_MS)], events=_addr(1), census=_addr(1), profiles=_addr(1))
    assert [(t.category, t.kind) for t in tasks] == [("event", "account"), ("profile", "fills")]


@pytest.mark.parametrize("available", [0, 7, 63, 200])
def test_same_inputs_give_the_same_tasks_whatever_the_order(available: float) -> None:
    rows = [_ago(i, HOT_MS + i % 3, "hot" if i % 2 else "warm") for i in range(40)]
    queues = QueueState(events=_addr(*range(3)), census=_addr(*range(90, 99)))
    first = plan(NOW_MS, rows, _budget(available), queues, RULES)
    assert first == plan(NOW_MS, rows[::-1], _budget(available), queues, RULES)
    assert sum(t.cost for t in first) <= available
