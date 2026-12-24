"""成交流落库任务：逐桶写库、写库失败留待重试、取消时落库、崩溃后重启。"""

from __future__ import annotations

import asyncio
import logging

import pytest

from market.domain import TradeBucket
from market.runtime.streams import TradeIngest
from market.runtime.testing import FakeTradeStream, make_bar
from market.runtime.tuning import MINUTE_MS, Tuning
from market.storage import StorageError
from market.storage.repo import MarketRepo

T0 = 1_797_674_400_000
TUNING = Tuning(stream_restart_s=0.0, pending_buckets_max=2)


def bucket(i: int, *, complete: bool = True) -> TradeBucket:
    return TradeBucket("bybit", "perp", "BTC", T0 + i * MINUTE_MS, 3.0, 1.0, 5, complete)


async def run_until_drained(ingest: TradeIngest, stream: FakeTradeStream) -> None:
    task = asyncio.ensure_future(ingest.run())
    await asyncio.wait_for(stream.drained.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_buckets_are_stored_and_fill_bar_buy_sell(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([make_bar("bybit", "perp", "BTC", T0 + i * MINUTE_MS) for i in range(2)])
    stream = FakeTradeStream("bybit", "perp", [bucket(0), bucket(1, complete=False)])
    ingest = TradeIngest(stream, repo, "BTC", TUNING)

    await run_until_drained(ingest, stream)

    bars = repo.bars_1m("bybit", "perp", "BTC", T0, T0 + 10 * MINUTE_MS)
    assert (bars[0].buy_base, bars[0].sell_base) == (3.0, 1.0)
    assert bars[1].buy_base is None  # 不完整的桶存了，但不并入
    assert ingest.pending == 0


async def test_storage_failure_keeps_buckets_until_shutdown_flush(
    repo: MarketRepo, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repo.upsert_bars_1m([make_bar("bybit", "perp", "BTC", T0 + i * MINUTE_MS) for i in range(4)])
    real = repo.upsert_trade_buckets
    healthy = False

    def flaky(buckets: object) -> int:
        if not healthy:
            raise StorageError("库被锁住")
        return real(buckets)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "upsert_trade_buckets", flaky)
    stream = FakeTradeStream("bybit", "perp", [bucket(0), bucket(1), bucket(2)])
    ingest = TradeIngest(stream, repo, "BTC", TUNING)
    task = asyncio.ensure_future(ingest.run())
    await asyncio.wait_for(stream.drained.wait(), timeout=2)
    assert ingest.pending == 2  # 上限 2：最旧的一个被丢弃并记日志
    assert "trade_buckets_dropped" in caplog.text

    healthy = True  # 退出时库恢复了：取消任务会把内存里的桶落库
    task.cancel()
    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        await task

    bars = repo.bars_1m("bybit", "perp", "BTC", T0, T0 + 10 * MINUTE_MS)
    assert [b.buy_base for b in bars] == [None, 3.0, 3.0, None]
    assert ingest.pending == 0
    assert ingest.flush() is True
    stopped = [r for r in caplog.records if r.getMessage() == "trade_ingest_stopped"]
    assert stopped
    assert stopped[-1].__dict__["ctx"]["flushed"] is True


async def test_crashed_stream_is_restarted(
    repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    stream = FakeTradeStream("okx", "perp", [bucket(0)], crash_first=True)
    ingest = TradeIngest(stream, repo, "BTC", TUNING)
    await run_until_drained(ingest, stream)
    assert stream.iterations == 2
    assert "trade_stream_crashed" in caplog.text


async def test_stream_that_ends_is_restarted_too(repo: MarketRepo) -> None:
    class Ending(FakeTradeStream):
        async def buckets(self, symbol: str):  # type: ignore[no-untyped-def]
            self.iterations += 1
            if self.iterations >= 3:
                self.drained.set()
                await asyncio.Event().wait()
            yield bucket(self.iterations)

    stream = Ending("bybit", "perp", ())
    ingest = TradeIngest(stream, repo, "BTC", TUNING)
    await run_until_drained(ingest, stream)
    assert stream.iterations == 3


async def test_revision_still_pending_at_shutdown_is_stored(repo: MarketRepo) -> None:
    """停机时流里还攒着修订：取消之后也要落库，否则那一分钟永远停在修订之前。"""
    repo.upsert_bars_1m([make_bar("bybit", "perp", "BTC", T0)])

    unsent = [TradeBucket("bybit", "perp", "BTC", T0, 7.0, 2.0, 9, True)]

    class Revising(FakeTradeStream):
        def take_unsent(self) -> tuple[TradeBucket, ...]:
            return tuple(unsent.pop() for _ in range(len(unsent)))

    stream = Revising("bybit", "perp", [bucket(0)])
    await run_until_drained(TradeIngest(stream, repo, "BTC", TUNING), stream)

    (bar,) = repo.bars_1m("bybit", "perp", "BTC", T0, T0 + MINUTE_MS)
    assert (bar.buy_base, bar.sell_base) == (7.0, 2.0)
