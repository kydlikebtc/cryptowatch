"""实时价泵：每秒最多一次、不重复推、行情流中断退回 REST 轮询并标记健康、恢复后切回。"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from market.domain import LastPrice, PriceSnap
from market.runtime.price import PriceConfig, PricePump
from market.runtime.testing import BASE_PRICE, FakeFullVenue, FakePriceStream, ManualClock
from publish import Publisher

from .conftest import Relay

CFG = PriceConfig("BTC", push_interval_s=1.0, stale_s=5.0, poll_interval_s=2.0, restart_s=0.0)


def polling(p: PricePump) -> bool:
    return p.polling


def tick(clock: ManualClock, price: float) -> LastPrice:
    return LastPrice("binance", "BTC", price, clock.now_ms())


def pump(
    clock: ManualClock, publisher: Publisher, *, stream: bool = True, fallback: bool = True
) -> tuple[PricePump, FakeFullVenue]:
    rest = FakeFullVenue("binance", clock)
    return (
        PricePump(
            FakePriceStream() if stream else None, rest if fallback else None, publisher, clock, CFG
        ),
        rest,
    )


async def test_pushes_at_most_once_per_interval_and_never_repeats(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    p, _ = pump(clock, publisher)
    assert await p.step() is False  # 还没有价格

    p.on_tick(tick(clock, 97_000.0))
    assert await p.step() is True
    assert await p.step() is False  # 同一笔不重复推

    for i in range(1, 10):  # 一秒内来了很多笔
        clock.advance(100)
        p.on_tick(tick(clock, 97_000.0 + i))
        await p.step()
    assert len(relay.prices) == 1

    clock.advance(100)  # 满一秒：推最新的一笔
    assert await p.step() is True
    assert relay.prices == [
        {"symbol": "BTC", "price": 97_000.0, "ts_ms": clock.now_ms() - 1000},
        {"symbol": "BTC", "price": 97_009.0, "ts_ms": clock.now_ms() - 100},
    ]
    assert p.pushes == 2
    assert p.latest() is not None
    assert not polling(p)
    assert p.health() == ()


async def test_stale_stream_falls_back_to_rest_polling_and_marks_health(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    p, rest = pump(clock, publisher)
    p.on_tick(tick(clock, 97_000.0))
    await p.step()
    stream_ms = clock.now_ms()

    clock.advance(5_001)  # 行情流超过 5 秒没有新价
    assert await p.step() is True
    assert polling(p)
    assert len(rest.called("fetch_prices")) == 1
    assert relay.prices[-1] == {"symbol": "BTC", "price": BASE_PRICE + 5, "ts_ms": clock.now_ms()}
    (health,) = p.health()
    assert (health.source, health.ok, health.last_ok_ms) == ("binance.ws", False, stream_ms)
    assert health.error == "行情流中断，已退回 REST 轮询"

    clock.advance(1_000)  # 轮询间隔 2 秒：这一拍不轮询，也没有新价可推
    assert await p.step() is False
    assert len(rest.called("fetch_prices")) == 1
    clock.advance(1_000)
    assert await p.step() is True
    assert len(rest.called("fetch_prices")) == 2

    clock.advance(1_000)  # 行情流恢复
    p.on_tick(tick(clock, 98_000.0))
    assert await p.step() is True
    assert not polling(p)
    assert p.health() == ()
    assert relay.prices[-1]["price"] == 98_000.0


async def test_failed_poll_and_failed_push_are_tolerated(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    p, rest = pump(clock, publisher, stream=False)
    rest.fail = {"fetch_prices"}
    assert await p.step() is False
    assert polling(p)
    assert p.health()[0].error == "未装配行情流，实时价来自 REST 轮询"

    rest.fail = set()
    relay.status = 500
    clock.advance(2_000)
    assert await p.step() is False  # 推送失败：不抛异常
    assert relay.prices == []


async def test_no_stream_data_and_no_fallback_is_reported(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    p, _ = pump(clock, publisher, fallback=False)
    clock.advance(6_000)
    assert await p.step() is False
    assert p.health()[0].error == "行情流中断，且没有可用的 REST 兜底"


async def test_run_consumes_the_stream_until_cancelled(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    stream = FakePriceStream()
    rest = FakeFullVenue("binance", clock)
    fast = PriceConfig("BTC", push_interval_s=0.01, stale_s=5.0, poll_interval_s=2.0, restart_s=0.0)
    p = PricePump(stream, rest, publisher, clock, fast)
    task = asyncio.ensure_future(p.run())
    stream.queue.put_nowait(tick(clock, 97_123.0))

    await asyncio.wait_for(relay.until(lambda: bool(relay.prices)), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert relay.prices[0]["price"] == 97_123.0


async def test_crashing_stream_is_restarted_and_step_errors_do_not_kill_the_loop(
    clock: ManualClock, publisher: Publisher, relay: Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Crashy(FakePriceStream):
        attempts = 0

        async def ticks(self, symbol: str):  # type: ignore[no-untyped-def]
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("行情流崩了")
            yield LastPrice("binance", "BTC", 97_500.0, 1)
            await asyncio.Event().wait()

        def health(self):  # type: ignore[no-untyped-def]
            raise RuntimeError("health 也坏了")

    stream = Crashy()
    fast = PriceConfig("BTC", push_interval_s=0.01, stale_s=5.0, poll_interval_s=2.0, restart_s=0.0)
    p = PricePump(stream, None, publisher, clock, fast)
    real_step, calls = p.step, 0

    async def flaky_step() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("第一拍出错")
        return await real_step()

    monkeypatch.setattr(p, "step", flaky_step)
    task = asyncio.ensure_future(p.run())

    await asyncio.wait_for(relay.until(lambda: bool(relay.prices)), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.attempts == 2
    assert relay.prices[0]["price"] == 97_500.0
    clock.advance(10_000)
    await real_step()
    assert p.health()[0].source == "binance.ws"  # 流的 health() 坏了也给得出条目


async def test_fallback_tick_carries_the_exchange_timestamp_not_the_local_clock(
    clock: ManualClock, publisher: Publisher, relay: Relay
) -> None:
    """U-9：兜底价与行情流用同一只钟（交易所时刻）。

    本机时钟比交易所快 5 秒时，若兜底价打本机时刻，行情流恢复后约 5 秒内的成交都会被中继与
    前端当成「更旧的价」丢掉。
    """
    skew_ms = 5_000

    class ExchangeTimedRest(FakeFullVenue):
        async def fetch_prices(self, symbol: str) -> PriceSnap:
            snap = await super().fetch_prices(symbol)
            return replace(snap, ts_ms=self.clock.now_ms() - skew_ms)

    rest = ExchangeTimedRest("binance", clock)
    p = PricePump(FakePriceStream(), rest, publisher, clock, CFG)
    clock.advance(5_001)  # 行情流一直没来价 → 兜底
    assert await p.step() is True
    fallback_ts = clock.now_ms() - skew_ms
    assert relay.prices[-1]["ts_ms"] == fallback_ts

    clock.advance(1_000)  # 行情流恢复：成交时刻是交易所的钟，比本机慢 5 秒
    ws_tick = LastPrice("binance", "BTC", 97_123.0, clock.now_ms() - skew_ms)
    p.on_tick(ws_tick)
    assert await p.step() is True
    assert relay.prices[-1] == {"symbol": "BTC", "price": 97_123.0, "ts_ms": ws_tick.ts_ms}
    assert ws_tick.ts_ms > fallback_ts  # 时刻单调：下游不会把它当旧价丢弃
