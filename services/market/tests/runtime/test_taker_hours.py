"""OKX 官方小时主动买卖量：只在逐分钟不齐时去取，先核对再写。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from market.domain import Bar1m, TradeBucket
from market.domain_p6 import TakerHour
from market.runtime.sources import Sources
from market.runtime.taker_hours import TakerHourFiller, build_taker_hour_filler
from market.runtime.testing import FakePerpVenue, ManualClock
from market.runtime.tuning import HOUR_MS, MINUTE_MS
from market.storage import StorageError
from market.storage.repo import MarketRepo, open_repo
from netkit import CollectorError

HOUR0 = 1_797_600_000_000 - 1_797_600_000_000 % HOUR_MS
NOW = HOUR0 + 10 * HOUR_MS + 20 * MINUTE_MS
"""库里有 10 个整点小时，当前小时过了 20 分钟。"""


@dataclass(slots=True)
class Official:
    """`TakerHourSource` 的替身：每小时买 360、卖 240（与逐分钟的 6 / 4 一致）。"""

    buy: Callable[[int], float] = lambda _: 360.0
    sell: Callable[[int], float] = lambda _: 240.0
    missing: frozenset[int] = frozenset()
    error: Exception | None = None
    calls: list[tuple[int, int]] = field(default_factory=list)
    venue: str = "okx"

    async def fetch_taker_hours(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TakerHour, ...]:
        self.calls.append((start_ms, end_ms))
        if self.error is not None:
            raise self.error
        return tuple(
            TakerHour("okx", "perp", symbol, t, self.buy(t), self.sell(t))
            for t in range(start_ms, end_ms, HOUR_MS)
            if t not in self.missing
        )


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW)


@pytest.fixture
def repo() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


def _seed(repo: MarketRepo, *, gaps: set[int], hours: int = 10, bars: int | None = None) -> None:
    """`gaps`：没有成交流桶的分钟（从 HOUR0 起的第几分钟）。"""
    span = range(HOUR0, HOUR0 + hours * HOUR_MS, MINUTE_MS)
    repo.upsert_bars_1m(
        [Bar1m("okx", "perp", "BTC", t, 1, 1, 1, 1, 10.0) for t in list(span)[:bars]]
    )
    repo.upsert_trade_buckets(
        [
            TradeBucket("okx", "perp", "BTC", t, 6.0, 4.0, 3, True)
            for i, t in enumerate(span)
            if i not in gaps
        ]
    )


def _stored(repo: MarketRepo) -> list[int]:
    hours = repo.taker_hours("okx", "perp", "BTC", HOUR0, NOW)
    return [(h.open_ms - HOUR0) // HOUR_MS for h in hours]


def _filler(source: Official, repo: MarketRepo, clock: ManualClock) -> TakerHourFiller:
    return TakerHourFiller(source, "okx", repo, "BTC", clock)


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


async def test_only_hours_with_missing_minutes_are_stored(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(repo, gaps={125, *range(300, 340)})
    source = Official()
    filler = _filler(source, repo, clock)
    with caplog.at_level(logging.INFO):
        assert await filler.step() == 2
    assert _stored(repo) == [2, 5]
    [log] = _logged(caplog, "taker_hours_stored")
    assert log["hours"] == [HOUR0 + 2 * HOUR_MS, HOUR0 + 5 * HOUR_MS]
    assert (log["compared_hours"], log["compared_dev_pct"]) == (8, 0.0)
    assert await filler.step() == 0  # 已经有了：不再请求
    assert len(source.calls) == 1


async def test_complete_minutes_mean_no_request(repo: MarketRepo, clock: ManualClock) -> None:
    _seed(repo, gaps=set())
    source = Official()
    assert await _filler(source, repo, clock).step() == 0
    assert source.calls == []


async def test_the_running_hour_is_left_alone(repo: MarketRepo, clock: ManualClock) -> None:
    _seed(repo, gaps={605}, hours=11)
    source = Official()
    assert await _filler(source, repo, clock).step() == 0
    assert source.calls == []


async def test_hours_without_all_their_bars_wait(repo: MarketRepo, clock: ManualClock) -> None:
    """K 线还没补齐的小时没法核对，也没有价格方向可用：等回补。"""
    _seed(repo, gaps=set(range(540, 600)), bars=590)
    source = Official()
    assert await _filler(source, repo, clock).step() == 0
    assert source.calls == []


async def test_an_hour_not_published_yet_is_asked_for_again_later(
    repo: MarketRepo, clock: ManualClock
) -> None:
    _seed(repo, gaps={545})
    source = Official(missing=frozenset({HOUR0 + 9 * HOUR_MS}))
    filler = _filler(source, repo, clock)
    assert await filler.step() == 0
    assert await filler.step() == 0
    assert len(source.calls) == 1  # 歇一阵再问，不每分钟白问
    source.missing = frozenset()
    clock.advance(10 * MINUTE_MS)
    assert await filler.step() == 1
    assert _stored(repo) == [9]


async def test_a_clock_stepping_back_does_not_postpone_an_hour_for_long(
    repo: MarketRepo, clock: ManualClock
) -> None:
    _seed(repo, gaps={125})
    source = Official(missing=frozenset({HOUR0 + 2 * HOUR_MS}))
    filler = _filler(source, repo, clock)
    assert await filler.step() == 0
    source.missing = frozenset()
    clock.advance(-2 * HOUR_MS)
    assert await filler.step() == 1


@pytest.mark.parametrize(("buy", "stored"), [(366.0, [2]), (366.1, [])])
async def test_volume_must_agree_with_the_bars(
    repo: MarketRepo, clock: ManualClock, buy: float, stored: list[int]
) -> None:
    """该小时的买卖合计与 60 根 1m K 线的成交量相差超过 1% 就不要；刚好 1% 可以。"""
    _seed(repo, gaps={125})
    bad = HOUR0 + 2 * HOUR_MS
    source = Official(buy=lambda t: buy if t == bad else 360.0)
    await _filler(source, repo, clock).step()
    assert _stored(repo) == stored


async def test_disagreeing_complete_hours_reject_the_lot(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """买卖两列换了位置：每小时合计仍对得上 K 线，但和逐分钟齐全的小时一比就露馅。"""
    _seed(repo, gaps={125})
    source = Official(buy=lambda _: 240.0, sell=lambda _: 360.0)
    filler = _filler(source, repo, clock)
    with caplog.at_level(logging.INFO):
        assert await filler.step() == 0
    assert _stored(repo) == []
    assert _logged(caplog, "taker_hours_rejected")[0]["compared_dev_pct"] == 40.0
    assert await filler.step() == 0
    assert len(source.calls) == 1
    clock.advance(HOUR_MS)
    await filler.step()
    assert len(source.calls) == 2


def _half_of(hour_ms: int) -> Official:
    """交易所先挂出半截数：这一个小时只有一半，其余照常。"""
    return Official(
        buy=lambda t: 180.0 if t == hour_ms else 360.0,
        sell=lambda t: 120.0 if t == hour_ms else 240.0,
    )


async def test_a_half_filled_latest_hour_is_asked_for_again_soon(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """刚结束的小时合计偏少，是还没收全，不是口径不对：过 10 分钟就再取。"""
    latest = HOUR0 + 9 * HOUR_MS
    _seed(repo, gaps={545})
    source = _half_of(latest)
    filler = _filler(source, repo, clock)
    with caplog.at_level(logging.INFO):
        assert await filler.step() == 0
    assert _logged(caplog, "taker_hours_unsettled")[0]["dev_pct"] == {str(latest): 50.0}
    assert not _logged(caplog, "taker_hours_off_volume")
    source.buy, source.sell = (lambda _: 360.0), (lambda _: 240.0)
    clock.advance(9 * MINUTE_MS)
    assert await filler.step() == 0
    clock.advance(MINUTE_MS)
    assert await filler.step() == 1
    assert _stored(repo) == [9]


async def test_a_half_filled_latest_hour_does_not_reject_the_others(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """最后一小时逐分钟齐全、官方值却还是半截：不拿它当对照，别的小时照常写。"""
    _seed(repo, gaps={125})
    assert await _filler(_half_of(HOUR0 + 9 * HOUR_MS), repo, clock).step() == 1
    assert _stored(repo) == [2]


async def test_a_shortfall_in_an_old_hour_is_not_called_unsettled(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """早就结束的小时还偏少，是口径对不上：要告警，不能每 10 分钟悄悄重取。"""
    _seed(repo, gaps={125})
    with caplog.at_level(logging.INFO):
        assert await _filler(_half_of(HOUR0 + 2 * HOUR_MS), repo, clock).step() == 0
    assert _logged(caplog, "taker_hours_off_volume")
    assert not _logged(caplog, "taker_hours_unsettled")


@pytest.mark.parametrize(
    ("buy", "settled"), [(354.0, True), (353.9, False)], ids=["刚好少 1%", "再少一点"]
)
async def test_the_settled_line_is_one_percent(
    repo: MarketRepo,
    clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
    buy: float,
    settled: bool,
) -> None:
    latest = HOUR0 + 9 * HOUR_MS
    _seed(repo, gaps={545})
    source = Official(buy=lambda t: buy if t == latest else 360.0)
    with caplog.at_level(logging.INFO):
        assert await _filler(source, repo, clock).step() == int(settled)
    assert bool(_logged(caplog, "taker_hours_unsettled")) is not settled


async def test_too_much_volume_in_the_latest_hour_is_still_off(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """偏多就不是没收全，照旧按对不上处理。"""
    _seed(repo, gaps={545})
    source = Official(buy=lambda t: 400.0 if t == HOUR0 + 9 * HOUR_MS else 360.0)
    with caplog.at_level(logging.INFO):
        assert await _filler(source, repo, clock).step() == 0
    assert _logged(caplog, "taker_hours_off_volume")


async def test_without_any_complete_hour_the_bars_are_the_only_check(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(repo, gaps=set(range(600)))
    with caplog.at_level(logging.INFO):
        assert await _filler(Official(), repo, clock).step() == 10
    assert _logged(caplog, "taker_hours_stored")[0]["compared_dev_pct"] is None


@pytest.mark.parametrize("error", [CollectorError("超时"), StorageError("锁住"), RuntimeError("x")])
async def test_failures_only_log(
    repo: MarketRepo, clock: ManualClock, error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(repo, gaps={125})
    with caplog.at_level(logging.INFO):
        assert await _filler(Official(error=error), repo, clock).step() == 0
    assert _logged(caplog, "taker_hours_failed")[0]["error"] == type(error).__name__


async def test_the_loop_stops_on_request(repo: MarketRepo, clock: ManualClock) -> None:
    _seed(repo, gaps={125})
    stop = asyncio.Event()
    filler = TakerHourFiller(Official(), "okx", repo, "BTC", clock, interval_s=0.001)
    loop = asyncio.ensure_future(filler.run(stop))
    for _ in range(200):
        await asyncio.sleep(0.005)
        if _stored(repo):
            break
    stop.set()
    await asyncio.wait_for(loop, 1)
    assert _stored(repo) == [2]


def test_it_is_built_only_when_some_venue_publishes_hours(
    repo: MarketRepo, clock: ManualClock
) -> None:
    class Okx(FakePerpVenue):
        async def fetch_taker_hours(
            self, symbol: str, start_ms: int, end_ms: int
        ) -> tuple[TakerHour, ...]:
            return ()

    assert build_taker_hour_filler(Sources(), repo, "BTC", clock) is None
    plain = Sources(rest=(FakePerpVenue("bybit", clock),))
    assert build_taker_hour_filler(plain, repo, "BTC", clock) is None
    with_okx = Sources(rest=(FakePerpVenue("bybit", clock), Okx("okx", clock)))
    assert build_taker_hour_filler(with_okx, repo, "BTC", clock) is not None
