"""HL 的两个小件：写缓冲与强平确认。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from chain.calc.hl import LiqSuspect
from chain.domain import BUDGET_CATEGORIES, HlLiqEventRow
from chain.errors import StorageError
from chain.runtime.hl_buffer import HlWriteBuffer
from chain.runtime.hl_liq import LiqWatcher
from chain.runtime.liq_gate import ConfirmGate
from chain.sentinel import FillSpan
from chain.testing import (
    NOW_MS,
    FakeBudget,
    FakeHlInfo,
    MemoryChainStore,
    make_fill,
    make_position,
    make_position_cur,
    synthetic_address,
)
from chain.universe import BudgetState
from contract import hl_event_id

from .harness import RULES, A, clock_at, settle, suspect, trade


# ---------------------------------------------------------------- 写缓冲
class FlakyStore(MemoryChainStore):
    broken = False

    def upsert_positions(self, rows):  # type: ignore[no-untyped-def]
        if self.broken:
            raise StorageError("写不进")
        return super().upsert_positions(rows)


async def test_buffer_keeps_rows_until_the_store_recovers() -> None:
    store = FlakyStore()
    buffer = HlWriteBuffer(store, max_rows=100)
    old, new = make_position_cur(1, make_position(1, 5)), make_position_cur(1, make_position(1, 9))
    buffer.add_position(old)
    buffer.add_trades([trade(1, 1, 0), trade(2, 1, 1)])
    store.broken = True
    assert not await buffer.flush()
    buffer.add_position(new)
    assert buffer.rows == 3
    store.broken = False
    assert await buffer.flush()
    assert store.positions("BTC")[0].size_base == 9
    assert len(store.tracked_trades("BTC", 0, 2**60)) == 2
    assert buffer.rows == 0


async def test_buffer_drops_the_oldest_when_full() -> None:
    store = FlakyStore()
    buffer = HlWriteBuffer(store, max_rows=2)
    store.broken = True
    buffer.add_position(make_position_cur(1))
    buffer.add_trades([trade(i, 1, 0, ts_ms=NOW_MS + i) for i in range(5)])
    await buffer.flush()
    store.broken = False
    await buffer.flush()
    assert [t.tid for t in store.tracked_trades("BTC", 0, 2**60)] == [3, 4]


# ---------------------------------------------------------------- 强平确认
def watcher(
    info: FakeHlInfo, attempts: int = 3, **options: Any
) -> tuple[LiqWatcher, list[HlLiqEventRow]]:
    saved: list[HlLiqEventRow] = []
    return (
        LiqWatcher(
            info, save=saved.append, save_change=lambda _c: None, max_attempts=attempts, **options
        ),
        saved,
    )


def many_suspects(count: int) -> list[LiqSuspect]:
    """一次急跌：`count` 个大户同时出现疑似，名义额各不相同。"""
    base = suspect()
    return [
        replace(base, row=replace(base.row, address=synthetic_address(i), ntl_usd=1e6 * (i + 1)))
        for i in range(count)
    ]


async def test_suspect_is_confirmed_by_liquidation_fills() -> None:
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    info.fills_by_address[A] = (
        make_fill(1, 1, "sell", 30, 30, ts_ms=NOW_MS - 5, liq_user=A, liq_method="market"),
    )
    watch, saved = watcher(info)
    watch.open(suspect(), None)
    await settle()
    assert [row.status for row in saved] == ["suspected", "confirmed"]
    assert info.budget.spent == [(20, "event")]
    assert watch.open_cases == 0


async def test_confirmed_liquidations_remember_when_the_fills_happened() -> None:
    """自己下单的成交不算；同一地址之后的强平各记各的。"""
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    info.fills_by_address[A] = (
        make_fill(1, 1, "sell", 5, 30, ts_ms=NOW_MS - 50_000),
        make_fill(1, 2, "sell", 10, 25, ts_ms=NOW_MS - 40_000, liq_user=A, liq_method="market"),
        make_fill(1, 3, "sell", 15, 15, ts_ms=NOW_MS - 9_000, liq_user=A, liq_method="market"),
    )
    watch, saved = watcher(info)
    assert watch.fill_spans == {}
    watch.open(suspect(), None)
    await settle()
    assert saved[-1].status == "confirmed"
    key = hl_event_id(A, NOW_MS)
    assert watch.fill_spans == {key: FillSpan(NOW_MS - 40_000, NOW_MS - 9_000)}


async def test_rejected_suspects_leave_no_fill_times() -> None:
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    info.fills_by_address[A] = (make_fill(1, 1, "sell", 30, 30, ts_ms=NOW_MS - 5),)
    watch, saved = watcher(info)
    watch.open(suspect(), None)
    await settle()
    assert saved[-1].status == "rejected"
    assert watch.fill_spans == {}


async def test_only_the_latest_fill_times_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("chain.runtime.hl_liq._MAX_SPANS", 2)
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    found = [suspect(NOW_MS + i * 60_000) for i in range(3)]
    info.fills_by_address[A] = tuple(
        make_fill(1, i, "sell", 30, 30, ts_ms=one.to_ms - 5, liq_user=A, liq_method="market")
        for i, one in enumerate(found)
    )
    watch, _ = watcher(info)
    held = []
    for one in found:
        watch.open(one, None)
        await settle()
        held.append(watch.fill_spans)
    keys = [hl_event_id(A, one.row.ts_ms) for one in found]
    assert [list(spans) for spans in held] == [keys[:1], keys[:2], keys[1:]]


async def test_missing_fills_are_retried_before_giving_a_verdict() -> None:
    clock, now = clock_at(), [0.0]
    watch, saved = watcher(
        FakeHlInfo(clock, FakeBudget(clock)), attempts=2, monotonic=lambda: now[0]
    )
    watch.open(suspect(), None)
    await settle()
    now[0] = 59.0
    watch.retry()
    await settle()
    assert [row.status for row in saved] == ["suspected"]  # 明细没这么快入库，不急着再问
    now[0] = 60.0
    watch.retry()
    await settle()
    assert [row.status for row in saved] == ["suspected", "rejected"]


async def test_failed_queries_give_up_and_stay_suspected() -> None:
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock), fail_addresses={A})
    watch, saved = watcher(info, attempts=2, retry_gap_s=0.0)
    watch.restore([suspect().row], 120)
    for _ in range(3):
        watch.retry()
        await settle()
    assert watch.open_cases == 0
    assert saved == []
    assert len(info.base.called("fetch_fills")) == 2


async def test_restored_steps_do_not_count_an_earlier_step_again() -> None:
    """分步强平时重启：后一步的查询从前一步的时刻起算，不把前一步的成交再算一遍。"""
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    info.fills_by_address[A] = tuple(
        make_fill(1, tid, "sell", size, 60, ts_ms=ts_ms, liq_user=A, liq_method="market")
        for tid, size, ts_ms in ((1, 12, NOW_MS - 130_000), (2, 48, NOW_MS - 5))
    )
    first = replace(suspect(NOW_MS - 120_000).row, status="confirmed", size_base=12.0)
    other = replace(suspect(NOW_MS - 1_000).row, address=synthetic_address(9), status="rejected")
    watch, saved = watcher(info)
    watch.restore([first, other, suspect().row], 2_700)
    watch.retry()
    await settle()
    assert [(row.status, row.size_base) for row in saved] == [("confirmed", 48.0)]


@pytest.mark.parametrize("earlier_ms", [None, NOW_MS - 3 * 2_700_000])
async def test_a_restored_suspect_never_looks_back_further_than_the_limit(
    earlier_ms: int | None,
) -> None:
    """没有前一条、或前一条在很久以前：仍只看固定的一段，不去翻更早的成交。"""
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    info.fills_by_address[A] = tuple(
        make_fill(1, tid, "sell", size, 60, ts_ms=ts_ms, liq_user=A, liq_method="market")
        for tid, size, ts_ms in ((1, 12, NOW_MS - 2_700_001), (2, 48, NOW_MS - 5))
    )
    before = () if earlier_ms is None else (replace(suspect(earlier_ms).row, status="rejected"),)
    watch, saved = watcher(info)
    watch.restore([*before, suspect().row], 2_700)
    watch.retry()
    await settle()
    assert [(row.status, row.size_base) for row in saved] == [("confirmed", 48.0)]


async def test_a_burst_of_suspects_is_confirmed_a_few_at_a_time_largest_first() -> None:
    clock = clock_at()
    running = peak = 0
    order: list[str] = []

    class SlowInfo(FakeHlInfo):
        async def fetch_fills(self, address: str, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal running, peak
            running, peak = running + 1, max(peak, running + 1)
            order.append(address)
            await asyncio.sleep(0)
            running -= 1
            return ()

    watch, _ = watcher(SlowInfo(clock, FakeBudget(clock)), parallel=2)
    watch.restore([case.row for case in many_suspects(12)], 120)
    watch.retry()
    for _ in range(12):
        await settle()
    assert peak == 2
    assert order == [synthetic_address(i) for i in range(11, -1, -1)]
    watch.retry()
    await settle()
    assert len(order) == 12  # 刚问过、明细还没入库的，隔一阵再问
    await watch.aclose()


async def test_deferred_confirmations_resume_when_the_quota_allows() -> None:
    clock = clock_at()
    info = FakeHlInfo(clock, FakeBudget(clock))
    allowed = [False]
    watch, _ = watcher(info, gate=lambda: allowed[0])
    for item in many_suspects(3):
        watch.open(item, None)
    await settle()
    assert info.base.called("fetch_fills") == []
    assert watch._wake is not None  # 额度不够时自己会再来，不用等下一轮
    watch._wake.cancel()
    allowed[0] = True
    watch._woken()
    for _ in range(3):
        await settle()
    assert len(info.base.called("fetch_fills")) == 3
    await watch.aclose()


def test_gate_uses_only_its_share_of_the_event_quota() -> None:
    now = [0.0]
    level, factor, paused = [10.0], [1.0], [False]

    def state() -> BudgetState:
        spent = tuple((name, 0) for name in BUDGET_CATEGORIES)
        return BudgetState(level[0], spent, NOW_MS if paused[0] else None, factor[0])

    rules = RULES.universe.budget
    gate = ConfirmGate(rules, state, share=0.5, monotonic=lambda: now[0])
    # 180 × 0.5 ÷ 20：每分钟 4 条，其余的额度留给成交触发的刷新
    assert [gate.take() for _ in range(6)] == [True] * 4 + [False] * 2
    level[0] = float(rules.burst)
    assert gate.take()  # 桶里过半空闲：不受份额限制
    level[0], now[0] = 10.0, 61.0
    factor[0] = 0.5
    assert [gate.take() for _ in range(3)] == [True, True, False]
    now[0], paused[0] = 200.0, True
    assert not gate.take()
