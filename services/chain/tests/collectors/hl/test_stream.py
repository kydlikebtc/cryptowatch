"""`HlWsStream`：录制报文回放，覆盖断线重连、缺口补齐、拒绝订阅、静默、健康与关闭。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from chain.collectors.hl import stream as stream_module
from chain.collectors.hl.stream import HlWsStream
from chain.collectors.hl.ws_transport import WsConfig, WsTransportError
from chain.domain import SRC_HL_WS, HlTrade, StreamGap
from chain.ports import HlStream
from chain.testing import NOW_MS, ManualClock, synthetic_address

from .hl_replay import (
    ACK,
    DROP,
    FAST,
    PONG,
    ScriptedServer,
    data_message,
    load_ws,
    raw_trade,
    take,
    until,
    ws_texts,
)

URL = "wss://example.test/ws"


def _stream(
    server: ScriptedServer, *, config: WsConfig = FAST, clock: ManualClock | None = None
) -> HlWsStream:
    return HlWsStream(
        url=URL,
        connect=server.connect,
        config=config,
        clock=clock or ManualClock(NOW_MS),
        symbol="BTC",
    )


def _refused(reason: str = "nope") -> str:
    return json.dumps({"channel": "error", "data": reason})


def _tids(items: list[HlTrade | StreamGap]) -> list[int]:
    return [item.tid for item in items if isinstance(item, HlTrade)]


def _problem(stream: HlWsStream) -> str:
    return " ".join(status.problem or "" for status in stream.statuses())


# ---------------------------------------------------------------- 成交流
async def test_recorded_reconnect_yields_a_gap_then_only_unseen_trades() -> None:
    first, second = ws_texts("trades_session1"), ws_texts("trades_session2")
    server = ScriptedServer([*first, DROP], second)
    items = await take(_stream(server).trades("BTC"), 104)
    gaps = [index for index, item in enumerate(items) if isinstance(item, StreamGap)]
    assert len(gaps) == 1
    before = items[gaps[0] - 1]
    assert isinstance(before, HlTrade)
    assert items[gaps[0]] == StreamGap("BTC", before.ts_ms, max(before.ts_ms, NOW_MS))
    assert len(set(_tids(items))) == 103
    assert server.urls == [URL, URL]
    assert json.loads(server.connections[0].sent[0]) == {
        "method": "subscribe",
        "subscription": {"type": "trades", "coin": "BTC"},
    }


async def test_gap_precedes_the_new_trades_and_failed_connects_stay_inside() -> None:
    first = [ACK, data_message("trades", [raw_trade(1, 1_000)]), DROP]
    second = [ACK, data_message("trades", [raw_trade(7, 9_000), raw_trade(8, 9_500)])]
    server = ScriptedServer(first, WsTransportError("连接失败: refused"), second)
    items = await take(_stream(server).trades("BTC"), 4)
    assert items[1] == StreamGap("BTC", 1_000, NOW_MS)
    assert _tids(items) == [1, 7, 8]
    assert len(server.urls) == 3  # 中间那次建连失败没有向外抛，也没有多报一个缺口


async def test_gap_is_reported_as_soon_as_the_subscription_is_back() -> None:
    server = ScriptedServer([ACK, data_message("trades", [raw_trade(1, 1_000)]), DROP], [ACK])
    items = await take(_stream(server).trades("BTC"), 2)  # 第二条连接一笔成交都没给
    assert items[1] == StreamGap("BTC", 1_000, NOW_MS)


async def test_bad_messages_do_not_stop_the_stream_but_turn_health_red() -> None:
    bad = data_message("trades", [raw_trade(2, 2, px="x")])
    server = ScriptedServer(
        [ACK, "garbage", bad, data_message("trades", {}), data_message("trades", [raw_trade(1, 1)])]
    )
    stream = _stream(server)
    items = stream.trades("BTC")
    waiting = asyncio.ensure_future(anext(items))
    item = await asyncio.wait_for(waiting, 1)
    assert isinstance(item, HlTrade)
    assert stream.health().ok  # 收到一条好的就恢复
    await items.aclose()  # type: ignore[attr-defined]

    broken = _stream(ScriptedServer([ACK, bad, bad, bad]))
    pending = asyncio.ensure_future(anext(broken.trades("BTC")))
    await until(lambda: "无法解析" in (broken.health().error or ""))
    assert not broken.health().ok
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)


# ---------------------------------------------------------------- 上下文与用户级订阅
async def test_recorded_ctx() -> None:
    server = ScriptedServer(ws_texts("active_asset_ctx"))
    items = await take(_stream(server).ctx("BTC"), 3)
    assert {item.symbol for item in items} == {"BTC"}
    assert items[0].ts_ms == NOW_MS
    assert json.loads(server.connections[0].sent[0])["subscription"] == {
        "type": "activeAssetCtx",
        "coin": "BTC",
    }


async def test_ctx_skips_bad_and_foreign_messages() -> None:
    row = next(r for r in load_ws("active_asset_ctx") if r["msg"]["channel"] == "activeAssetCtx")
    good = row["msg"]["data"]
    server = ScriptedServer(
        [
            ACK,
            data_message("activeAssetCtx", {"coin": "BTC", "ctx": {}}),
            data_message("activeAssetCtx", {**good, "coin": "ETH"}),
            data_message("activeAssetCtx", good),
        ]
    )
    assert [c.symbol for c in await take(_stream(server).ctx("BTC"), 1)] == ["BTC"]


async def test_recorded_user_states() -> None:
    texts = ws_texts("clearinghouse_state")
    address = json.loads(texts[1])["data"]["user"]
    server = ScriptedServer([texts[0], data_message("clearinghouseState", {}), *texts[1:]])
    stream = _stream(server)
    items = await take(stream.accounts([address, address]), 4)
    assert {item.address for item in items} == {address}
    assert [len(item.positions) for item in items] == [1, 1, 1, 1]
    assert len(server.connections[0].sent) == 1  # 重复地址只订一次


async def test_partial_refusal_keeps_the_accepted_subscriptions() -> None:
    texts = ws_texts("clearinghouse_state")
    server = ScriptedServer([texts[0], _refused("Cannot track more users"), texts[1]])
    addresses = [json.loads(texts[1])["data"]["user"], synthetic_address(9)]
    assert len(await take(_stream(server).accounts(addresses), 1)) == 1
    assert len(server.connections) == 1


async def test_full_refusal_reconnects_and_reports_the_reason() -> None:
    server = ScriptedServer([_refused("bad request")], [_refused("bad request")])
    stream = _stream(server, config=replace(FAST, reconnect_base_s=0.02, reconnect_max_s=0.05))
    pending = asyncio.ensure_future(anext(stream.accounts([synthetic_address(1)])))
    await until(lambda: "订阅被拒" in _problem(stream))
    await until(lambda: len(server.connections) >= 2)
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)


async def test_too_many_or_invalid_addresses_are_rejected_immediately() -> None:
    stream = _stream(ScriptedServer())
    with pytest.raises(ValueError, match="至多 10"):
        stream.accounts([synthetic_address(i) for i in range(11)])
    with pytest.raises(ValueError, match="地址必须是"):
        stream.accounts(["0x1"])
    with pytest.raises(ValueError, match="symbol"):
        stream.trades("btc-usd")


async def test_no_addresses_waits_without_connecting() -> None:
    server = ScriptedServer()
    stream = _stream(server)
    pending = asyncio.ensure_future(anext(stream.accounts([]), None))
    await asyncio.sleep(0.02)
    assert not pending.done()
    assert server.urls == []
    await stream.aclose()
    assert await asyncio.wait_for(pending, 1) is None


# ---------------------------------------------------------------- 会话行为
async def test_silent_subscription_is_reconnected_even_with_heartbeats() -> None:
    clock = ManualClock(NOW_MS)
    server = ScriptedServer([ACK, PONG])
    stream = _stream(server, clock=clock)
    pending = asyncio.ensure_future(anext(stream.ctx("BTC")))
    await until(lambda: any(status.online for status in stream.statuses()))
    clock.advance(59_000)
    await asyncio.sleep(0.03)
    assert len(server.connections) == 1
    clock.advance(1_000)
    await until(lambda: len(server.connections) >= 2)
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)


async def test_quiet_markets_get_five_minutes_before_the_trade_stream_reconnects() -> None:
    clock = ManualClock(NOW_MS)
    server = ScriptedServer([ACK, data_message("trades", [raw_trade(1, NOW_MS)])], [ACK])
    items = _stream(server, clock=clock).trades("BTC")
    assert isinstance(await anext(items), HlTrade)
    waiting = asyncio.ensure_future(anext(items))
    clock.advance(299_000)
    await asyncio.sleep(0.03)
    assert not waiting.done()
    clock.advance(1_000)
    assert await asyncio.wait_for(waiting, 1) == StreamGap("BTC", NOW_MS, NOW_MS + 300_000)
    await items.aclose()  # type: ignore[attr-defined]


async def test_heartbeat_is_sent_and_idle_connections_are_dropped() -> None:
    server = ScriptedServer([ACK])
    # 两个时限拉开差距：机器忙时也先发出心跳再断开
    config = replace(FAST, heartbeat_s=0.02, idle_timeout_s=0.5)
    pending = asyncio.ensure_future(anext(_stream(server, config=config).ctx("BTC")))
    await until(lambda: len(server.connections) >= 2)
    assert json.loads(server.connections[0].sent[1]) == {"method": "ping"}
    assert server.connections[0].closed
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)


async def test_health_reflects_only_the_trade_stream() -> None:
    clock = ManualClock(NOW_MS)
    trades = [ACK, data_message("trades", [raw_trade(1, NOW_MS - 250)])]
    server = ScriptedServer(trades, WsTransportError("连接失败: refused"))
    stream = _stream(server, clock=clock)
    assert (stream.health().ok, stream.health().error) == (False, "尚未连接")
    items = stream.trades("BTC")
    await anext(items)
    healthy = stream.health()
    assert (healthy.source, healthy.ok, healthy.last_ok_ms) == (SRC_HL_WS, True, NOW_MS)
    assert healthy.latency_ms == 250
    pending = asyncio.ensure_future(anext(stream.ctx("BTC")))
    await until(lambda: "refused" in _problem(stream))
    assert [(s.name, s.problem is None) for s in stream.statuses()] == [
        ("trades", True),
        ("ctx", False),
    ]
    assert stream.health().ok  # 上下文断了不影响成交流的健康
    await stream.aclose()
    await asyncio.gather(pending, return_exceptions=True)
    assert await anext(items, None) is None
    assert stream.statuses() == ()
    assert stream.health().error == "尚未连接"


async def test_health_turns_red_while_the_trade_stream_reconnects() -> None:
    server = ScriptedServer([ACK, data_message("trades", [raw_trade(1, 1)]), DROP])
    stream = _stream(server, config=replace(FAST, reconnect_base_s=5.0, reconnect_max_s=5.0))
    items = stream.trades("BTC")
    await anext(items)
    waiting = asyncio.ensure_future(anext(items, None))
    await until(lambda: not stream.health().ok)
    assert "重连中" in (stream.health().error or "")
    await stream.aclose()
    assert await asyncio.wait_for(waiting, 1) is None


async def test_aclose_is_idempotent_and_later_iterations_end_at_once() -> None:
    stream = _stream(ScriptedServer())
    await stream.aclose()
    await stream.aclose()
    address = synthetic_address(1)
    assert await anext(stream.trades("BTC"), None) is None
    assert await anext(stream.ctx("BTC"), None) is None
    assert await anext(stream.accounts([address]), None) is None


async def test_leaked_iterations_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_module, "_MAX_CHANNELS", 1)
    stream = _stream(ScriptedServer([ACK, data_message("trades", [raw_trade(1, 1)])]))
    items = stream.trades("BTC")
    await anext(items)
    with pytest.raises(RuntimeError, match="超过 1 条"):
        await anext(stream.ctx("BTC"))
    await stream.aclose()


def test_implements_the_port() -> None:
    assert isinstance(_stream(ScriptedServer()), HlStream)
