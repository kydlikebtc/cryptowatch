"""回补：分片、补齐、断点续传（已有的不重拉）、失败与放弃、被打断、进度日志。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy import text

from market.domain import Bar1m, MarketKind
from market.runtime.backfill import (
    BackfillKeeper,
    BackfillReport,
    GapMemory,
    chunk_windows,
    run_backfill,
)
from market.runtime.testing import FakeFullVenue, FakeOiVenue, FakePerpVenue, ManualClock
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning, floor_minute
from market.storage import StorageError
from market.storage.repo import MarketRepo

TUNING = Tuning(backfill_chunk_min=360, backfill_max_failures=2)
CHUNK = 360 * MINUTE_MS


def _dig(repo: MarketRepo, lo: int, hi: int) -> None:
    """从库里挖掉 `[lo, hi)` 的 1m 条。"""
    with repo._db._engine.begin() as conn:
        conn.execute(
            text("DELETE FROM bars_1m WHERE open_ms >= :lo AND open_ms < :hi"),
            {"lo": lo, "hi": hi},
        )


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


class GappyVenue(FakePerpVenue):
    """交易所自己就缺一段 K 线：无论拉几次，`gap` 里的分钟都不给。"""

    gap: Sequence[int] = ()

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        bars = await super().fetch_klines_1m(market, symbol, start_ms, end_ms)
        return [bar for bar in bars if bar.open_ms not in self.gap]


def test_chunk_windows_are_aligned_and_newest_first() -> None:
    assert chunk_windows(100, 1000, 300) == ((900, 1000), (600, 900), (300, 600), (100, 300))
    assert chunk_windows(0, 900, 300) == ((600, 900), (300, 600), (0, 300))
    assert chunk_windows(500, 500, 300) == ()


async def test_backfill_fills_every_kline_series(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    binance, bybit = FakeFullVenue("binance", clock), FakePerpVenue("bybit", clock)
    coinm = FakeOiVenue("binance_coinm", clock)  # 没有 K 线能力：不参与
    with caplog.at_level(logging.INFO):
        report = await run_backfill(
            [binance, coinm, bybit], repo, "BTC", days=1, clock=clock, tuning=TUNING
        )

    end = floor_minute(clock.now_ms())
    assert report.complete
    assert report.series == 3
    assert report.failed == 0
    assert report.bars == 3 * 1440
    for venue, market in (("binance", "spot"), ("binance", "perp"), ("bybit", "perp")):
        assert repo.count_bars_1m(venue, market, "BTC", end - DAY_MS, end) == 1440  # type: ignore[arg-type]
    progress = _logged(caplog, "backfill_progress")
    assert len(progress) == report.chunks == 15  # 每个序列 5 片（首尾两片不满）
    assert progress[4]["pct"] == 100.0
    assert progress[0]["done"] == 1
    assert "backfill_done" in caplog.text


async def test_rerun_skips_complete_chunks_and_only_fills_the_hole(
    repo: MarketRepo, clock: ManualClock
) -> None:
    bybit = FakePerpVenue("bybit", clock)
    await run_backfill([bybit], repo, "BTC", days=1, clock=clock, tuning=TUNING)
    fetched_first = len(bybit.called("fetch_klines_1m"))
    bybit.calls.clear()

    again = await run_backfill([bybit], repo, "BTC", days=1, clock=clock, tuning=TUNING)
    assert again.skipped == again.chunks == fetched_first
    assert again.fetched == 0
    assert bybit.calls == []  # 重启后不重复回补已有数据

    end = floor_minute(clock.now_ms())
    hole_start = (end - 10 * HOUR_MS) // CHUNK * CHUNK
    _dig(repo, hole_start + 5 * MINUTE_MS, hole_start + 9 * MINUTE_MS)
    patched = await run_backfill([bybit], repo, "BTC", days=1, clock=clock, tuning=TUNING)
    assert patched.fetched == 1
    assert patched.complete
    assert bybit.called("fetch_klines_1m") == [
        ("fetch_klines_1m", "perp", hole_start, hole_start + CHUNK)
    ]
    assert repo.count_bars_1m("bybit", "perp", "BTC", end - DAY_MS, end) == 1440


async def test_interrupted_backfill_resumes_where_it_stopped(
    repo: MarketRepo, clock: ManualClock
) -> None:
    stop = asyncio.Event()

    class StopsAfterTwo(FakePerpVenue):
        async def fetch_klines_1m(self, market, symbol, start_ms, end_ms):  # type: ignore[no-untyped-def]
            bars = await super().fetch_klines_1m(market, symbol, start_ms, end_ms)
            if len(self.called("fetch_klines_1m")) == 2:
                stop.set()
            return bars

    bybit = StopsAfterTwo("bybit", clock)
    okx = FakePerpVenue("okx", clock)
    first = await run_backfill(
        [bybit, okx], repo, "BTC", days=1, clock=clock, tuning=TUNING, stop=stop
    )
    assert first.stopped
    assert not first.complete
    assert first.fetched == 2
    assert okx.calls == []

    bybit.calls.clear()
    second = await run_backfill([bybit, okx], repo, "BTC", days=1, clock=clock, tuning=TUNING)
    assert second.complete
    assert second.skipped == 2
    assert len(bybit.called("fetch_klines_1m")) == 3  # 只补剩下的三片
    end = floor_minute(clock.now_ms())
    assert repo.count_bars_1m("okx", "perp", "BTC", end - DAY_MS, end) == 1440


async def test_failing_chunks_do_not_stop_other_series_and_bad_series_is_abandoned(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    bybit, okx = FakePerpVenue("bybit", clock), FakePerpVenue("okx", clock)
    bybit.fail = {"fetch_klines_1m"}
    report = await run_backfill([bybit, okx], repo, "BTC", days=1, clock=clock, tuning=TUNING)

    assert not report.complete
    assert len(bybit.called("fetch_klines_1m")) == 2  # 连续失败 2 片后放弃该序列
    assert report.failed == 5
    assert report.fetched == 5
    assert "backfill_series_abandoned" in caplog.text
    end = floor_minute(clock.now_ms())
    assert repo.count_bars_1m("okx", "perp", "BTC", end - DAY_MS, end) == 1440


async def test_storage_read_failure_is_a_failed_chunk_not_an_exception(
    repo: MarketRepo, clock: ManualClock, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """R-2 / R-7：`run_backfill` 约定不抛异常——查条数时库出错（磁盘满、IO 错误）也只算该片失败。"""
    bybit, okx = FakePerpVenue("bybit", clock), FakePerpVenue("okx", clock)
    original = repo.count_bars_1m
    calls = {"n": 0}

    def flaky(*args: object) -> int:
        calls["n"] += 1
        if calls["n"] == 2:
            raise StorageError("disk I/O error")
        return original(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "count_bars_1m", flaky)
    report = await run_backfill([bybit, okx], repo, "BTC", days=1, clock=clock, tuning=TUNING)

    assert report.failed == 1
    assert not report.complete
    assert report.fetched == 9  # 其余分片与另一个序列照常补
    assert "backfill_chunk_failed" in caplog.text


async def test_storage_write_failure_is_a_failed_chunk_too(
    repo: MarketRepo, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_bars: object) -> int:
        raise StorageError("database is locked")

    monkeypatch.setattr(repo, "upsert_bars_1m", broken)
    report = await run_backfill(
        [FakePerpVenue("bybit", clock)], repo, "BTC", days=1, clock=clock, tuning=TUNING
    )
    assert report.failed == 5  # 连续失败 2 片后放弃，其余 3 片也计为失败
    assert report.fetched == 0


# ---------------------------------------------------------------- 源头就缺的分片
def _hole(clock: ManualClock, chunks_back: int, minutes: int = 3) -> range:
    """往回数第 `chunks_back` 个整片开头第 10 分钟起的一小段。"""
    start = clock.now_ms() // CHUNK * CHUNK - chunks_back * CHUNK + 10 * MINUTE_MS
    return range(start, start + minutes * MINUTE_MS, MINUTE_MS)


async def test_complete_chunks_are_skipped_without_a_log_line_each(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    bybit = FakePerpVenue("bybit", clock)
    await run_backfill([bybit], repo, "BTC", days=1, clock=clock, tuning=TUNING)
    hole = _hole(clock, 2)
    _dig(repo, hole[0], hole[-1] + MINUTE_MS)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        report = await run_backfill([bybit], repo, "BTC", days=1, clock=clock, tuning=TUNING)
    assert (report.skipped, report.fetched) == (4, 1)
    assert [line["done"] for line in _logged(caplog, "backfill_progress")] == [3]
    (done,) = _logged(caplog, "backfill_done")
    assert (done["skipped"], done["fetched"]) == (4, 1)


async def test_a_chunk_the_exchange_cannot_complete_is_left_alone_for_a_day(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    okx = GappyVenue("okx", clock)
    okx.gap = _hole(clock, 2)
    gaps = GapMemory()

    async def again() -> BackfillReport:
        okx.calls.clear()
        return await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=TUNING, gaps=gaps)

    with caplog.at_level(logging.INFO):
        first = await again()
    assert first.complete, "源头没有的 K 线不算失败，健康里不该一直挂着"
    assert (first.fetched, first.incomplete, first.deferred) == (5, 1, 0)
    (noted,) = _logged(caplog, "backfill_chunk_incomplete")
    assert (noted["venue"], noted["missing"]) == ("okx", 3)

    clock.advance(HOUR_MS)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        second = await again()
    lo = okx.gap[0] // CHUNK * CHUNK
    asked = [call[2] for call in okx.called("fetch_klines_1m")]
    assert lo not in asked
    assert (second.incomplete, second.deferred) == (0, 1)
    (done,) = _logged(caplog, "backfill_done")
    assert (done["incomplete"], done["deferred"], done["complete"]) == (0, 1, True)


async def test_the_day_is_counted_from_the_fetch_and_then_tried_again(
    repo: MarketRepo, clock: ManualClock
) -> None:
    okx = GappyVenue("okx", clock)
    okx.gap = _hole(clock, 2)
    lo = okx.gap[0] // CHUNK * CHUNK
    gaps = GapMemory()

    async def asked() -> list[object]:
        okx.calls.clear()
        await run_backfill([okx], repo, "BTC", days=3, clock=clock, tuning=TUNING, gaps=gaps)
        return [call[2] for call in okx.called("fetch_klines_1m")]

    assert lo in await asked()
    clock.advance(DAY_MS - 1)
    assert lo not in await asked()
    clock.advance(1)
    assert lo in await asked()
    clock.advance(HOUR_MS)
    assert lo not in await asked(), "重拉后仍不齐：重新计时"


async def test_new_holes_in_a_known_gap_chunk_are_fetched_at_once(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """记住的是「缺几根」：同一片又多缺了几根（不是源头的问题）就不能再等一天。"""
    okx = GappyVenue("okx", clock)
    okx.gap = _hole(clock, 2)
    gaps = GapMemory()
    await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=TUNING, gaps=gaps)
    _dig(repo, okx.gap[-1] + 5 * MINUTE_MS, okx.gap[-1] + 6 * MINUTE_MS)
    okx.calls.clear()
    report = await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=TUNING, gaps=gaps)
    assert (report.fetched, report.incomplete, report.deferred) == (1, 1, 0)


async def test_the_chunk_holding_the_present_is_always_retried(
    repo: MarketRepo, clock: ManualClock
) -> None:
    okx = GappyVenue("okx", clock)
    okx.gap = (floor_minute(clock.now_ms()) - MINUTE_MS,)  # 最近一根交易所还没给出来
    gaps = GapMemory()
    first = await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=TUNING, gaps=gaps)
    assert (first.incomplete, first.deferred) == (0, 0)
    okx.gap = ()
    second = await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=TUNING, gaps=gaps)
    assert (second.fetched, second.skipped, second.deferred) == (1, 4, 0)


async def test_the_moving_left_edge_does_not_forget_a_known_gap(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """最老那一片的左端跟着现在走：每小时窗口都变一点，但缺的还是同几根。"""
    okx = GappyVenue("okx", clock)
    end = floor_minute(clock.now_ms())
    okx.gap = range(end - 20 * HOUR_MS, end - 20 * HOUR_MS + 3 * MINUTE_MS, MINUTE_MS)
    tuning = Tuning(backfill_chunk_min=1440)
    gaps = GapMemory()
    await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=tuning, gaps=gaps)
    clock.advance(HOUR_MS)
    okx.calls.clear()
    report = await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=tuning, gaps=gaps)
    assert report.deferred == 1
    assert [call[3] for call in okx.called("fetch_klines_1m")] == [floor_minute(clock.now_ms())]


async def test_without_a_memory_every_run_tries_again(repo: MarketRepo, clock: ManualClock) -> None:
    """手工执行的 `backfill` 命令就是要「现在再试一次」。"""
    okx = GappyVenue("okx", clock)
    okx.gap = _hole(clock, 2)
    for _ in range(2):
        report = await run_backfill([okx], repo, "BTC", days=1, clock=clock, tuning=TUNING)
        assert (report.incomplete, report.deferred) == (1, 0)


async def test_keeper_reruns_periodically_and_reports_unfinished_backfill_in_health(
    clock: ManualClock,
) -> None:
    """R-2：回补不再是「启动时一次，失败就算了」——周期性重跑，没补齐时健康里看得到原因。"""
    stop = asyncio.Event()
    outcomes: list[BackfillReport | Exception] = [
        BackfillReport(series=2, chunks=4, failed=3),
        RuntimeError("意外"),
        BackfillReport(series=2, chunks=4, fetched=3),
    ]
    seen: list[tuple[bool, str | None]] = []

    async def run() -> BackfillReport:
        outcome = outcomes[len(seen)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    keeper = BackfillKeeper(run, clock, interval_s=0.001)
    assert keeper.health() == ()  # 还没跑过：不报

    async def watch() -> None:
        while len(seen) < 3:
            await keeper.run_once()
            health = keeper.health()
            seen.append((not health, health[0].error if health else None))
        stop.set()

    await asyncio.wait_for(watch(), timeout=2)
    assert seen[0] == (False, "回补未完成：3 个分片失败，稍后自动重试")
    assert seen[1] == (False, "回补异常中止：RuntimeError，稍后自动重试")
    assert seen[2] == (True, None)


async def test_keeper_loop_survives_a_crash_and_stops_on_event(clock: ManualClock) -> None:
    stop = asyncio.Event()
    runs = 0

    async def run() -> BackfillReport:
        nonlocal runs
        runs += 1
        if runs == 1:
            raise StorageError("boom")
        if runs == 3:
            stop.set()
        return BackfillReport()

    keeper = BackfillKeeper(run, clock, interval_s=0.001)
    await asyncio.wait_for(keeper.run_forever(stop), timeout=2)
    assert runs == 3
    assert keeper.health() == ()


async def test_keeper_health_keeps_the_last_good_time(clock: ManualClock) -> None:
    reports = [BackfillReport(), BackfillReport(failed=1)]

    async def run() -> BackfillReport:
        return reports.pop(0)

    keeper = BackfillKeeper(run, clock, interval_s=1)
    await keeper.run_once()
    good_ms = clock.now_ms()
    clock.advance(HOUR_MS)
    await keeper.run_once()
    (health,) = keeper.health()
    assert (health.source, health.ok, health.last_ok_ms) == ("market.backfill", False, good_ms)


async def test_keeper_knows_when_its_first_pass_is_over(clock: ManualClock) -> None:
    outcomes: list[BackfillReport | Exception] = [RuntimeError("网络断了"), BackfillReport()]

    async def run() -> BackfillReport:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    keeper = BackfillKeeper(run, clock, interval_s=1)
    seen = [keeper.caught_up]  # 还没跑过：库里可能有没补上的缺口
    await keeper.run_once()
    seen.append(keeper.caught_up)  # 失败也算跑完：不能让等它的人一直等下去
    await keeper.run_once()
    seen.append(keeper.caught_up)
    assert seen == [False, True, True]


async def test_a_requested_rerun_starts_at_once_and_counts_as_owed_until_it_is_over(
    clock: ManualClock,
) -> None:
    """主机休眠醒来：不等下一个整点的定时重跑，立刻补一遍；等它的人看得出这一遍还没做完。"""
    stop, gate = asyncio.Event(), asyncio.Event()
    begun: asyncio.Queue[int] = asyncio.Queue()
    seen: list[bool] = []
    runs = 0

    async def run() -> BackfillReport:
        nonlocal runs
        runs += 1
        seen.append(keeper.caught_up)
        begun.put_nowait(runs)
        if runs > 1:
            await gate.wait()
        return BackfillReport()

    keeper = BackfillKeeper(run, clock, interval_s=3600)
    loop = asyncio.ensure_future(keeper.run_forever(stop))
    assert await asyncio.wait_for(begun.get(), 2) == 1
    await asyncio.sleep(0.01)
    seen.append(keeper.caught_up)
    keeper.rerun()
    assert await asyncio.wait_for(begun.get(), 2) == 2
    keeper.rerun()  # 正在跑的这一遍是在这次要求之前开始的，不能算数
    gate.set()
    assert await asyncio.wait_for(begun.get(), 2) == 3
    await asyncio.sleep(0.01)
    assert [*seen, keeper.caught_up] == [False, True, False, False, True]
    assert begun.empty()
    stop.set()
    await asyncio.wait_for(loop, 2)


# ---------------------------------------------------------------- 未平仓量历史接在 K 线之后
async def test_oi_history_is_part_of_every_pass_and_shows_in_health(clock: ManualClock) -> None:
    order: list[str] = []
    failed: list[tuple[str, ...]] = [("bybit", "okx"), ()]

    async def bars() -> BackfillReport:
        order.append("bars")
        return BackfillReport()

    async def oi() -> tuple[str, ...]:
        order.append("oi")
        assert not keeper.caught_up or len(order) > 2, "两样都补完才算第一遍跑完"
        return failed.pop(0)

    keeper = BackfillKeeper(bars, clock, interval_s=1, oi_history=oi)
    await keeper.run_once()
    assert keeper.caught_up
    (health,) = keeper.health()
    assert health.error == "未平仓量历史没补上：bybit、okx，稍后自动重试"
    await keeper.run_once()
    assert keeper.health() == ()
    assert order == ["bars", "oi", "bars", "oi"]


async def test_oi_history_runs_even_when_the_bars_failed(clock: ManualClock) -> None:
    async def bars() -> BackfillReport:
        raise StorageError("boom")

    async def oi() -> tuple[str, ...]:
        return ("okx",)

    keeper = BackfillKeeper(bars, clock, interval_s=1, oi_history=oi)
    await keeper.run_once()
    (health,) = keeper.health()
    assert health.error == ("回补异常中止：StorageError；未平仓量历史没补上：okx，稍后自动重试")


async def test_an_oi_history_crash_does_not_kill_the_keeper(clock: ManualClock) -> None:
    async def bars() -> BackfillReport:
        return BackfillReport()

    async def oi() -> tuple[str, ...]:
        raise RuntimeError("没料到")

    keeper = BackfillKeeper(bars, clock, interval_s=1, oi_history=oi)
    await keeper.run_once()
    assert keeper.caught_up
    (health,) = keeper.health()
    assert health.error == "未平仓量历史回补异常中止：RuntimeError，稍后自动重试"


async def test_an_interrupted_pass_skips_oi_history_and_keeps_the_last_verdict(
    clock: ManualClock,
) -> None:
    reports = [BackfillReport(failed=1), BackfillReport(stopped=True)]
    calls = 0

    async def bars() -> BackfillReport:
        return reports.pop(0)

    async def oi() -> tuple[str, ...]:
        nonlocal calls
        calls += 1
        return ()

    keeper = BackfillKeeper(bars, clock, interval_s=1, oi_history=oi)
    await keeper.run_once()
    await keeper.run_once()
    assert calls == 1, "正在停机：不再发起新的请求"
    assert keeper.health(), "被打断的一遍说明不了什么，保留上一遍的结论"


# ---------------------------------------------------------------- 更早的历史分开补，不拖首遍
async def test_older_history_is_a_separate_run_that_leaves_no_hole(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """先补近 2 天、再补更早到 5 天：两次合起来正好是 5 天，边界上那一片不漏。"""
    bybit = FakePerpVenue("bybit", clock)
    recent = await run_backfill([bybit], repo, "BTC", days=2, clock=clock, tuning=TUNING)
    end = floor_minute(clock.now_ms())
    assert repo.count_bars_1m("bybit", "perp", "BTC", end - 5 * DAY_MS, end) == 2 * 1440
    bybit.calls.clear()
    older = await run_backfill(
        [bybit], repo, "BTC", days=5, clock=clock, tuning=TUNING, older_than_days=2
    )
    assert recent.complete
    assert older.complete
    assert repo.count_bars_1m("bybit", "perp", "BTC", end - 5 * DAY_MS, end) == 5 * 1440
    starts = [call[2] for call in bybit.called("fetch_klines_1m")]
    assert max(starts) < end - 2 * DAY_MS  # type: ignore[type-var, operator]
    again = await run_backfill(
        [bybit], repo, "BTC", days=5, clock=clock, tuning=TUNING, older_than_days=2
    )
    assert again.skipped == again.chunks


async def test_a_gap_in_the_older_run_is_remembered_like_any_other(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """更早那段的第一片不含当前时刻：源头就缺的话照样记住，不每小时白拉。"""
    end = floor_minute(clock.now_ms())
    bybit = GappyVenue("bybit", clock)
    bybit.gap = (end - 2 * DAY_MS - 30 * MINUTE_MS,)
    gaps = GapMemory()
    first = await run_backfill(
        [bybit], repo, "BTC", days=4, clock=clock, tuning=TUNING, gaps=gaps, older_than_days=2
    )
    second = await run_backfill(
        [bybit], repo, "BTC", days=4, clock=clock, tuning=TUNING, gaps=gaps, older_than_days=2
    )
    assert (first.incomplete, second.deferred, second.fetched) == (1, 1, 0)


async def test_nothing_older_to_fill(repo: MarketRepo, clock: ManualClock) -> None:
    bybit = FakePerpVenue("bybit", clock)
    report = await run_backfill(
        [bybit], repo, "BTC", days=2, clock=clock, tuning=TUNING, older_than_days=2
    )
    assert report.complete
    assert bybit.calls == []


async def test_the_older_run_gives_way_when_asked(repo: MarketRepo, clock: ManualClock) -> None:
    bybit = FakePerpVenue("bybit", clock)
    report = await run_backfill(
        [bybit], repo, "BTC", days=5, clock=clock, tuning=TUNING, older_than_days=2,
        give_way=lambda: len(bybit.calls) >= 2,
    )  # fmt: skip
    assert report.stopped
    assert report.fetched == 2


async def test_some_venues_only_need_a_short_history(repo: MarketRepo, clock: ManualClock) -> None:
    """币本位的 1m 条只给近 24 小时的持仓归因用：不为它多补几十天，也不拖慢首遍。"""
    coinm, okx = FakePerpVenue("binance_coinm", clock), FakePerpVenue("okx", clock)
    tuning = Tuning(backfill_chunk_min=360, backfill_flow_only_days=1)
    await run_backfill([coinm, okx], repo, "BTC", days=3, clock=clock, tuning=tuning)
    end = floor_minute(clock.now_ms())
    assert repo.count_bars_1m("binance_coinm", "perp", "BTC", end - 3 * DAY_MS, end) == 1440
    assert repo.count_bars_1m("okx", "perp", "BTC", end - 3 * DAY_MS, end) == 3 * 1440
    coinm.calls.clear()
    older = await run_backfill(
        [coinm], repo, "BTC", days=5, clock=clock, tuning=tuning, older_than_days=3
    )
    assert older.complete
    assert coinm.calls == []


async def test_keeper_is_caught_up_before_the_older_history_is_done(clock: ManualClock) -> None:
    """多补的那段不挡后面的事：近段与持仓补完就算这一遍做完，更早的接着在后台补。"""
    order: list[tuple[str, bool]] = []

    async def bars() -> BackfillReport:
        order.append(("bars", keeper.caught_up))
        return BackfillReport()

    async def oi() -> tuple[str, ...]:
        order.append(("oi", keeper.caught_up))
        return ()

    async def older() -> BackfillReport:
        order.append(("older", keeper.caught_up))
        return BackfillReport(failed=2)

    keeper = BackfillKeeper(bars, clock, interval_s=1, oi_history=oi, older=older)
    await keeper.run_once()
    assert order == [("bars", False), ("oi", False), ("older", True)]
    (health,) = keeper.health()
    assert health.error == "更早的历史回补未完成：2 个分片失败，稍后自动重试"


async def test_keeper_reports_the_recent_verdict_while_the_older_part_is_running(
    clock: ManualClock,
) -> None:
    gate, begun = asyncio.Event(), asyncio.Event()

    async def bars() -> BackfillReport:
        return BackfillReport(failed=1)

    async def older() -> BackfillReport:
        begun.set()
        await gate.wait()
        return BackfillReport()

    keeper = BackfillKeeper(bars, clock, interval_s=1, older=older)
    running = asyncio.ensure_future(keeper.run_once())
    await asyncio.wait_for(begun.wait(), 2)
    assert [h.error for h in keeper.health()] == ["回补未完成：1 个分片失败，稍后自动重试"]
    gate.set()
    await running


async def test_an_older_run_that_gave_way_or_crashed(clock: ManualClock) -> None:
    outcomes: list[BackfillReport | Exception] = [
        BackfillReport(stopped=True),
        RuntimeError("没料到"),
        BackfillReport(),
    ]

    async def bars() -> BackfillReport:
        return BackfillReport()

    async def older() -> BackfillReport:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    keeper = BackfillKeeper(bars, clock, interval_s=1, older=older)
    seen: list[str | None] = []
    for _ in range(3):
        await keeper.run_once()
        assert keeper.caught_up
        seen.append(keeper.health()[0].error if keeper.health() else None)
    assert seen == [None, "更早的历史回补异常中止：RuntimeError，稍后自动重试", None]


# ---------------------------------------------------------------- 没补齐时的重试节奏
class Passes:
    """一遍遍的结果：`outcomes` 按顺序给，给完了就一直失败；`until` 遍之后停机。"""

    def __init__(self, stop: asyncio.Event, until: int, *outcomes: BackfillReport) -> None:
        self.runs = 0
        self._stop, self._until, self._outcomes = stop, until, outcomes

    async def __call__(self) -> BackfillReport:
        self.runs += 1
        if self.runs >= self._until:
            self._stop.set()
        done = self.runs <= len(self._outcomes)
        return self._outcomes[self.runs - 1] if done else BackfillReport(failed=1)


async def test_an_unfinished_pass_is_retried_soon_then_less_and_less_often(
    clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """没补齐先隔 `retry_s` 再试，之后翻倍，封顶原来的间隔：一直不行的分片不会被连着打。"""
    stop = asyncio.Event()
    run = Passes(stop, 5)
    keeper = BackfillKeeper(run, clock, interval_s=0.005, retry_s=0.001)
    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(keeper.run_forever(stop), timeout=2)
    said = _logged(caplog, "backfill_incomplete")
    assert [(item["failures"], item["retry_in_s"]) for item in said] == [
        (1, 0.001), (2, 0.002), (3, 0.004), (4, 0.005), (5, 0.005),
    ]  # fmt: skip
    assert "1 个分片失败" in said[0]["error"]


async def test_a_finished_pass_goes_back_to_the_usual_interval(clock: ManualClock) -> None:
    stop = asyncio.Event()
    run = Passes(stop, 99, BackfillReport(failed=1), BackfillReport())
    keeper = BackfillKeeper(run, clock, interval_s=3600, retry_s=0.001)
    loop = asyncio.ensure_future(keeper.run_forever(stop))
    await asyncio.sleep(0.05)
    assert (run.runs, keeper.health()) == (2, ())  # 补齐之后不再急着跑第三遍
    stop.set()
    await asyncio.wait_for(loop, 2)


async def test_a_retry_after_months_of_failures_still_has_a_delay(clock: ManualClock) -> None:
    keeper = BackfillKeeper(Passes(asyncio.Event(), 9999), clock, interval_s=3600)
    for _ in range(1100):  # 翻倍不封顶的话，这时已经大到算不出来
        await keeper.run_once()
    assert keeper.next_in_s == 3600


async def test_the_older_part_is_retried_soon_too(clock: ManualClock) -> None:
    async def bars() -> BackfillReport:
        return BackfillReport()

    outcomes = [BackfillReport(failed=2), BackfillReport(stopped=True)]

    async def older() -> BackfillReport:
        return outcomes.pop(0)

    keeper = BackfillKeeper(bars, clock, interval_s=3600, older=older)
    await keeper.run_once()
    assert keeper.next_in_s == 60
    await keeper.run_once()  # 中途让路不算没补齐
    assert keeper.next_in_s == 3600


async def test_retries_do_not_change_what_caught_up_means(clock: ManualClock) -> None:
    """重试是自己加跑的，没有人在等：`caught_up` 一直为真，P2 的补算不会因它推迟。"""
    seen: list[bool] = []

    async def run() -> BackfillReport:
        seen.append(keeper.caught_up)
        return BackfillReport(failed=1)

    keeper = BackfillKeeper(run, clock, interval_s=3600)
    for _ in range(3):
        await keeper.run_once()
        seen.append(keeper.caught_up)
    assert seen == [False, True, True, True, True, True]


async def test_being_woken_up_starts_the_count_over(clock: ManualClock) -> None:
    """叫醒说明网络刚回来：睡着时攒下的失败次数说明不了现在，这一遍再没补齐也只等 `retry_s`。"""
    keeper = BackfillKeeper(Passes(asyncio.Event(), 9999), clock, interval_s=3600)
    for _ in range(4):
        await keeper.run_once()
    assert keeper.next_in_s == 480
    keeper.rerun()
    await keeper.run_once()
    assert keeper.next_in_s == 60


async def test_a_retry_gives_way_to_a_requested_rerun(clock: ManualClock) -> None:
    """醒来时重试那一遍正跑到一半：不让路的话，等着这次重跑的 P2 要多等它一整遍。"""
    stop = asyncio.Event()
    seen: list[tuple[bool, bool]] = []

    async def run() -> BackfillReport:
        if len(seen) == 1:  # 第二遍是自己加跑的重试，跑到一半被叫醒
            keeper.rerun()
        seen.append((keeper.overtaken, keeper.caught_up))
        if len(seen) == 3:
            stop.set()
            return BackfillReport()
        return BackfillReport(failed=1, stopped=keeper.overtaken)

    keeper = BackfillKeeper(run, clock, interval_s=3600, retry_s=0.001)
    await asyncio.wait_for(keeper.run_forever(stop), timeout=2)
    assert seen == [(False, False), (True, False), (False, False)]
    assert (keeper.caught_up, keeper.health()) == (True, ())


async def test_a_pass_someone_waits_for_never_gives_way(clock: ManualClock) -> None:
    """启动后的第一遍、叫醒后的那一遍是有人等的：跑到一半又被要求重跑，也照样跑完。"""
    seen: list[bool] = []

    async def run() -> BackfillReport:
        keeper.rerun()
        seen.append(keeper.overtaken)
        return BackfillReport()

    keeper = BackfillKeeper(run, clock, interval_s=3600)
    await keeper.run_once()
    await keeper.run_once()
    assert seen == [False, False]
