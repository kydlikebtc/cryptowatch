"""通用成交流：录制报文回放、断线缺口、重放去重、坏报文、订阅被拒、健康与优雅关闭。"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from dataclasses import replace

import pytest

from market.collectors.cex.bybit_ws import BybitTradeCodec
from market.collectors.cex.trade_agg import AggConfig
from market.collectors.cex.trades_ws import WsTradeStream, parse_json_object, to_float, to_int
from market.collectors.cex.transport_ws import WsConfig, WsTransportError
from market.domain import SourceHealth, TradeBucket
from market.ports import TradeStream
from market.ports_p6 import UnsentBuckets
from netkit import ResponseFormatError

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

T0 = 1_797_658_920_000  # 录制所在的整分钟
ACK = '{"success":true,"ret_msg":"","conn_id":"c1","req_id":"","op":"subscribe"}'
ROOMY = replace(FAST, idle_timeout_s=300.0)  # 回放里时钟会跳一分多钟，别让健康判成静默
NACK = '{"success":false,"ret_msg":"error:handler not found","conn_id":"c1","op":"subscribe"}'


def _trade_msg(*trades: tuple[str, int, str, str]) -> str:
    data = [
        {"T": ts, "s": "BTCUSDT", "S": side, "v": vol, "p": "46950.0", "i": tid, "BT": False}
        for tid, ts, side, vol in trades
    ]
    return json.dumps({"topic": "publicTrade.BTCUSDT", "type": "snapshot", "data": data})


def _stream(connect: FakeConnect, clock: ManualClock, config: WsConfig = ROOMY) -> WsTradeStream:
    return WsTradeStream(
        BybitTradeCodec(),
        connect=connect,
        config=config,
        clock=clock,
        agg=AggConfig(grace_ms=2_000),
    )


async def _collect(
    stream: WsTradeStream, count: int
) -> tuple[list[TradeBucket], list[SourceHealth]]:
    """取前 `count` 个桶，并在每个桶产出时记录一次健康快照。"""
    buckets: list[TradeBucket] = []
    healths: list[SourceHealth] = []
    async with asyncio.timeout(3), aclosing(stream.buckets("BTC")) as iterator:
        async for bucket in iterator:
            buckets.append(bucket)
            healths.append(stream.health())
            if len(buckets) == count:
                break
    return buckets, healths


async def test_replays_recorded_bybit_trades_into_a_complete_minute() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(ACK, T0 - 30_000),
        *recorded("bybit", "publicTrade_BTCUSDT"),
        Jump(T0 + 62_500),
    ]
    connect = FakeConnect(clock, [FakeConn(clock, steps)])
    stream = _stream(connect, clock)
    assert isinstance(stream, TradeStream)
    assert (stream.venue, stream.market) == ("bybit", "perp")
    assert stream.health() == SourceHealth(source="bybit.ws", ok=False, error="尚未连接")

    (partial, full), healths = await _collect(stream, 2)

    assert connect.urls == ["wss://stream.bybit.com/v5/public/linear"]
    assert connect.conns[0].sent[0] == '{"op":"subscribe","args":["publicTrade.BTCUSDT"]}'
    assert partial.open_ms == T0 - MINUTE_MS
    assert partial.complete is False  # 订阅后的第一个不完整分钟
    assert full.open_ms == T0
    assert full.complete is True
    assert full.buy_base == pytest.approx(0.111)
    assert full.sell_base == pytest.approx(0.556)
    assert full.trades == 86
    assert healths[-1].ok is True
    assert healths[-1].last_ok_ms == 1_797_658_945_639  # 录制里最后一条报文的接收时刻
    assert healths[-1].latency_ms is not None
    assert stream.health().error == "尚未连接"  # 迭代结束后回到未连接
    assert connect.conns[0].closed


async def test_disconnect_marks_the_gap_and_replayed_trades_are_not_double_counted() -> None:
    clock = ManualClock(T0 - 30_000)
    first = FakeConn(
        clock,
        [
            Msg(ACK, T0 - 30_000),
            Msg(_trade_msg(("a", T0 + 5_000, "Buy", "1.5")), T0 + 5_100),
            Drop("reset by peer", T0 + 20_000),
        ],
    )
    second = FakeConn(
        clock,
        [
            Msg(ACK, T0 + 70_000),
            Msg(_trade_msg(("a", T0 + 5_000, "Buy", "1.5")), T0 + 70_100),  # 重连后重放
            Msg(_trade_msg(("b", T0 + 75_000, "Sell", "0.5")), T0 + 75_100),
            Jump(T0 + 3 * MINUTE_MS + 2_500),
        ],
    )
    connect = FakeConnect(clock, [first, second])

    buckets, _ = await _collect(_stream(connect, clock), 4)

    by_open = {b.open_ms: b for b in buckets}
    assert by_open[T0].buy_base == 1.5  # 只算一次
    assert by_open[T0].trades == 1
    assert by_open[T0].complete is False  # 断线发生在这一分钟
    assert by_open[T0 + MINUTE_MS].sell_base == 0.5
    assert by_open[T0 + MINUTE_MS].complete is False  # 重连那一分钟只覆盖了后半段
    assert by_open[T0 + 2 * MINUTE_MS].complete is True
    assert len(connect.urls) == 2


async def test_the_last_minute_before_a_drop_right_after_it_ends_is_not_complete() -> None:
    """断在分钟边界上：最后收到的报文已属于下一分钟，但上一分钟末尾的成交还没推到就断了。"""
    clock = ManualClock(T0 - 90_000)
    first = FakeConn(
        clock,
        [
            Msg(ACK, T0 - 90_000),
            Msg(_trade_msg(("a", T0 + 30_000, "Buy", "1")), T0 + 30_100),
            Msg(ACK, T0 + MINUTE_MS + 300),  # 心跳应答之类：没有成交，但连接还活着
            Drop("reset by peer", T0 + MINUTE_MS + 400),
        ],
    )
    second = FakeConn(clock, [Msg(ACK, T0 + 70_000), Jump(T0 + 2 * MINUTE_MS + 2_500)])
    buckets, _ = await _collect(_stream(FakeConnect(clock, [first, second]), clock), 4)
    by_open = {b.open_ms: b for b in buckets}
    assert by_open[T0].buy_base == 1.0
    assert by_open[T0].complete is False


async def test_minutes_spent_offline_are_emitted_incomplete_and_health_reports_the_reason() -> None:
    clock = ManualClock(T0 - 30_000)
    first = FakeConn(
        clock, [Msg(ACK, T0 - 30_000), Drop("reset by peer", T0 + 10_000), Jump(T0 + 130_000)]
    )
    retry = FakeConn(clock, [Jump(T0 + 2 * MINUTE_MS + 10_000)])  # 连上了但一直没有订阅确认
    connect = FakeConnect(clock, [first, retry])

    buckets, healths = await _collect(_stream(connect, clock), 3)

    assert [b.open_ms for b in buckets] == [T0 - MINUTE_MS, T0, T0 + MINUTE_MS]
    assert [b.complete for b in buckets] == [False, False, False]
    assert all(b.trades == 0 for b in buckets)
    assert healths[-1].ok is False
    assert healths[-1].error == "已连接，等待订阅确认"
    assert healths[-1].last_ok_ms == T0 - 30_000


async def test_health_names_the_disconnect_reason_while_reconnecting() -> None:
    clock = ManualClock(T0 - 30_000)
    first = FakeConn(clock, [Msg(ACK, T0 - 30_000), Drop("reset by peer", T0 + 62_500)])
    refused = [WsTransportError("连接失败: OSError: refused")] * 200
    stream = _stream(FakeConnect(clock, [first, *refused]), clock)

    _, healths = await _collect(stream, 2)

    assert healths[-1].ok is False
    assert healths[-1].error is not None
    assert healths[-1].error.startswith("重连中: ")


async def test_undecodable_message_makes_its_minute_incomplete() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(ACK, T0 - 30_000),
        Msg(_trade_msg(("a", T0 + 1_000, "Buy", "1")), T0 + 1_100),
        Msg("{not json", T0 + 10_000),
        Msg(_trade_msg(("b", T0 + MINUTE_MS + 1, "Sell", "2")), T0 + MINUTE_MS + 100),
        Jump(T0 + 2 * MINUTE_MS + 2_500),
    ]
    buckets, _ = await _collect(_stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock), 3)

    assert buckets[1].open_ms == T0
    assert buckets[1].buy_base == 1.0
    assert buckets[1].complete is False
    assert buckets[2].sell_base == 2.0
    assert buckets[2].complete is True


async def test_rejected_subscription_reconnects_with_backoff() -> None:
    clock = ManualClock(T0 - 30_000)
    rejected = FakeConn(clock, [Msg(NACK, T0 - 30_000)])
    accepted = FakeConn(clock, [Msg(ACK, T0 - 20_000), Jump(T0 + MINUTE_MS + 2_500)])
    connect = FakeConnect(clock, [rejected, accepted])

    buckets, healths = await _collect(_stream(connect, clock), 2)

    assert rejected.closed
    assert len(connect.urls) == 2
    assert buckets[1].open_ms == T0
    assert buckets[1].complete is True
    assert healths[-1].ok is True


async def test_trades_arriving_before_the_ack_bring_the_stream_online() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [
        Msg(_trade_msg(("a", T0 - 29_000, "Buy", "1")), T0 - 28_900),
        Msg(_trade_msg(("b", T0 + 1, "Buy", "2")), T0 + 100),
        Jump(T0 + MINUTE_MS + 2_500),
    ]
    buckets, healths = await _collect(
        _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock), 2
    )
    assert buckets[0].buy_base == 1.0
    assert buckets[1].buy_base == 2.0
    assert buckets[1].complete is True
    assert healths[-1].ok is True


async def test_health_turns_stale_when_an_online_stream_goes_silent() -> None:
    clock = ManualClock(T0 - 30_000)
    steps: list[Step] = [Msg(ACK, T0 - 30_000), Jump(T0 + 2_500)]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock, FAST)
    async with asyncio.timeout(3), aclosing(stream.buckets("BTC")) as iterator:
        await anext(iterator)
        health = stream.health()
    assert health.ok is False
    assert health.error == "已超过 5 秒未收到报文"


async def test_aclose_ends_the_iteration_and_releases_resources_once() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock, [Msg(ACK, T0)])
    released: list[int] = []

    async def _release() -> None:
        released.append(1)

    stream = WsTradeStream(
        BybitTradeCodec(),
        connect=FakeConnect(clock, [conn]),
        config=FAST,
        clock=clock,
        on_close=_release,
    )
    seen: list[TradeBucket] = []

    async def _consume() -> None:
        async for bucket in stream.buckets("BTC"):
            seen.append(bucket)

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.03)
    with pytest.raises(RuntimeError, match="已有进行中"):
        await anext(stream.buckets("BTC"))
    await stream.aclose()
    await asyncio.wait_for(task, 1)
    await stream.aclose()

    assert seen == []  # 没走完的分钟不产出
    assert conn.closed
    assert released == [1]
    assert [b async for b in stream.buckets("BTC")] == []  # 关闭后不再迭代


@pytest.mark.parametrize("first_after_waking", ["tick", "message"])
async def test_minutes_slept_through_are_never_reported_as_complete_zeros(
    first_after_waking: str,
) -> None:
    """机器睡眠时单调钟不走，空闲超时不会按时触发：醒来补出的那些分钟不许当成「完整的 0」。"""
    clock = ManualClock(T0 - 30_000)
    woke = T0 + 10 * MINUTE_MS + 5_000
    after = _trade_msg(("b", woke - 100, "Sell", "2"))
    wake: list[Step] = [Jump(woke)] if first_after_waking == "tick" else []
    steps: list[Step] = [
        Msg(ACK, T0 - 30_000),
        Msg(_trade_msg(("a", T0 + 1_000, "Buy", "1")), T0 + 1_100),
        *wake,
        Msg(after, woke),
        Jump(woke + 50_000),
        Msg(_trade_msg(("c", woke + 50_000, "Sell", "3")), woke + 50_000),
        Msg(_trade_msg(("d", woke + 80_000, "Sell", "4")), woke + 80_000),
        Msg(_trade_msg(("e", woke + 110_000, "Sell", "5")), woke + 110_000),
        Msg(_trade_msg(("f", woke + 120_000, "Sell", "6")), woke + 120_000),
    ]
    stream = _stream(
        FakeConnect(clock, [FakeConn(clock, steps)]), clock, replace(FAST, idle_timeout_s=60.0)
    )

    buckets, _ = await _collect(stream, 13)

    by_open = {b.open_ms: b for b in buckets}
    slept = [by_open[T0 + i * MINUTE_MS] for i in range(11)]
    assert [b.complete for b in slept] == [False] * 11
    assert slept[0].buy_base == 1.0
    assert by_open[T0 + 11 * MINUTE_MS].complete is True  # 醒来之后的整分钟恢复正常


async def test_cancelling_the_iteration_hands_over_the_revision_still_being_merged() -> None:
    """停机时窗口还没到：取消之后仍能取到攒着的修订，且只给一次。"""
    clock = ManualClock(T0 - 30_000)
    late = _trade_msg(("late", T0 + 50_000, "Buy", "2"))
    conn = FakeConn(
        clock,
        [
            Msg(ACK, T0 - 30_000),
            Msg(_trade_msg(("a", T0 + 1_000, "Buy", "1")), T0 + 1_100),
            Jump(T0 + MINUTE_MS + 2_500),
            Msg(late, T0 + MINUTE_MS + 2_600),
        ],
    )
    stream = _stream(FakeConnect(clock, [conn]), clock)
    assert isinstance(stream, UnsentBuckets)
    seen: list[TradeBucket] = []

    async def _consume() -> None:
        async for bucket in stream.buckets("BTC"):
            seen.append(bucket)

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert [(b.open_ms, b.buy_base) for b in seen] == [(T0 - MINUTE_MS, 0.0), (T0, 1.0)]
    (unsent,) = stream.take_unsent()
    assert (unsent.open_ms, unsent.buy_base, unsent.complete) == (T0, 3.0, True)
    assert stream.take_unsent() == ()


async def test_a_message_received_before_sleep_but_handled_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """报文刚收下机器就睡了，醒来才处理：它自己的时刻看不出静默，睡过去的分钟仍不许算完整。"""
    clock = ManualClock(T0 - 30_000)
    woke = T0 + 5 * MINUTE_MS + 5_000
    last = _trade_msg(("a", T0 + 1_000, "Buy", "1"))
    conn = FakeConn(clock, [Msg(ACK, T0 - 30_000), Msg(last, T0 + 1_100)])
    stream = _stream(FakeConnect(clock, [conn]), clock, replace(FAST, idle_timeout_s=60.0))
    decode = stream._codec.decode

    def sleep_first(text: str, symbol: str) -> object:
        if text == last:
            clock.set(woke)
        return decode(text, symbol)

    monkeypatch.setattr(stream._codec, "decode", sleep_first)
    buckets, _ = await _collect(stream, 6)

    assert [(b.open_ms - T0) // MINUTE_MS for b in buckets] == list(range(-1, 5))
    assert [b.complete for b in buckets] == [False] * 6


async def test_stopping_during_a_stall_does_not_leave_a_half_filled_minute_as_complete() -> None:
    """网络停了还没到空闲超时就停机：刚产出的那一分钟只收到一部分，不许留成完整的。"""
    clock = ManualClock(T0 - 90_000)
    steps: list[Step] = [
        Msg(ACK, T0 - 90_000),
        Msg(_trade_msg(("a", T0 + 1_000, "Buy", "1")), T0 + 1_100),
        Msg(_trade_msg(("b", T0 + 45_000, "Buy", "1")), T0 + 45_100),
        Jump(T0 + MINUTE_MS + 2_500),
    ]
    stream = _stream(
        FakeConnect(clock, [FakeConn(clock, steps)]), clock, replace(FAST, idle_timeout_s=300.0)
    )
    buckets, _ = await _collect(stream, 3)
    assert (buckets[-1].open_ms, buckets[-1].complete) == (T0, True)
    (unsent,) = stream.take_unsent()
    assert (unsent.open_ms, unsent.buy_base, unsent.complete) == (T0, 2.0, False)


def test_parse_helpers_reject_malformed_fields() -> None:
    assert parse_json_object('{"a": 1}') == {"a": 1}
    with pytest.raises(ResponseFormatError, match="不是合法 JSON"):
        parse_json_object("pong")
    with pytest.raises(ResponseFormatError, match="不是 JSON 对象"):
        parse_json_object("[1, 2]")
    assert to_float({"v": "0.5"}, "v") == 0.5
    assert to_float({"v": 0}, "v", positive=False) == 0.0
    for bad in ({"v": "abc"}, {}, {"v": None}, {"v": "nan"}, {"v": "inf"}, {"v": "0"}, {"v": "-1"}):
        with pytest.raises(ResponseFormatError):
            to_float(bad, "v")
    assert to_int({"t": "12"}, "t") == 12
    assert to_int({"t": 12}, "t") == 12
    for bad_int in ({"t": "1.5"}, {"t": True}, {"t": 1.5}, {}, {"t": None}):
        with pytest.raises(ResponseFormatError):
            to_int(bad_int, "t")
