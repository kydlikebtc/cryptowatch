"""通用强平流：实录报文回放、空分钟、断线缺口、坏报文、订阅被拒、健康与优雅关闭。"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from contextlib import aclosing
from dataclasses import replace

import pytest

from market.collectors.cex.binance_liq_ws import BinanceLiqCodec
from market.collectors.cex.bybit_liq_ws import BybitLiqCodec
from market.collectors.cex.liq_agg import LiqAggConfig
from market.collectors.cex.liq_ws import LiqCodec, WsLiqStream
from market.collectors.cex.transport_ws import WsConfig, WsTransportError
from market.domain import SourceHealth
from market.domain_p2 import LiqBucket
from market.ports import LiqStream

from .fakes import (
    FAST,
    MINUTE_MS,
    Drop,
    FakeConn,
    FakeConnect,
    Jump,
    ManualClock,
    Msg,
    Step,
    recorded,
)

T0 = 1_797_997_080_000  # 币安实录所在的整分钟
LISTED = '{"result":["btcusdt@forceOrder"],"id":1}'
BYBIT_ACK = '{"success":true,"ret_msg":"","conn_id":"c1","req_id":"","op":"subscribe"}'
ROOMY = replace(FAST, idle_timeout_s=300.0)  # 回放里时钟会跳一分多钟，别让健康判成静默
GRACE_MS = 3_000


def _force_order(ts_ms: int, side: str, qty: str, avg: str) -> str:
    order = {"s": "BTCUSDT", "S": side, "q": qty, "p": avg, "ap": avg, "z": qty, "T": ts_ms}
    return json.dumps({"e": "forceOrder", "E": ts_ms + 1_000, "o": order})


def _bybit_liq(ts_ms: int, side: str, size: str, price: str) -> str:
    row = {"T": ts_ms, "s": "BTCUSDT", "S": side, "v": size, "p": price}
    return json.dumps(
        {"topic": "allLiquidation.BTCUSDT", "type": "snapshot", "ts": ts_ms, "data": [row]}
    )


def _stream(
    connect: FakeConnect,
    clock: ManualClock,
    codec: LiqCodec | None = None,
    config: WsConfig = ROOMY,
) -> WsLiqStream:
    return WsLiqStream(
        codec or BinanceLiqCodec(),
        connect=connect,
        config=config,
        clock=clock,
        agg=LiqAggConfig(grace_ms=GRACE_MS),
    )


async def _collect(stream: WsLiqStream, count: int) -> tuple[list[LiqBucket], list[SourceHealth]]:
    """取前 `count` 个桶，并在每个桶产出时记录一次健康快照。"""
    buckets: list[LiqBucket] = []
    healths: list[SourceHealth] = []
    async with asyncio.timeout(3), aclosing(stream.buckets("BTC")) as iterator:
        async for bucket in iterator:
            buckets.append(bucket)
            healths.append(stream.health())
            if len(buckets) == count:
                break
    return buckets, healths


async def test_replays_recorded_binance_liquidations_into_a_complete_minute() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(LISTED, T0 - 30_000),
        *recorded("binance", "forceOrder_btcusdt"),
        Jump(T0 + MINUTE_MS + GRACE_MS + 500),
    ]
    connect = FakeConnect(clock, [FakeConn(clock, steps)])
    stream = _stream(connect, clock)
    assert isinstance(stream, LiqStream)
    assert stream.venue == "binance"
    assert stream.health() == SourceHealth(source="binance.liq.ws", ok=False, error="尚未连接")

    (partial, full), healths = await _collect(stream, 2)

    assert connect.urls == ["wss://fstream.binance.com/market/ws/btcusdt@forceOrder"]
    assert connect.conns[0].sent[0] == '{"method":"LIST_SUBSCRIPTIONS","id":1}'
    assert (partial.open_ms, partial.complete) == (
        T0 - MINUTE_MS,
        False,
    )  # 订阅后的第一个不完整分钟
    assert dataclasses.replace(full, long_usd=0.0) == LiqBucket(
        venue="binance",
        symbol="BTC",
        open_ms=T0,
        long_usd=0.0,
        short_usd=0.0,
        events=3,
        complete=True,
        lower_bound=True,  # 官方文档：每个标的 1000ms 内只推最大的一条
    )
    assert full.long_usd == pytest.approx(15_644.4896)  # 三条实录强平单都是卖单：多头被强平
    assert healths[-1].ok is True
    assert healths[-1].last_ok_ms == 1_797_997_128_235  # 实录里最后一条报文的接收时刻
    assert healths[-1].latency_ms == 1_797_997_128_235 - 1_797_997_127_152
    assert stream.health().error == "尚未连接"  # 迭代结束后回到未连接
    assert connect.conns[0].closed


async def test_quiet_market_still_yields_a_zero_bucket_every_minute() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [Msg(LISTED, T0 - 30_000), Jump(T0 + 2 * MINUTE_MS + GRACE_MS + 500)]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock)

    buckets, _ = await _collect(stream, 3)

    assert [(b.open_ms, b.complete) for b in buckets] == [
        (T0 - MINUTE_MS, False),
        (T0, True),
        (T0 + MINUTE_MS, True),
    ]
    assert all(b.total_usd == 0.0 and b.events == 0 for b in buckets)


async def test_bybit_reports_both_sides_and_is_not_a_lower_bound() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(BYBIT_ACK, T0 - 30_000),
        Msg(_bybit_liq(T0 + 5_000, "Buy", "0.5", "47000"), T0 + 5_300),
        Msg(_bybit_liq(T0 + 9_000, "Sell", "0.1", "47100"), T0 + 9_300),
        Jump(T0 + MINUTE_MS + GRACE_MS + 500),
    ]
    connect = FakeConnect(clock, [FakeConn(clock, steps)])
    stream = _stream(connect, clock, BybitLiqCodec())

    (_, full), healths = await _collect(stream, 2)

    assert connect.conns[0].sent[0] == '{"op":"subscribe","args":["allLiquidation.BTCUSDT"]}'
    assert full == LiqBucket("bybit", "BTC", T0, 23_500.0, 4_710.0, 2, True, False)
    assert healths[-1].source == "bybit.liq.ws"


async def test_disconnect_marks_the_gap_and_the_stream_recovers() -> None:
    clock = ManualClock(T0 - 30_000)
    first = FakeConn(
        clock,
        [
            Msg(LISTED, T0 - 30_000),
            Msg(_force_order(T0 + 5_000, "SELL", "1", "47000"), T0 + 6_100),
            Drop("reset by peer", T0 + 20_000),
        ],
    )
    second = FakeConn(
        clock,
        [
            Msg(LISTED, T0 + 70_000),
            Msg(_force_order(T0 + 75_000, "BUY", "2", "47000"), T0 + 76_100),
            Jump(T0 + 3 * MINUTE_MS + GRACE_MS + 500),
        ],
    )
    connect = FakeConnect(clock, [first, second])
    stream = _stream(connect, clock)

    buckets, _ = await _collect(stream, 4)

    assert [(b.open_ms - T0, b.complete) for b in buckets] == [
        (-MINUTE_MS, False),
        (0, False),  # 断线发生在这一分钟
        (MINUTE_MS, False),  # 重连成功也在这一分钟
        (2 * MINUTE_MS, True),
    ]
    assert buckets[1].long_usd == pytest.approx(47_000.0)  # 断线前已知的下界照常计入
    assert buckets[2].short_usd == pytest.approx(94_000.0)
    assert len(connect.urls) == 2


async def test_minutes_slept_through_are_never_reported_as_complete_zeros() -> None:
    clock = ManualClock(T0 - 30_000)
    woke = T0 + 5 * MINUTE_MS + 5_000
    steps: list[Step] = [
        Msg(LISTED, T0 - 30_000),
        Jump(woke),
        Msg(_force_order(woke - 1_000, "SELL", "1", "47000"), woke),
        Msg(_force_order(woke + 50_000, "SELL", "1", "47000"), woke + 50_000),
        Msg(_force_order(woke + 100_000, "SELL", "1", "47000"), woke + 100_000),
        Msg(_force_order(woke + 120_000, "SELL", "1", "47000"), woke + 120_000),
    ]
    stream = _stream(
        FakeConnect(clock, [FakeConn(clock, steps)]),
        clock,
        config=replace(FAST, idle_timeout_s=60.0),
    )

    buckets, _ = await _collect(stream, 8)

    assert [(b.open_ms - T0) // MINUTE_MS for b in buckets] == list(range(-1, 7))
    assert [b.complete for b in buckets] == [False] * 7 + [True]


async def test_a_message_received_before_sleep_but_handled_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock(T0 - 30_000)
    last = _force_order(T0 + 1_000, "SELL", "1", "47000")
    conn = FakeConn(clock, [Msg(LISTED, T0 - 30_000), Msg(last, T0 + 1_100)])
    stream = _stream(FakeConnect(clock, [conn]), clock, config=replace(FAST, idle_timeout_s=60.0))
    decode = stream._codec.decode

    def sleep_first(text: str, symbol: str) -> object:
        if text == last:
            clock.set(T0 + 5 * MINUTE_MS + 5_000)
        return decode(text, symbol)

    monkeypatch.setattr(stream._codec, "decode", sleep_first)
    buckets, _ = await _collect(stream, 6)
    assert [b.complete for b in buckets] == [False] * 6


async def test_cancelling_the_iteration_hands_over_the_revision_still_being_merged() -> None:
    clock = ManualClock(T0 - 30_000)
    late = _force_order(T0 + 50_000, "SELL", "1", "47000")
    steps: list[Step] = [
        Msg(LISTED, T0 - 30_000),
        Jump(T0 + MINUTE_MS + GRACE_MS + 100),
        Msg(late, T0 + MINUTE_MS + GRACE_MS + 200),
    ]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock)
    seen: list[LiqBucket] = []

    async def _consume() -> None:
        async for bucket in stream.buckets("BTC"):
            seen.append(bucket)

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert [(b.open_ms, b.events) for b in seen] == [(T0 - MINUTE_MS, 0), (T0, 0)]
    (unsent,) = stream.take_unsent()
    assert (unsent.open_ms, unsent.events, unsent.complete) == (T0, 1, True)
    assert stream.take_unsent() == ()


async def test_first_connect_failure_is_retried_without_raising() -> None:
    clock = ManualClock(T0 - 30_000)
    good = FakeConn(clock, [Msg(LISTED, T0 - 20_000), Jump(T0 + GRACE_MS + 500)])
    connect = FakeConnect(clock, [WsTransportError("连接失败: refused"), good])
    stream = _stream(connect, clock)

    (bucket,), healths = await _collect(stream, 1)

    assert (bucket.open_ms, bucket.complete) == (T0 - MINUTE_MS, False)
    assert healths[0].ok is True
    assert len(connect.urls) == 2


async def test_undecodable_message_makes_its_minute_incomplete() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(LISTED, T0 - 30_000),
        Msg('{"e":"forceOrder","E":1,"o":{"s":"BTCUSDT","S":"HOLD"}}', T0 + 10_000),
        Msg(_force_order(T0 + 12_000, "SELL", "1", "47000"), T0 + 13_000),
        Jump(T0 + 2 * MINUTE_MS + GRACE_MS + 500),
    ]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock)

    buckets, _ = await _collect(stream, 3)

    assert [(b.open_ms - T0, b.complete, b.events) for b in buckets] == [
        (-MINUTE_MS, False, 0),
        (0, False, 1),  # 解不出来的那条可能就是一笔强平
        (MINUTE_MS, True, 0),
    ]


async def test_liquidation_arriving_before_the_confirmation_counts_as_subscribed() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(_force_order(T0 - 25_000, "SELL", "1", "47000"), T0 - 24_000),
        Jump(T0 + MINUTE_MS + GRACE_MS + 500),
    ]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock)

    (partial, full), healths = await _collect(stream, 2)

    assert (partial.long_usd, partial.complete) == (47_000.0, False)
    assert full.complete is True
    assert healths[0].ok is True


async def test_rejected_subscription_reconnects_and_reports_the_reason() -> None:
    clock = ManualClock(T0 - 30_000)
    refused = FakeConn(clock, [Msg('{"result":[],"id":1}', T0 - 29_000)])
    good = FakeConn(clock, [Msg(LISTED, T0 - 20_000), Jump(T0 + GRACE_MS + 500)])
    connect = FakeConnect(clock, [refused, good])
    stream = _stream(connect, clock)

    (bucket,), healths = await _collect(stream, 1)

    assert refused.closed
    assert len(connect.urls) == 2
    assert bucket.complete is False
    assert healths[0].ok is True


async def test_health_goes_stale_when_nothing_is_received() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [Msg(LISTED, T0 - 30_000), Jump(T0 + GRACE_MS + 500)]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock, config=FAST)

    _, healths = await _collect(stream, 1)

    # FAST 的空闲超时是 5 秒，而时钟已经跳过了半分钟
    assert healths[0].ok is False
    assert healths[0].error == "已超过 5 秒未收到报文"
    assert healths[0].last_ok_ms == T0 - 30_000


async def test_only_one_iteration_at_a_time_and_aclose_ends_it() -> None:
    clock = ManualClock(T0)
    stream = _stream(FakeConnect(clock), clock)
    iterator = stream.buckets("BTC")
    first = asyncio.ensure_future(anext(iterator))
    await asyncio.sleep(0.02)
    with pytest.raises(RuntimeError, match="已有进行中"):
        await anext(stream.buckets("BTC"))

    await stream.aclose()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(first, 2)
    await stream.aclose()  # 可重复调用
    assert [bucket async for bucket in stream.buckets("BTC")] == []  # 关闭后不再连接
