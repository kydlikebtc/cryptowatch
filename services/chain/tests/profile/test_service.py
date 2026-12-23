"""`ProfileService`：首次、增量、失败、规则变更、幂等，并接真实的 SQLite 存储。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from chain.domain import HlFill, HlProfile
from chain.errors import StorageError
from chain.ports import ChainStore
from chain.profile import ProfileService
from chain.storage import open_store
from chain.testing import (
    NOW_MS,
    FakeBudget,
    FakeHlInfo,
    ManualClock,
    MemoryChainStore,
    make_fill,
)
from netkit import CollectorError

from .book import DAY, HOUR, MINUTE, RULES, A, Book


class Desk:
    """服务与它的假外部。"""

    def __init__(self, fills: tuple[HlFill, ...] = (), store: Any = None) -> None:
        self.clock = ManualClock(NOW_MS)
        self.budget = FakeBudget(self.clock)
        self.info = FakeHlInfo(self.clock, self.budget, fills_by_address={A: fills})
        self.store: ChainStore = store or MemoryChainStore()
        self.asked: list[tuple[int, int]] = []
        original = self.info.fetch_fills

        async def recorded(
            address: str, start_ms: int, end_ms: int, *, category: str
        ) -> list[HlFill]:
            self.asked.append((start_ms, end_ms))
            return await original(address, start_ms, end_ms, category=category)

        self.source: Any = _Patched(self.info, recorded)

    def service(self, rules: Any = RULES) -> ProfileService:
        return ProfileService(info=self.source, store=self.store, rules=rules, clock=self.clock)


class _Patched:
    def __init__(self, info: FakeHlInfo, fetch_fills: Any) -> None:
        self._info = info
        self.fetch_fills = fetch_fills

    def __getattr__(self, name: str) -> Any:
        return getattr(self._info, name)


HISTORY = Book().rounds([20_000] * 12, start_ms=NOW_MS - 12 * DAY, step_ms=DAY)


async def test_first_refresh_takes_the_whole_window() -> None:
    desk = Desk(HISTORY.fills)
    long, short = await desk.service().refresh(A)
    assert desk.asked == [(NOW_MS - 30 * DAY, NOW_MS)]
    assert desk.budget.spent == [(20, "profile")]
    assert (long.window_days, long.rounds_n, long.tag) == (30, 12, "smart")
    assert (short.window_days, short.rounds_n, short.tag) == (7, 7, None)
    assert long.cursor_ms == long.as_of_ms == NOW_MS
    assert set(desk.store.profiles()) == {long, short}


async def test_later_refresh_only_takes_the_increment() -> None:
    later = HISTORY.rounds([-7], start_ms=NOW_MS + HOUR, step_ms=HOUR)
    desk = Desk(later.fills)
    service = desk.service()
    await service.refresh(A)
    desk.clock.advance(DAY)
    long, _ = await service.refresh(A)
    now = NOW_MS + DAY
    assert desk.asked[1] == (NOW_MS - MINUTE, now)
    assert (long.rounds_n, long.fills_n, long.cursor_ms) == (13, 26, now)
    # 增量两次与一次取全，结果相同。
    fresh = Desk(later.fills)
    fresh.clock.advance(DAY)
    assert await fresh.service().refresh(A) == await service.refresh(A)


async def test_long_absence_never_reaches_beyond_the_window() -> None:
    desk = Desk(HISTORY.fills)
    service = desk.service()
    await service.refresh(A)
    desk.clock.advance(90 * DAY)
    long, short = await service.refresh(A)
    assert desk.asked[1][0] == desk.clock.now_ms() - 30 * DAY
    assert (long.rounds_n, long.tag, short.fills_n) == (0, "neutral", 0)


async def test_failed_fetch_leaves_the_cursor_alone() -> None:
    desk = Desk(HISTORY.fills)
    service = desk.service()
    before = await service.refresh(A)
    desk.clock.advance(DAY)
    desk.info.fail_addresses.add(A)
    with pytest.raises(CollectorError):
        await service.refresh(A)
    assert set(desk.store.profiles()) == set(before)
    desk.info.fail_addresses.clear()
    long, _ = await service.refresh(A)
    assert desk.asked[-1][0] == NOW_MS - MINUTE
    assert long.as_of_ms == NOW_MS + DAY


async def test_failed_write_can_be_retried_from_the_same_place() -> None:
    class Flaky(MemoryChainStore):
        broken = True

        def upsert_profiles(self, rows: Any) -> int:
            if self.broken:
                raise StorageError("磁盘满了")
            return super().upsert_profiles(rows)

    store = Flaky()
    desk = Desk(HISTORY.fills, store)
    with pytest.raises(StorageError):
        await desk.service().refresh(A)
    assert store.profiles() == ()
    store.broken = False
    long, _ = await desk.service().refresh(A)
    assert (long.rounds_n, long.fills_n) == (12, 24)


async def test_new_rule_version_is_recalculated_without_a_request() -> None:
    desk = Desk(HISTORY.fills)
    await desk.service().refresh(A)
    desk.clock.advance(HOUR)
    strict = RULES.smart.model_copy(update={"min_net_pnl_usd": 1e9})
    rules = RULES.model_copy(update={"rule_version": "hl-profile-rules-v2", "smart": strict})
    long, short = await desk.service(rules).refresh(A)
    assert len(desk.asked) == 1
    assert (long.tag, long.rule_version) == ("neutral", "hl-profile-rules-v2")
    assert short.rule_version == "hl-profile-rules-v2"
    # 时刻与游标还是上次取数的：到点仍会照常增量。
    assert long.as_of_ms == long.cursor_ms == NOW_MS
    desk.clock.advance(DAY)
    await desk.service(RULES).refresh(A)
    assert len(desk.asked) == 2


async def test_truncated_history_is_logged_and_still_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fills = [
        make_fill(
            0, index, "sell" if index % 2 else "buy", 1, 3 + index % 2,
            ts_ms=NOW_MS - DAY + index, fee_usd=0,
        )
        for index in range(10_000)
    ]  # fmt: skip
    last = make_fill(0, 10_000, "sell", 3, 3, ts_ms=NOW_MS - 1, fee_usd=0, closed_pnl_usd=55)
    desk = Desk((*fills[1:], last))
    with caplog.at_level("INFO"):
        long, _ = await desk.service().refresh(A)
    assert (long.fills_n, long.rounds_n, long.net_pnl_usd, long.tag) == (10_000, 1, 55, "mm")
    contexts = {record.message: vars(record)["ctx"] for record in caplog.records}
    cut = contexts["hl_profile_fills_truncated"]
    assert (cut["rows"], cut["first_ms"]) == (10_000, NOW_MS - DAY + 1)
    assert A not in repr(contexts)  # 日志里只有短编号


@pytest.fixture
def sqlite_store(tmp_path: Path) -> Iterator[ChainStore]:
    store = open_store(f"sqlite:///{tmp_path / 'chain.db'}")
    yield store
    store.close()


async def test_results_survive_the_real_database(sqlite_store: ChainStore) -> None:
    real, memory = Desk(HISTORY.fills, sqlite_store), Desk(HISTORY.fills)
    expected: tuple[HlProfile, HlProfile] = await memory.service().refresh(A)
    assert await real.service().refresh(A) == expected
    assert await real.service().refresh(A) == expected
    assert set(sqlite_store.profiles()) == set(expected)
