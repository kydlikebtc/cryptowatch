"""令牌桶限流。"""

from __future__ import annotations

import pytest

from squeeze.collectors.ratelimit import TokenBucket


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _bucket(rate: float, capacity: float, t: FakeTime) -> TokenBucket:
    return TokenBucket(rate, capacity, monotonic=t.monotonic, sleep=t.sleep)


async def test_burst_within_capacity_does_not_wait() -> None:
    t = FakeTime()
    bucket = _bucket(2.0, 4.0, t)
    waited = [await bucket.acquire() for _ in range(4)]
    assert waited == [0.0, 0.0, 0.0, 0.0]
    assert t.sleeps == []


async def test_waits_for_refill_when_empty() -> None:
    t = FakeTime()
    bucket = _bucket(2.0, 2.0, t)
    await bucket.acquire(2.0)
    waited = await bucket.acquire(1.0)
    assert waited == pytest.approx(0.5)
    assert t.sleeps == [pytest.approx(0.5)]


async def test_cost_is_weighted() -> None:
    t = FakeTime()
    bucket = _bucket(10.0, 40.0, t)
    await bucket.acquire(40.0)
    waited = await bucket.acquire(10.0)
    assert waited == pytest.approx(1.0)


async def test_refill_is_capped_at_capacity() -> None:
    t = FakeTime()
    bucket = _bucket(1.0, 2.0, t)
    await bucket.acquire(2.0)
    t.now += 1000.0
    assert await bucket.acquire(2.0) == 0.0
    assert await bucket.acquire(1.0) == pytest.approx(1.0)


async def test_cost_above_capacity_is_clamped() -> None:
    t = FakeTime()
    bucket = _bucket(1.0, 5.0, t)
    assert await bucket.acquire(50.0) == 0.0
    assert await bucket.acquire(5.0) == pytest.approx(5.0)


@pytest.mark.parametrize(("rate", "capacity"), [(0.0, 1.0), (-1.0, 1.0), (1.0, 0.0)])
def test_rejects_non_positive_config(rate: float, capacity: float) -> None:
    with pytest.raises(ValueError, match="必须为正数"):
        TokenBucket(rate, capacity)


async def test_rejects_non_positive_cost() -> None:
    with pytest.raises(ValueError, match="cost"):
        await TokenBucket(1.0, 1.0).acquire(0.0)
