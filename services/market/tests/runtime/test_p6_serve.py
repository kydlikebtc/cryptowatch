"""常驻模式下 P6 的后台任务：成交回补、小时主动买卖量、原始归档都真的跑起来，也都能关掉。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from market.config import Settings
from market.domain import Bar1m, MarketKind
from market.domain_p6 import TakerHour, TradePrint
from market.runtime import cli
from market.runtime.backfill import BackfillKeeper, BackfillReport
from market.runtime.sources import Sources
from market.runtime.testing import FakePerpVenue, FakeSpotVenue, ManualClock
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning, floor_minute
from market.storage.repo import open_repo
from netkit import CollectorError

from .conftest import NOW_MS, RELAY, SECRET, CalcSpy, Relay, Venues
from .tape_fakes import FakeTape

TUNING = Tuning(catchup_max_min=30, stream_restart_s=0.01, p2_enabled=False)


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    clean_env.setenv("MARKET_RAW_ARCHIVE_DB_URL", f"sqlite:///{tmp_path / 'raw.db'}")
    clean_env.setenv("MARKET_BACKFILL_DAYS", "1")
    clean_env.setenv("MARKET_COINBASE_BACKFILL_DAYS", "1")
    clean_env.setenv("MARKET_INTERVAL_S", "1")
    clean_env.setenv("MARKET_P4_ENABLED", "false")
    return Settings()


class Coinbase(FakeSpotVenue):
    """带公开成交接口的 Coinbase：每分钟 4 笔、合计 10，与假 K 线的成交量一致。"""

    async def fetch_trades_before(
        self, symbol: str, before_id: int | None, limit: int
    ) -> tuple[TradePrint, ...]:
        await self._enter("fetch_trades_before", before_id, limit)
        tape = FakeTape(floor_minute(NOW_MS) - 3 * DAY_MS, self.clock.now_ms)
        return await tape.fetch_trades_before(symbol, before_id, limit)


class Okx(FakePerpVenue):
    async def fetch_taker_hours(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TakerHour, ...]:
        await self._enter("fetch_taker_hours", start_ms, end_ms)
        return tuple(
            TakerHour("okx", "perp", symbol, t, 360.0, 240.0)
            for t in range(start_ms, end_ms, HOUR_MS)
        )


def _sources(venues: Venues, clock: ManualClock) -> Sources:
    swap = {"coinbase": Coinbase("coinbase", clock), "okx": Okx("okx", clock)}
    base = venues.sources()
    return replace(base, rest=tuple(swap.get(item.venue, item) for item in base.rest))


async def _serve_until(
    settings: Settings, sources: Sources, clock: ManualClock, done: Callable[[], bool]
) -> None:
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(settings, forever=True, clock=clock, stop=stop, sources=sources, tuning=TUNING)
    )
    try:
        async with asyncio.timeout(20):
            while not done():
                assert not task.done()
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        assert await asyncio.wait_for(task, 10) == cli.EXIT_OK


def _count(url: str, table: str) -> int:
    path = url.removeprefix("sqlite:///")
    if not Path(path).exists():
        return 0
    with sqlite3.connect(path) as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone()
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] if exists else 0  # noqa: S608


async def test_all_three_jobs_do_their_work_in_the_background(
    settings: Settings, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy
) -> None:
    raw_url = settings.raw_archive_db_url
    assert raw_url is not None
    await _serve_until(
        settings, _sources(venues, clock), clock,
        lambda: _count(settings.db_url, "trade_fill_batches") >= 2
        and _count(settings.db_url, "taker_hours") >= 20
        and _count(raw_url, "raw_snapshots") == 3
        and "derivatives" in relay.names(),
    )  # fmt: skip
    store = open_repo(settings.db_url)
    try:
        end = floor_minute(NOW_MS) - 5 * MINUTE_MS
        filled = store.bars_1m("coinbase", "spot", "BTC", end - 30 * MINUTE_MS, end)
        assert {(b.buy_base, b.sell_base) for b in filled} == {(5.0, 5.0)}
    finally:
        store.close()


async def test_everything_off_leaves_nothing_behind(
    settings: Settings, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    tmp_path: Path,
) -> None:  # fmt: skip
    off = settings.model_copy(update={"coinbase_backfill_days": 0, "raw_archive_db_url": None})
    sources = _sources(venues, clock)
    await _serve_until(off, sources, clock, lambda: relay.names().count("market") >= 3)
    coinbase = next(item for item in sources.rest if isinstance(item, Coinbase))
    assert coinbase.called("fetch_trades_before") == []
    assert not (tmp_path / "raw.db").exists()


async def test_blocks_keep_coming_while_the_jobs_fail(
    settings: Settings, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    tmp_path: Path,
) -> None:  # fmt: skip
    (tmp_path / "raw.db").write_text("这不是数据库" * 200)
    sources = _sources(venues, clock)
    for item in sources.rest:
        if isinstance(item, Coinbase | Okx):
            item.fail = {"fetch_trades_before", "fetch_taker_hours"}
    coinbase = next(item for item in sources.rest if isinstance(item, Coinbase))
    # 成交回补等首遍 K 线补完才开始，隔几秒看一次，所以要等到它真的去取过
    await _serve_until(
        settings, sources, clock,
        lambda: relay.names().count("market") >= 3 and bool(coinbase.called("fetch_trades_before")),
    )  # fmt: skip
    with pytest.raises(CollectorError):
        await coinbase.fetch_trades_before("BTC", None, 1)


async def test_the_trade_fill_waits_for_the_first_backfill_and_respects_retention(
    settings: Settings, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """首遍 K 线没补完之前一笔成交也不取；天数按行情库实际生效的保留期收短。"""
    release = asyncio.Event()

    class SlowBars(Okx):
        async def fetch_klines_1m(
            self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
        ) -> list[Bar1m]:
            if end_ms <= floor_minute(NOW_MS) - 30 * MINUTE_MS:
                await release.wait()
            return await super().fetch_klines_1m(market, symbol, start_ms, end_ms)

    base = _sources(venues, clock)
    slow = SlowBars("okx", clock)
    sources = replace(base, rest=tuple(slow if item.venue == "okx" else item for item in base.rest))
    coinbase = next(item for item in sources.rest if isinstance(item, Coinbase))

    def filled() -> bool:
        if not release.is_set() and relay.names().count("market") >= 3:
            assert coinbase.called("fetch_trades_before") == []
            release.set()
        return bool(coinbase.called("fetch_trades_before"))

    long_ago = settings.model_copy(update={"coinbase_backfill_days": 5000})
    with caplog.at_level(logging.WARNING):
        await _serve_until(long_ago, sources, clock, filled)
    limited = [r for r in caplog.records if r.getMessage() == "trade_fill_days_limited"]
    assert len(limited) == 1


async def test_the_older_backfill_gives_way_to_a_requested_rerun(
    settings: Settings, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """正在补更早的历史时休眠醒来：要求重跑近段，更早的那段立刻让路。"""
    keepers: list[BackfillKeeper] = []
    asked: list[tuple[int, int]] = []
    answers: list[tuple[bool, bool]] = []
    gave_way = asyncio.Event()

    class Keeper(BackfillKeeper):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            keepers.append(self)

    async def fake_backfill(*_: object, **kwargs: Any) -> BackfillReport:
        older = kwargs.get("older_than_days", 0)
        asked.append((kwargs["days"], older))
        if older and not gave_way.is_set():
            before = kwargs["give_way"]()
            keepers[0].rerun()
            answers.append((before, kwargs["give_way"]()))  # 看护任务会接住异常，断言放到外面
            gave_way.set()
            return BackfillReport(stopped=True)
        return BackfillReport()

    monkeypatch.setattr(cli, "BackfillKeeper", Keeper)
    monkeypatch.setattr(cli, "run_backfill", fake_backfill)
    days = settings.model_copy(update={"backfill_days": 98})
    await _serve_until(days, _sources(venues, clock), clock, lambda: len(asked) >= 4)
    assert answers == [(False, True)]
    assert asked[:4] == [(63, 0), (98, 63), (63, 0), (98, 63)]


async def test_a_retry_of_the_recent_backfill_gives_way_to_a_requested_rerun(
    settings: Settings, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """第一遍没补齐，过一会儿自己重试；重试到一半休眠醒来，立刻让路给要求的那一遍。"""
    keepers: list[BackfillKeeper] = []
    answers: list[tuple[bool, bool]] = []

    class Keeper(BackfillKeeper):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **{**kwargs, "retry_s": kwargs["retry_s"] / 6000})
            keepers.append(self)

    async def fake_backfill(*_: object, **kwargs: Any) -> BackfillReport:
        before = kwargs["give_way"]()
        if len(answers) == 1:
            keepers[0].rerun()
        answers.append((before, kwargs["give_way"]()))
        return BackfillReport(failed=1, stopped=answers[-1][1])

    monkeypatch.setattr(cli, "BackfillKeeper", Keeper)
    monkeypatch.setattr(cli, "run_backfill", fake_backfill)
    near = settings.model_copy(update={"backfill_days": 30})
    await _serve_until(near, _sources(venues, clock), clock, lambda: len(answers) >= 3)
    assert answers[:3] == [(False, False), (False, True), (False, False)]
