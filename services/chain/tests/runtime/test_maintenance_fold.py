"""后台清理顺带折叠做市地址较早的明细。"""

from __future__ import annotations

from chain.domain import HlProfile
from chain.runtime.maintenance import Maintenance
from chain.runtime.tuning import DAY_MS
from chain.testing import (
    NOW_MS,
    ManualClock,
    MemoryChainStore,
    default_rules,
    make_fill,
    synthetic_address,
)

RULES = default_rules()
A = synthetic_address(1)


async def test_prune_also_folds_market_makers() -> None:
    store = MemoryChainStore()
    ages = (40, 20, 10, 1)  # 天；第一笔过了保留期，后两笔该折的折、该留的留
    store.upsert_fills(
        [make_fill(1, i, "buy", 1.0, i, ts_ms=NOW_MS - age * DAY_MS) for i, age in enumerate(ages)]
    )
    version = RULES.profiles.rule_version
    store.upsert_profiles(
        [HlProfile(A, 30, NOW_MS, 0, None, 0.0, 0.0, 0, None, 4, "mm", version, NOW_MS)]
    )
    maintenance = Maintenance(store, RULES, None, ManualClock(NOW_MS), 220)
    removed = await maintenance.prune()
    assert (removed["hl_fills"], removed["hl_fills_folded"]) == (1, 2)
    history = store.fill_history(A, 0, 2**62)
    assert (len(history.hours), len(history.fills)) == (2, 1)
    again = await maintenance.prune()
    assert (again["hl_fills"], again["hl_fills_folded"]) == (0, 0)
    assert store.fill_history(A, 0, 2**62) == history
