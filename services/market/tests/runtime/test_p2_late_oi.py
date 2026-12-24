"""持仓量晚到（真实计算器）：状态先走过去、历史后补进来，最后要与一开始就有历史时完全一样。"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import closing

import pytest

from contract import SentinelEvent
from market.domain import OiSnap, Venue
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline
from market.runtime.p2.runner import Runner
from market.runtime.p2.service import P2Service
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo

from .test_p2_real_seams import DAY, END, HOUR, MINUTES, T0, price_at, seeded

BAR = 4 * HOUR
ENTRY = END - 6 * BAR
"""这根 4H 里持仓量跳了一截：离 `END` 一天，还在 72 小时的跟踪期里。"""
VENUES: tuple[Venue, ...] = ("binance", "bybit", "okx")


@pytest.fixture(scope="module")
def rules(structure_rules: StructureRules) -> StructureRules:
    """样本只有 8 天：把增量样本的下限从 60 根降到 12 根。"""
    traps = structure_rules.traps.model_copy(update={"oi_min_samples": 12})
    return structure_rules.model_copy(update={"traps": traps})


def oi_history() -> Iterator[OiSnap]:
    """整点一条；每根 4H 小幅增加，只有 `ENTRY` 那根大增。"""
    for venue in VENUES:
        for ts_ms in range(T0, END + 1, HOUR):
            base = 30_000.0 + (ts_ms - T0) // BAR * 10 + (3_000 if ts_ms >= ENTRY + BAR else 0)
            yield OiSnap(venue, "BTC", ts_ms, base, base * 97_000)


def service(
    store: MarketRepo, rules: StructureRules, cfg: EngineCfg, pushed: list[SentinelEvent]
) -> P2Service:
    calcs, tuning = default_calcs(), Tuning()
    params = LiveParams(
        perp_start_ms=lambda now_ms: now_ms - 30 * DAY, side_window_days=45,
        htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
    )  # fmt: skip
    pipeline = P2Pipeline(
        Runner(calcs, rules, cfg, "BTC"), store,
        LiveFrames(store, rules, "BTC", BarCache(store), params),
    )  # fmt: skip

    def submit(events: Sequence[SentinelEvent]) -> int:
        pushed.extend(events)
        return len(events)

    bootstrap = Bootstrap(Runner(calcs, rules, cfg, "BTC"), store, tuning)
    return P2Service(pipeline, bootstrap, store, tuning, submit)


async def test_late_open_interest_ends_up_exactly_where_early_open_interest_would(
    rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    first, second = END + 30_000, END + 90_000
    history = tuple(oi_history())
    pushed: list[SentinelEvent] = []
    with closing(seeded(MINUTES + 1)) as late, closing(seeded(MINUTES + 1)) as early:
        live = service(late, rules, sentinel_cfg, pushed)
        await live.prepare(first, wait=True)
        live.pipeline.run(P2Inputs(first, price_at(MINUTES)))
        before = live.pipeline._states
        assert before is not None
        assert not any(state.open or state.archived for state in before.traps)

        late.insert_oi(history)
        for venue in VENUES:
            live.note_oi(venue, [snap.ts_ms for snap in history if snap.venue == venue])
        await live.prepare(second, wait=True)
        early.insert_oi(history)
        whole = service(early, rules, sentinel_cfg, [])
        await whole.prepare(second, wait=True)

        rebuilt = live.pipeline._states
        assert rebuilt is not None
        assert rebuilt == whole.pipeline._states
        assert {trap.venue for state in rebuilt.traps for trap in state.open} == set(VENUES)
        # 一天前就进场的套单不是新事：既不随重建推送，也不在换上状态后的第一轮里冒出来
        after = live.pipeline.run(P2Inputs(second, price_at(MINUTES)))
        assert pushed == []
        assert not {e.rule_id for e in after.new_events} & {"new_trap", "trap_state"}
        stored = {e.rule_id for e in late.sentinel_events(T0, second + 1)}
        assert "new_trap" in stored
