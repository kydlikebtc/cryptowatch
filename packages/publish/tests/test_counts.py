"""近一小时的发布计数：滚动、不增长、时钟跳变不丢；以及写进状态文件的那组指标。"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from typing import Any

import httpx
import pytest
import respx

from contract.samples import build_price_tick, build_squeeze_envelope
from publish import HourlyCounts, PublishConfig, Publisher, PublishTotals, read_vitals

T0 = 1_797_984_000_000
MINUTE = 60_000
URL = "http://relay.test/ingest/blocks/squeeze"


@dataclass
class Clock:
    ms: int = T0

    def now_ms(self) -> int:
        return self.ms


def test_starts_at_zero() -> None:
    assert HourlyCounts(Clock()).totals() == PublishTotals(0, 0, 0)


def test_counts_leave_the_window_after_an_hour() -> None:
    clock = Clock()
    counts = HourlyCounts(clock)
    counts.add("ok")
    counts.add("retry")
    clock.ms += 59 * MINUTE + 59_999
    counts.add("gave_up")
    assert counts.totals() == PublishTotals(1, 1, 1)
    clock.ms += 1
    assert counts.totals() == PublishTotals(0, 0, 1)
    clock.ms += 60 * MINUTE
    assert counts.totals() == PublishTotals()


def test_memory_stays_bounded_over_weeks() -> None:
    clock = Clock()
    counts = HourlyCounts(clock)
    for _ in range(5000):
        clock.ms += 5 * MINUTE // 2
        counts.add("ok")
    assert counts.totals() == PublishTotals(ok=24)
    assert len(counts._buckets) <= 60


def test_a_clock_moved_back_keeps_what_already_happened() -> None:
    clock = Clock()
    counts = HourlyCounts(clock)
    counts.add("gave_up")
    clock.ms += MINUTE
    counts.add("gave_up")
    clock.ms -= 6 * 60 * MINUTE
    counts.add("ok")
    assert counts.totals() == PublishTotals(ok=1, gave_up=2)
    clock.ms += 60 * MINUTE
    assert counts.totals() == PublishTotals(), "并进回拨后的那一分钟，一小时后照常过期"


async def _instantly(_delay: float) -> None:
    return None


def _publisher(client: httpx.AsyncClient, **overrides: Any) -> Publisher:
    cfg = PublishConfig(base_url="http://relay.test", secret="s", retries=2, backoff_s=0.5)
    return Publisher(client, cfg, Clock(), **{"sleep": _instantly, **overrides})


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ([204], PublishTotals(ok=1)),
        ([503, 204], PublishTotals(ok=1, retry=1)),
        ([503, 503, 503], PublishTotals(retry=2, gave_up=1)),
        ([401], PublishTotals(gave_up=1)),
    ],
    ids=["ok", "retried", "exhausted", "rejected"],
)
async def test_publisher_counts_each_block_once(
    answers: list[int], expected: PublishTotals, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(URL).mock(side_effect=[httpx.Response(code) for code in answers])
    async with httpx.AsyncClient() as client:
        publisher = _publisher(client)
        await publisher.publish(build_squeeze_envelope())
    assert publisher.counts.totals() == expected


async def test_a_crash_counts_as_given_up() -> None:
    async def broken(_delay: float) -> None:
        raise RuntimeError("意外")

    transport = httpx.MockTransport(lambda _request: httpx.Response(503))
    async with httpx.AsyncClient(transport=transport) as client:
        publisher = _publisher(client, sleep=broken)
        assert await publisher.publish(build_squeeze_envelope()) is False
    assert publisher.counts.totals() == PublishTotals(retry=1, gave_up=1)


async def test_being_cancelled_counts_as_given_up_and_still_cancels() -> None:
    """中继连不上时，行情服务到点就取消还没发出去的块：这也是没发出去。"""
    waiting = asyncio.Event()

    async def forever(_delay: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    transport = httpx.MockTransport(lambda _request: httpx.Response(503))
    async with httpx.AsyncClient(transport=transport) as client:
        publisher = _publisher(client, sleep=forever)
        task = asyncio.create_task(publisher.publish(build_squeeze_envelope()))
        await waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert publisher.counts.totals() == PublishTotals(retry=1, gave_up=1)


async def test_live_prices_are_not_counted(respx_mock: respx.MockRouter) -> None:
    """实时价每秒一条，算进来会把块的失败淹没。"""
    respx_mock.post("http://relay.test/ingest/price").mock(return_value=httpx.Response(503))
    async with httpx.AsyncClient() as client:
        publisher = _publisher(client)
        await publisher.publish_price(build_price_tick())
    assert publisher.counts.totals() == PublishTotals()


def test_vitals_carry_memory_and_counts() -> None:
    counts = HourlyCounts(Clock())
    counts.add("retry")
    vitals = read_vitals(counts)
    assert vitals.rss_mb is not None
    assert vitals.rss_peak_mb is not None
    assert 5 < vitals.rss_mb <= vitals.rss_peak_mb * 1.05
    assert (vitals.publish_ok_1h, vitals.publish_retry_1h, vitals.publish_gave_up_1h) == (0, 1, 0)


def test_vitals_without_a_publisher_are_unknown_not_zero() -> None:
    row = asdict(read_vitals(None))
    assert set(row) == {
        "rss_mb", "rss_peak_mb", "publish_ok_1h", "publish_retry_1h", "publish_gave_up_1h",
    }  # fmt: skip
    assert row["publish_ok_1h"] is None
