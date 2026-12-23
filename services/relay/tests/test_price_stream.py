"""广播器与 /api/stream 的价格通道：block 与 price 并存；慢消费者只留最新价、不堆积、不拖累别人。"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import cast

import httpx
import pytest

from contract import PriceTick
from relay.broadcast import BlockEvent, Broadcaster
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    AsgiStream,
    MutableClock,
    SettingsFactory,
    issue_code,
    login,
    price_body,
    push_block,
    push_price,
)


def _tick(n: int, symbol: str = "BTC") -> PriceTick:
    return PriceTick(symbol=symbol, price=90_000.0 + n, ts_ms=1_000 + n)


async def _cookie(runtime: Runtime) -> dict[str, str]:
    transport = httpx.ASGITransport(app=create_public_app(runtime))
    async with httpx.AsyncClient(transport=transport, base_url="https://relay.test") as c:
        assert (await login(c, issue_code(runtime).plaintext)).status_code == 204
        return {"cookie": f"sid={c.cookies['sid']}"}


async def test_price_fans_out_to_all_subscribers() -> None:
    bus = Broadcaster(queue_size=4, max_subscribers=10)
    a, b = bus.subscribe(), bus.subscribe()
    assert bus.publish_price(_tick(1)) == 2
    assert await a.get() == _tick(1)
    assert await b.get() == _tick(1)
    assert bus.publish_price(_tick(2)) == 2
    assert await a.get() == _tick(2)


async def test_publish_price_without_subscribers() -> None:
    assert Broadcaster(queue_size=1, max_subscribers=1).publish_price(_tick(0)) == 0


async def test_slow_consumer_keeps_only_latest_price_and_is_not_dropped() -> None:
    bus = Broadcaster(queue_size=1, max_subscribers=10)  # 块队列容量 1：价格若进队列早就溢出了
    slow, fast = bus.subscribe(), bus.subscribe()
    for n in range(1_000):
        assert bus.publish_price(_tick(n)) == 2
        assert await fast.get() == _tick(n)  # 快的订阅者每条都收到，不受慢的影响
    assert bus.subscriber_count == 2
    assert not slow.closed
    assert slow.pending == 1  # 一千条价格只占一个槽位
    assert await slow.get() == _tick(999)
    assert slow.pending == 0


async def test_latest_price_is_kept_per_symbol() -> None:
    bus = Broadcaster(queue_size=1, max_subscribers=10)
    sub = bus.subscribe()
    for n in range(5):
        bus.publish_price(_tick(n, "BTC"))
        bus.publish_price(_tick(n, "ETH"))
    assert sub.pending == 2
    got = {(await sub.get()), (await sub.get())}
    assert got == {_tick(4, "BTC"), _tick(4, "ETH")}


async def test_blocks_are_delivered_before_pending_price_and_none_lost() -> None:
    bus = Broadcaster(queue_size=4, max_subscribers=10)
    sub = bus.subscribe()
    bus.publish_price(_tick(1))
    bus.publish(BlockEvent("core", "0" * 64, 1))
    bus.publish_price(_tick(2))
    assert await sub.get() == BlockEvent("core", "0" * 64, 1)
    assert await sub.get() == _tick(2)


async def test_price_flood_does_not_cause_block_overflow() -> None:
    bus = Broadcaster(queue_size=2, max_subscribers=10)
    sub = bus.subscribe()
    bus.publish(BlockEvent("core", "1" * 64, 1))
    for n in range(100):
        bus.publish_price(_tick(n))
    bus.publish(BlockEvent("squeeze", "2" * 64, 2))
    assert bus.subscriber_count == 1  # 价格不占块队列名额
    assert [await sub.get(), await sub.get(), await sub.get()] == [
        BlockEvent("core", "1" * 64, 1),
        BlockEvent("squeeze", "2" * 64, 2),
        _tick(99),
    ]


async def test_closed_subscription_drops_pending_price() -> None:
    bus = Broadcaster(queue_size=1, max_subscribers=10)
    slow = bus.subscribe()
    bus.publish_price(_tick(1))
    for n in range(3):
        bus.publish(BlockEvent("core", f"{n:064x}", n))  # 块队列溢出 → 被关闭
    assert slow.closed
    assert await slow.get() is None
    assert bus.publish_price(_tick(2)) == 0


async def test_get_wakes_up_when_a_price_arrives() -> None:
    import asyncio

    bus = Broadcaster(queue_size=1, max_subscribers=10)
    sub = bus.subscribe()
    waiter = asyncio.create_task(sub.get())
    await asyncio.sleep(0)
    assert not waiter.done()
    bus.publish_price(_tick(7))
    assert await asyncio.wait_for(waiter, timeout=1) == _tick(7)


async def test_stream_receives_both_block_and_price_events(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    app = create_public_app(runtime)
    async with AsgiStream(app, "/api/stream", await _cookie(runtime)) as stream:
        assert (await stream.next_chunk()) == b": connected\n\n"

        assert (await push_block(ingest_client, clock, "market")).status_code == 200
        block = await stream.next_event()
        assert block["event"] == "block"
        assert json.loads(block["data"])["name"] == "market"

        body = price_body(price=97_500.25, ts_ms=clock.now_ms())
        assert (await push_price(ingest_client, clock, body)).status_code == 200
        price = await stream.next_event()
        assert price["event"] == "price"
        assert json.loads(price["data"]) == {
            "symbol": "BTC",
            "price": 97_500.25,
            "ts_ms": clock.now_ms(),
        }

        assert (await push_block(ingest_client, clock, "derivatives")).status_code == 200
        assert json.loads((await stream.next_event())["data"])["name"] == "derivatives"
    assert runtime.broadcaster.subscriber_count == 0


async def test_new_subscriber_gets_current_price_after_blocks(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_block(ingest_client, clock, "core")
    await push_price(ingest_client, clock, price_body(price=88_000.0, ts_ms=clock.now_ms()))
    async with AsgiStream(create_public_app(runtime), "/api/stream", await _cookie(runtime)) as s:
        first, second = await s.next_event(), await s.next_event()
        assert first["event"] == "block"
        assert second["event"] == "price"
        assert json.loads(second["data"])["price"] == 88_000.0


async def test_duplicate_and_stale_ticks_are_not_rebroadcast(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    import pytest

    async with AsgiStream(create_public_app(runtime), "/api/stream", await _cookie(runtime)) as s:
        await s.next_chunk()
        body = price_body(ts_ms=clock.now_ms())
        await push_price(ingest_client, clock, body)
        assert (await s.next_event())["event"] == "price"
        await push_price(ingest_client, clock, body)  # 原样重发
        await push_price(ingest_client, clock, price_body(price=1.0, ts_ms=clock.now_ms() - 1))
        with pytest.raises(TimeoutError):
            await s.next_event(wait_s=0.2)


async def test_slow_stream_gets_only_latest_price_while_fast_stream_is_unaffected(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    rt = build_runtime(make_settings(sse_queue_size=1), clock)
    try:
        app = create_public_app(rt)
        headers = await _cookie(rt)
        async with (
            AsgiStream(app, "/api/stream", headers) as slow,
            AsgiStream(app, "/api/stream", headers) as fast,
        ):
            await slow.next_chunk()
            await fast.next_chunk()
            # 不让出事件循环连续推 200 条：两个订阅者都来不及消费，但都不会被踢
            for n in range(200):
                rt.broadcaster.publish_price(_tick(n))
            assert rt.broadcaster.subscriber_count == 2
            for stream in (fast, slow):
                event = await stream.next_event()
                assert event["event"] == "price"
                assert json.loads(event["data"])["price"] == 90_199.0  # 只有最新一条
            # 之后两条流都还活着，照常收到新的事件
            rt.broadcaster.publish(BlockEvent("core", "a" * 64, 5))
            assert (await slow.next_event())["event"] == "block"
            assert (await fast.next_event())["event"] == "block"
    finally:
        rt.close()


async def test_event_stream_without_price_source_still_forwards_prices() -> None:
    """`initial_prices` 可省略（既有调用方不必改）：连接时不补发价格，之后的价格照常转发。"""
    from relay.sse import CONNECTED_COMMENT, event_stream

    bus = Broadcaster(queue_size=1, max_subscribers=1)

    async def valid() -> bool:
        return True

    # event_stream 的声明类型是 AsyncIterator；它实际是异步生成器，这里要用 aclose() 模拟断开
    stream = cast(
        "AsyncGenerator[bytes]",
        event_stream(bus, initial=lambda: (), ping_s=5, clock=MutableClock(), still_valid=valid),
    )
    assert await anext(stream) == CONNECTED_COMMENT
    bus.publish_price(_tick(3))
    chunk = await anext(stream)
    assert chunk == b'event: price\ndata: {"symbol":"BTC","price":90003.0,"ts_ms":1003}\n\n'
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_event_stream_rechecks_session_while_prices_keep_flowing() -> None:
    """R-1：价格事件持续不断时，会话复查与 ping 仍按 `ping_s` 发生；会话失效即关流。"""
    from relay.sse import CONNECTED_COMMENT, event_stream

    bus = Broadcaster(queue_size=4, max_subscribers=1)
    now = [0.0]
    valid_flags = [True, False]
    checks: list[float] = []

    async def still_valid() -> bool:
        checks.append(now[0])
        return valid_flags.pop(0)

    stream = cast(
        "AsyncGenerator[bytes]",
        event_stream(
            bus,
            initial=lambda: (),
            ping_s=1.0,
            clock=MutableClock(),
            still_valid=still_valid,
            monotonic=lambda: now[0],
        ),
    )
    assert await anext(stream) == CONNECTED_COMMENT
    chunks: list[bytes] = []
    # 每 0.4 秒一条价格（远小于 ping_s），事件永不间断
    for n in range(10):
        now[0] += 0.4
        bus.publish_price(_tick(n))
        try:
            chunks.append(await anext(stream))
            if chunks[-1].startswith(b"event: ping"):
                chunks.append(await anext(stream))
        except StopAsyncIteration:
            break
    else:
        pytest.fail("会话已失效，但事件流在持续推价时一直没有关闭")
    assert checks == [pytest.approx(1.6), pytest.approx(2.8)]  # 每满一个 ping_s 复查一次
    assert sum(chunk.startswith(b"event: ping") for chunk in chunks) == 1
    assert bus.subscriber_count == 0  # 关流后已退订，名额释放
