"""未平仓量历史回补：只补断档、不覆盖实时点、与实时值对不上就整批拒收、限时内不反复重试。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import text

from market.domain import OiSnap, SourceHealth, Venue
from market.ports_p5 import OI_PERIOD_MS, OiPeriod
from market.runtime.oi_seed import OiSeeder
from market.runtime.testing import FakeOiVenue, ManualClock
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning
from market.storage import StorageError
from market.storage.repo import MarketRepo
from netkit import CollectorError

NOW = 1_797_674_430_000  # 整分钟过 30 秒
FIVE = 5 * MINUTE_MS
LIVE_OFFSET_MS = 17_250  # 实时快照的时刻落在每分钟的这个位置，不在整 5 分钟上
PRICE = 48_000.0
TUNING = Tuning()


def oi_at(ts_ms: int) -> float:
    """真值：缓慢变化的单边持仓（每小时约 0.1%）。"""
    return 30_000.0 + (ts_ms - NOW) / HOUR_MS * 30


@dataclass
class HistoryVenue:
    """有历史接口的假场所：按真值给点，可改比例（口径不一致）、保留期、发布延迟、缺点。"""

    venue: Venue
    clock: ManualClock
    base_scale: float = 1.0
    usd_scale: float = 1.0
    keep_ms: int = 60 * DAY_MS
    lag_ms: int = 0
    fail: bool = False
    lost: Callable[[int], bool] = lambda _ts: False

    def __post_init__(self) -> None:
        self.calls: list[tuple[OiPeriod, int, int]] = []

    def health(self) -> SourceHealth:
        return SourceHealth(f"{self.venue}.rest", ok=True)

    async def aclose(self) -> None:
        return None

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, period: OiPeriod
    ) -> list[OiSnap]:
        self.calls.append((period, start_ms, end_ms))
        if self.fail:
            raise CollectorError("接口坏了")
        step, now_ms = OI_PERIOD_MS[period], self.clock.now_ms()
        first = -(-max(start_ms, now_ms - self.keep_ms) // step) * step
        return [
            OiSnap(self.venue, symbol, ts, oi_at(ts) * self.base_scale,
                   oi_at(ts) * PRICE * self.usd_scale)
            for ts in range(first, end_ms, step)
            if ts <= now_ms - self.lag_ms and not self.lost(ts)
        ]  # fmt: skip


def live(repo: MarketRepo, start_ms: int, end_ms: int, venue: Venue = "bybit") -> list[OiSnap]:
    """每分钟一条实时快照，写进库里并返回。"""
    first = start_ms // MINUTE_MS * MINUTE_MS + LIVE_OFFSET_MS
    snaps = [
        OiSnap(venue, "BTC", ts, oi_at(ts), oi_at(ts) * PRICE)
        for ts in range(first, end_ms, MINUTE_MS)
    ]
    repo.insert_oi(snaps)
    return snaps


def stored(repo: MarketRepo, venue: Venue = "bybit") -> tuple[OiSnap, ...]:
    return repo.oi_snaps(venue, "BTC", 0, NOW + 400 * DAY_MS)


def added(repo: MarketRepo, before: list[OiSnap], venue: Venue = "bybit") -> list[int]:
    """新写进来的时刻；顺便确认原有的一行没动。"""
    after = stored(repo, venue)
    known = {snap.ts_ms for snap in before}
    assert [snap for snap in after if snap.ts_ms in known] == before, "实时点不许被改"
    return [snap.ts_ms for snap in after if snap.ts_ms not in known]


def seeder(repo: MarketRepo, clock: ManualClock, *venues: Any, tuning: Tuning = TUNING) -> OiSeeder:
    return OiSeeder(venues, repo, "BTC", clock, tuning)


def logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW)


@pytest.fixture
def full(repo: MarketRepo) -> list[OiSnap]:
    """最近 31 天多一点：早先每小时一条，最近 30 小时每分钟一条，没有断档。"""
    hourly = [
        OiSnap("bybit", "BTC", ts, oi_at(ts), oi_at(ts) * PRICE)
        for ts in range(NOW // HOUR_MS * HOUR_MS - 32 * DAY_MS, NOW - 30 * HOUR_MS, HOUR_MS)
    ]
    repo.insert_oi(hourly)
    return sorted([*hourly, *live(repo, NOW - 30 * HOUR_MS, NOW)], key=lambda snap: snap.ts_ms)


def _cut(repo: MarketRepo, snaps: list[OiSnap], lo: int, hi: int) -> list[OiSnap]:
    """去掉 `[lo, hi)` 的快照（停机），返回剩下的。"""
    with repo._db._engine.begin() as conn:
        conn.execute(
            text("DELETE FROM oi_snaps WHERE ts_ms >= :lo AND ts_ms < :hi"), {"lo": lo, "hi": hi}
        )
    return [snap for snap in snaps if not lo <= snap.ts_ms < hi]


# ---------------------------------------------------------------- 补什么
async def test_no_gap_means_no_request(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap]
) -> None:
    bybit = HistoryVenue("bybit", clock)
    assert await seeder(repo, clock, bybit).run() == ()
    assert bybit.calls == []
    assert added(repo, full) == []


async def test_a_recent_outage_is_filled_with_five_minute_points(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap], caplog: pytest.LogCaptureFixture
) -> None:
    lo = NOW // HOUR_MS * HOUR_MS - 5 * HOUR_MS + MINUTE_MS  # 整点过一分钟停机，停 38 分钟
    before = _cut(repo, full, lo, lo + 38 * MINUTE_MS)
    bybit = HistoryVenue("bybit", clock)
    job = seeder(repo, clock, bybit)
    with caplog.at_level(logging.INFO):
        assert await job.run() == ()
    base = lo - MINUTE_MS
    assert added(repo, before) == [base + n * FIVE for n in range(1, 8)]
    assert [call[0] for call in bybit.calls] == ["5m"], "一小时粒度那段没有断档，不请求"
    (done,) = logged(caplog, "oi_history_filled")
    assert (done["venue"], done["missing"], done["written"], done["still_missing"]) == (
        "bybit", 7, 7, 0,
    )  # fmt: skip
    assert abs(done["pair_gap_s"]) <= 60
    assert done["deviation_pct"] < 0.1

    bybit.calls.clear()
    await job.run()
    assert bybit.calls == [], "补完就不再请求"


async def test_an_older_outage_is_filled_with_hourly_points(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap]
) -> None:
    day = NOW // DAY_MS * DAY_MS - 10 * DAY_MS
    before = _cut(repo, full, day + 1, day + 6 * HOUR_MS + 1)
    bybit = HistoryVenue("bybit", clock)
    await seeder(repo, clock, bybit).run()
    assert added(repo, before) == [day + n * HOUR_MS for n in range(1, 7)]
    # 那附近没有实时点可比，所以近处也取一小段来核对口径（只比对，不写）
    assert sorted(call[0] for call in bybit.calls) == ["1h", "5m"]


async def test_an_empty_database_gets_a_month_of_history(
    repo: MarketRepo, clock: ManualClock
) -> None:
    before = live(repo, NOW - 3 * MINUTE_MS, NOW)
    bybit = HistoryVenue("bybit", clock, lag_ms=90_000)
    await seeder(repo, clock, bybit).run()
    times = added(repo, before)
    recent = [ts for ts in times if ts >= NOW - 25 * HOUR_MS]
    older = [ts for ts in times if ts < NOW - 25 * HOUR_MS]
    assert {b - a for a, b in pairwise(recent)} == {FIVE}
    assert all(ts % HOUR_MS == 0 for ts in older)
    # 25 小时有 300 个五分钟点，最后两个附近（150 秒内）已有实时快照
    assert (len(recent), len(older)) == (298, 31 * 24 - 25)
    assert older[0] - (NOW - 31 * DAY_MS) < HOUR_MS


async def test_venues_without_history_are_ignored(repo: MarketRepo, clock: ManualClock) -> None:
    coinm = FakeOiVenue("binance_coinm", clock)
    assert await seeder(repo, clock, coinm).run() == ()
    assert coinm.calls == []


# ---------------------------------------------------------------- 与实时值比对
@pytest.mark.parametrize("scales", [(1.02, 1.0), (1.0, 0.985)], ids=["base", "usd"])
async def test_a_batch_that_disagrees_with_live_is_refused_as_a_whole(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap], scales: tuple[float, float],
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    lo = NOW - 4 * HOUR_MS
    before = _cut(repo, full, lo, lo + 2 * HOUR_MS)
    bybit = HistoryVenue("bybit", clock, base_scale=scales[0], usd_scale=scales[1])
    job = seeder(repo, clock, bybit)
    with caplog.at_level(logging.INFO):
        assert await job.run() == (), "口径不一致不是取数失败，不进健康"
    assert added(repo, before) == []
    (refused,) = logged(caplog, "oi_history_rejected")
    assert refused["venue"] == "bybit"
    assert refused["deviation_pct"] == pytest.approx(max(abs(s - 1) for s in scales) * 100, abs=0.1)

    asked = len(bybit.calls)
    clock.advance(24 * HOUR_MS - 1)
    live(repo, NOW, clock.now_ms())
    await job.run()
    assert len(bybit.calls) == asked, "24 小时内不再请求这一家"
    clock.advance(1)
    await job.run()
    assert len(bybit.calls) > asked


async def test_one_percent_is_the_limit(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap]
) -> None:
    lo = NOW - 4 * HOUR_MS
    before = _cut(repo, full, lo, lo + HOUR_MS)
    await seeder(repo, clock, HistoryVenue("bybit", clock, base_scale=1.009)).run()
    assert len(added(repo, before)) == 11, "第 12 个点离恢复后的第一条实时快照不到 150 秒"


async def test_a_far_pair_is_not_proof_of_a_wrong_scale(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """刚装好时最近的一对也隔着几分钟，持仓本身就可能变了 1%：先不写，下一遍再比，不等一天。"""
    before = live(repo, NOW - MINUTE_MS, NOW)
    bybit = HistoryVenue("bybit", clock, base_scale=1.02, lag_ms=7 * MINUTE_MS)
    job = seeder(repo, clock, bybit)
    with caplog.at_level(logging.INFO):
        await job.run()
    assert added(repo, before) == []
    assert len(logged(caplog, "oi_history_unverified")) == 1

    bybit.base_scale = 1.0
    clock.advance(HOUR_MS)
    live(repo, NOW, clock.now_ms())
    before = list(stored(repo))
    await job.run()
    assert len(added(repo, before)) > 900


async def test_without_any_live_point_nothing_is_written(
    repo: MarketRepo, clock: ManualClock
) -> None:
    bybit = HistoryVenue("bybit", clock)
    job = seeder(repo, clock, bybit)
    await job.run()
    assert stored(repo) == ()
    asked = len(bybit.calls)
    before = live(repo, NOW - 3 * MINUTE_MS, NOW)
    await job.run()
    assert len(bybit.calls) > asked
    assert len(added(repo, before)) > 900


async def test_seeded_points_do_not_vouch_for_the_next_batch(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap]
) -> None:
    """比对只认实时点：拿补进来的点自己比自己永远吻合。"""
    seeded = [
        OiSnap("bybit", "BTC", ts, oi_at(ts) * 1.02, oi_at(ts) * PRICE * 1.02)
        for ts in range(NOW // FIVE * FIVE - 4 * HOUR_MS, NOW - 3 * HOUR_MS, FIVE)
    ]
    kept = _cut(repo, full, NOW - 5 * HOUR_MS, NOW - 2 * HOUR_MS)
    repo.insert_oi(seeded)
    before = sorted([*kept, *seeded], key=lambda snap: snap.ts_ms)
    await seeder(repo, clock, HistoryVenue("bybit", clock, base_scale=1.02, usd_scale=1.02)).run()
    assert added(repo, before) == []


# ---------------------------------------------------------------- 补不上的与失败
async def test_points_the_exchange_does_not_have_are_not_asked_again_for_a_day(
    repo: MarketRepo, clock: ManualClock
) -> None:
    before = live(repo, NOW - 3 * MINUTE_MS, NOW)
    binance = HistoryVenue("bybit", clock, keep_ms=30 * DAY_MS)  # 只留 30 天
    job = seeder(repo, clock, binance)
    await job.run()
    times = added(repo, before)
    assert times[0] - (NOW - 30 * DAY_MS) < HOUR_MS
    binance.calls.clear()
    clock.advance(HOUR_MS)
    live(repo, NOW, clock.now_ms())
    await job.run()
    assert binance.calls == []

    clock.advance(2 * HOUR_MS)  # 又停机两小时：新缺的马上补，不受上面那条限制
    live(repo, clock.now_ms() - 3 * MINUTE_MS, clock.now_ms())
    await job.run()
    assert [call[0] for call in binance.calls] == ["5m"]


async def test_a_point_not_published_yet_is_asked_again_next_time(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap]
) -> None:
    before = _cut(repo, full, NOW - 40 * MINUTE_MS, NOW)
    bybit = HistoryVenue("bybit", clock, lag_ms=12 * MINUTE_MS)
    job = seeder(repo, clock, bybit)
    await job.run()
    assert NOW - max(added(repo, before)) > 12 * MINUTE_MS
    clock.advance(HOUR_MS)
    live(repo, NOW, clock.now_ms())
    before = list(stored(repo))
    bybit.calls.clear()
    await job.run()
    assert len(bybit.calls) == 1
    assert added(repo, before), "上次还没发布的那几个点这次补上"


async def test_a_failing_venue_is_reported_and_the_others_go_on(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    before = live(repo, NOW - 3 * MINUTE_MS, NOW, "okx")
    bybit, okx = HistoryVenue("bybit", clock, fail=True), HistoryVenue("okx", clock)
    job = seeder(repo, clock, bybit, okx)
    assert await job.run() == ("bybit",)
    assert added(repo, before, "okx")
    (failed,) = logged(caplog, "oi_history_failed")
    assert (failed["venue"], failed["error"]) == ("bybit", "CollectorError")
    asked = len(bybit.calls)
    await job.run()
    assert len(bybit.calls) > asked, "失败的下一遍就重试"


async def test_storage_errors_count_as_failures(
    repo: MarketRepo, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    live(repo, NOW - 3 * MINUTE_MS, NOW)

    def broken(_snaps: object) -> int:
        raise StorageError("disk I/O error")

    monkeypatch.setattr(repo, "insert_oi", broken)
    assert await seeder(repo, clock, HistoryVenue("bybit", clock)).run() == ("bybit",)


def test_tuning_rejects_nonsense() -> None:
    for change in ({"oi_seed_days": 0}, {"oi_seed_recent_h": 0.0}, {"oi_seed_max_dev_pct": 0.0}):
        with pytest.raises(ValueError, match="oi_seed"):
            replace(TUNING, **change)


async def test_whoever_depends_on_the_history_hears_which_points_were_written(
    repo: MarketRepo, clock: ManualClock, full: list[OiSnap]
) -> None:
    """只报真正写进去的时刻；没有写就不出声。"""
    heard: list[tuple[Venue, list[int]]] = []
    before = _cut(repo, full, NOW - 3 * HOUR_MS, NOW - 2 * HOUR_MS)
    gap = range(NOW - 3 * HOUR_MS, NOW - 2 * HOUR_MS)
    live(repo, NOW - 4 * HOUR_MS, gap.start, "okx")
    live(repo, gap.stop, NOW, "okx")
    empty = HistoryVenue("okx", clock, keep_ms=4 * HOUR_MS, lost=lambda ts: ts in gap)
    seed = OiSeeder(
        (HistoryVenue("bybit", clock), empty), repo, "BTC", clock, TUNING,
        filled=lambda venue, times: heard.append((venue, sorted(times))),
    )  # fmt: skip
    await seed.run()
    await seed.run()
    assert heard == [("bybit", added(repo, before))]
    assert heard[0][1]
