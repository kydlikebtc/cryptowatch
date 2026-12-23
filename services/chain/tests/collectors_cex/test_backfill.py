"""历史回补：分片、续传、失败隔离、中断。"""

from __future__ import annotations

import asyncio

import pytest

from chain.collectors.cex.backfill import (
    DEFAULT_PLAN,
    MAX_CONSECUTIVE_FAILURES,
    SeriesPlan,
    chunk_windows,
    run_cex_backfill,
)
from chain.domain import CexVenue, OiPoint
from chain.testing import FakeBinance, FakeBybit, FakeOkx, ManualClock, MemoryChainStore

from .rest_support import DAY_MS, HOUR_MS, NOW_MS, STEP_5M

LAST = NOW_MS // STEP_5M * STEP_5M
SMALL: dict[CexVenue, tuple[SeriesPlan, ...]] = {"binance": (SeriesPlan("oi", "5m", 1, 100),)}


def test_chunk_windows_are_aligned_newest_first() -> None:
    assert chunk_windows(150, 1_050, 400) == ((800, 1_050), (400, 800), (150, 400))
    assert chunk_windows(0, 800, 400) == ((400, 800), (0, 400))
    assert chunk_windows(5, 5, 400) == ()


async def test_full_plan_matches_spec() -> None:
    clock = ManualClock(NOW_MS)
    store = MemoryChainStore()
    sources = [FakeBinance(clock), FakeBybit(clock), FakeOkx(clock)]
    report = await run_cex_backfill(sources, store, "BTC", clock=clock)
    assert report.complete
    assert report.failed == 0
    names = [item.name for item in report.series]
    assert len(names) == len(set(names)) == 4 + 2 + 9
    assert {"okx.taker.1h", "bybit.ratio.all_account.5m", "okx.ratio.top_account.1h"} <= set(names)
    spans = {
        "binance": store.oi_points("binance", "BTC", "5m", 0, NOW_MS),
        "okx_1h": store.oi_points("okx", "BTC", "1h", 0, NOW_MS),
        "okx_5m": store.oi_points("okx", "BTC", "5m", 0, NOW_MS),
    }
    days = {name: (rows[-1].ts_ms - rows[0].ts_ms) / DAY_MS for name, rows in spans.items()}
    assert days == pytest.approx({"binance": 30, "okx_1h": 60, "okx_5m": 5}, abs=0.3)
    assert spans["binance"][-1].ts_ms == LAST - STEP_5M
    taker = store.taker_points("okx", "BTC", "1h", 0, NOW_MS)
    assert taker[-1].ts_ms == NOW_MS // HOUR_MS * HOUR_MS - HOUR_MS


def test_default_plan_pages_do_not_exceed_interface_limits() -> None:
    limits = {("binance", "oi"): 500, ("bybit", "oi"): 200, ("bybit", "ratio"): 500}
    for venue, plans in DEFAULT_PLAN.items():
        for plan in plans:
            ceiling = 100 if venue == "okx" else limits.get((venue, plan.metric), 500)
            assert plan.chunk <= ceiling


async def test_rerun_requests_nothing_and_partial_resumes() -> None:
    clock = ManualClock(NOW_MS)
    store = MemoryChainStore()
    source = FakeBinance(clock)
    await run_cex_backfill([source], store, "BTC", clock=clock, plan=SMALL)
    first = len(source.base.called("fetch_oi_history"))
    report = await run_cex_backfill([source], store, "BTC", clock=clock, plan=SMALL)
    assert len(source.base.called("fetch_oi_history")) == first
    assert report.series[0].skipped == report.series[0].chunks

    store._oi.delete(lambda r: r.ts_ms == LAST - 150 * STEP_5M)  # 挖掉中间一个点
    report = await run_cex_backfill([source], store, "BTC", clock=clock, plan=SMALL)
    assert (report.series[0].fetched, report.points) == (1, 100)


async def test_stop_keeps_progress() -> None:
    clock = ManualClock(NOW_MS)
    store = MemoryChainStore()
    stop = asyncio.Event()

    class Stopping(FakeBinance):
        async def fetch_oi_history(
            self, symbol: str, start_ms: int, end_ms: int, res: str
        ) -> list[OiPoint]:
            stop.set()
            return await FakeBinance.fetch_oi_history(self, symbol, start_ms, end_ms, res)

    report = await run_cex_backfill([Stopping(clock)], store, "BTC", clock=clock, stop=stop)
    assert not report.complete
    assert report.series[0].fetched == 1
    assert all(item.stopped for item in report.series)
    assert store.oi_points("binance", "BTC", "5m", 0, NOW_MS)

    resumed = await run_cex_backfill([FakeBinance(clock)], store, "BTC", clock=clock)
    assert resumed.complete
    assert resumed.series[0].skipped == 1


class _Flaky(FakeBinance):
    """OI 全部失败；比率的第一片失败一次。"""

    failed_once = False

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[OiPoint]:
        self.base.calls.append(("oi",))
        raise RuntimeError("交易所故障")


async def test_failures_are_isolated() -> None:
    clock = ManualClock(NOW_MS)
    store = MemoryChainStore()
    broken = _Flaky(clock)
    report = await run_cex_backfill([broken, FakeBybit(clock)], store, "BTC", clock=clock)
    by_name = {item.name: item for item in report.series}
    abandoned = by_name["binance.oi.5m"]
    assert len(broken.base.called("oi")) == MAX_CONSECUTIVE_FAILURES
    assert abandoned.failed == abandoned.chunks  # 放弃的也计入，不会被误报为完成
    assert not report.complete
    others = [item for name, item in by_name.items() if name != "binance.oi.5m"]
    assert all(item.complete and item.points > 8_000 for item in others)


async def test_store_failure_and_gaps_are_reported() -> None:
    clock = ManualClock(NOW_MS)

    class Sparse(FakeBinance):
        async def fetch_oi_history(
            self, symbol: str, start_ms: int, end_ms: int, res: str
        ) -> list[OiPoint]:
            rows = await FakeBinance.fetch_oi_history(self, symbol, start_ms, end_ms, res)
            return rows[1:]

    report = await run_cex_backfill(
        [Sparse(clock)], MemoryChainStore(), "BTC", clock=clock, plan=SMALL
    )
    assert report.complete
    assert report.series[0].missing == report.series[0].fetched

    class Broken(MemoryChainStore):
        def upsert_oi(self, points: object) -> int:
            raise OSError("disk full")

    failed = await run_cex_backfill([FakeBinance(clock)], Broken(), "BTC", clock=clock, plan=SMALL)
    assert not failed.complete


async def test_unsupported_metrics_are_skipped() -> None:
    clock = ManualClock(NOW_MS)
    plan: dict[CexVenue, tuple[SeriesPlan, ...]] = {"binance": (SeriesPlan("taker", "1h", 1, 10),)}
    report = await run_cex_backfill(
        [FakeBinance(clock)], MemoryChainStore(), "BTC", clock=clock, plan=plan
    )
    assert report.series == ()
