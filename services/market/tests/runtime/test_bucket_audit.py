"""残缺桶的核对：拿同一分钟的 1m K 线查「标着完整、其实漏了成交」的桶，随回补一起跑。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

import pytest

from market.domain import Bar1m, MarketKind, TradeBucket, Venue
from market.domain_p6 import ShortBucket
from market.runtime.backfill import BackfillReport, run_backfill
from market.runtime.bucket_audit import MIN_BASE, SETTLE_MIN, audit_buckets
from market.runtime.testing import FakeFullVenue, FakePerpVenue, FakeSpotVenue, ManualClock
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning, floor_minute
from market.storage import StorageError
from market.storage.repo import MarketRepo

TUNING = Tuning(backfill_chunk_min=360, backfill_max_failures=2)
VOL = 10.0  # 假交易所每根 1m 条的成交量


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


def _bucket(venue: Venue, open_ms: int, vol: float, *, market: MarketKind = "perp") -> TradeBucket:
    return TradeBucket(venue, market, "BTC", open_ms, vol / 2, vol / 2, 5, True)


def _ago(clock: ManualClock, minute: int) -> int:
    return floor_minute(clock.now_ms()) - minute * MINUTE_MS


async def _run(repo: MarketRepo, clock: ManualClock, *venues: Any, **extra: Any) -> BackfillReport:
    options: dict[str, Any] = {"days": 1, "clock": clock, "tuning": TUNING, **extra}
    return await run_backfill(venues, repo, "BTC", **options)


async def test_the_first_backfill_marks_short_buckets_of_every_venue(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    bybit, coinbase = FakePerpVenue("bybit", clock), FakeSpotVenue("coinbase", clock)
    first, second, third = _ago(clock, 300), _ago(clock, 200), _ago(clock, 100)
    repo.upsert_trade_buckets(
        [
            _bucket("bybit", first, 5.0),
            _bucket("bybit", second, 9.0),
            _bucket("bybit", third, VOL),
            _bucket("coinbase", first, 2.0, market="spot"),
        ]
    )
    with caplog.at_level(logging.INFO):
        report = await _run(repo, clock, bybit, coinbase)
    assert report.complete
    lines = {line["venue"]: line for line in _logged(caplog, "short_buckets_found")}
    assert (lines["bybit"]["minutes"], lines["bybit"]["short_base"]) == (2, 6.0)
    assert lines["bybit"]["open_ms"] == [first, second]
    assert (lines["coinbase"]["minutes"], lines["coinbase"]["short_base"]) == (1, 8.0)
    window = (_ago(clock, 400), _ago(clock, 0))
    flows = {bar.open_ms: bar.buy_base for bar in repo.bars_1m("bybit", "perp", "BTC", *window)}
    assert (flows[first], flows[second], flows[third]) == (None, None, VOL / 2)

    caplog.clear()
    with caplog.at_level(logging.INFO):
        await _run(repo, clock, bybit, coinbase)
    assert _logged(caplog, "short_buckets_found") == []  # 再跑一遍没有新的


async def test_the_newest_minutes_wait_for_the_next_pass(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """成交流还可能修订最近两三分钟，这时改标会和它打架。"""
    bybit = FakePerpVenue("bybit", clock)
    fresh, settled = _ago(clock, SETTLE_MIN), _ago(clock, SETTLE_MIN + 1)
    repo.upsert_trade_buckets([_bucket("bybit", fresh, 1.0), _bucket("bybit", settled, 1.0)])

    def gaps() -> set[int]:
        found = repo.flow_gap_minutes("bybit", "perp", "BTC", settled, fresh + MINUTE_MS)
        return set(found)

    await _run(repo, clock, bybit)
    assert gaps() == {settled}
    clock.advance(HOUR_MS)
    await _run(repo, clock, bybit)
    assert gaps() == {settled, fresh}


async def test_the_older_segment_checks_its_own_days(repo: MarketRepo, clock: ManualClock) -> None:
    bybit = FakePerpVenue("bybit", clock)
    old, recent = _ago(clock, 2 * 1440 + 60), _ago(clock, 60)
    repo.upsert_trade_buckets([_bucket("bybit", old, 1.0), _bucket("bybit", recent, 1.0)])

    def is_gap(open_ms: int) -> bool:
        end_ms = open_ms + MINUTE_MS
        return bool(repo.flow_gap_minutes("bybit", "perp", "BTC", open_ms, end_ms))

    await _run(repo, clock, bybit, days=1)
    assert is_gap(recent)
    assert not repo.count_bars_1m("bybit", "perp", "BTC", old, old + MINUTE_MS)
    await _run(repo, clock, bybit, days=3, older_than_days=1)
    assert is_gap(old)


async def test_an_interrupted_pass_does_not_check(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    bybit, stop = FakePerpVenue("bybit", clock), asyncio.Event()
    await _run(repo, clock, bybit)
    repo.upsert_trade_buckets([_bucket("bybit", _ago(clock, 60), 1.0)])
    stop.set()
    with caplog.at_level(logging.INFO):
        assert (await _run(repo, clock, bybit, stop=stop)).stopped
    assert _logged(caplog, "short_buckets_found") == []


async def test_a_failing_check_does_not_fail_the_backfill(
    repo: MarketRepo, clock: ManualClock, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    calls: list[str] = []

    def broken(venue: str, *_: Any, **__: Any) -> tuple[ShortBucket, ...]:
        calls.append(venue)
        raise StorageError("写库失败")

    monkeypatch.setattr(repo, "distrust_short_buckets", broken)
    report = await _run(repo, clock, FakePerpVenue("bybit", clock), FakePerpVenue("okx", clock))
    assert report.complete
    assert calls == ["bybit", "okx"]  # 一家出错，别家照查
    assert len(_logged(caplog, "bucket_audit_failed")) == 2


async def test_venues_whose_bars_carry_their_own_flow_are_left_alone(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    repo.upsert_trade_buckets([_bucket("binance", _ago(clock, 60), 0.5)])
    with caplog.at_level(logging.INFO):
        await _run(repo, clock, FakeFullVenue("binance", clock))
    assert _logged(caplog, "short_buckets_found") == []


def test_quiet_minutes_need_more_than_rounding_to_be_marked(
    repo: MarketRepo, clock: ManualClock
) -> None:
    """清淡的分钟 1% 只有千分之几个币，低于下限的差不算漏。"""
    quiet, short = _ago(clock, 60), _ago(clock, 50)
    base = Bar1m("okx", "perp", "BTC", quiet, 100.0, 101.0, 99.0, 100.0, 0.125)
    repo.upsert_bars_1m([base, replace(base, open_ms=short)])
    repo.upsert_trade_buckets(
        [_bucket("okx", quiet, 0.125 - MIN_BASE / 2), _bucket("okx", short, 0.125 - MIN_BASE * 2)]
    )
    span = (floor_minute(clock.now_ms()) - DAY_MS, clock.now_ms())
    found = audit_buckets(repo, "okx", "perp", "BTC", *span)
    assert [item.open_ms for item in found] == [short]


def test_a_long_span_is_checked_day_by_day_without_missing_the_edges(
    repo: MarketRepo, clock: ManualClock, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    start = floor_minute(clock.now_ms()) - 3 * DAY_MS
    end = start + 2 * DAY_MS + 10 * MINUTE_MS
    edges = [start, start + DAY_MS - MINUTE_MS, start + DAY_MS, end - MINUTE_MS]
    base = Bar1m("okx", "perp", "BTC", start, 100.0, 101.0, 99.0, 100.0, VOL)
    repo.upsert_bars_1m([replace(base, open_ms=t) for t in (*edges, end)])
    repo.upsert_trade_buckets([_bucket("okx", t, 1.0) for t in (*edges, end)])
    spans: list[tuple[int, int]] = []
    real = repo.distrust_short_buckets

    def spied(*key: Any, **limits: Any) -> tuple[ShortBucket, ...]:
        spans.append((key[3], key[4]))
        return real(*key, **limits)

    monkeypatch.setattr(repo, "distrust_short_buckets", spied)
    with caplog.at_level(logging.INFO):
        found = audit_buckets(repo, "okx", "perp", "BTC", start, end)
    assert [item.open_ms for item in found] == edges  # 右端那一分钟不含
    assert max(hi - lo for lo, hi in spans) == DAY_MS
    [line] = _logged(caplog, "short_buckets_found")  # 一条序列只记一行
    assert line["minutes"] == 4
    assert audit_buckets(repo, "okx", "perp", "BTC", start, start) == ()
