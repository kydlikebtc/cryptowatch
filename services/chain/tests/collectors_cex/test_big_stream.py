"""大额成交流：录制回放、断线缺口、坏报文、订阅被拒、健康与关闭。"""

from __future__ import annotations

import asyncio
import itertools
import json
from contextlib import aclosing
from dataclasses import replace
from typing import Any

import httpx
import pytest

from chain.collectors.cex.big_agg import BigAggConfig
from chain.collectors.cex.big_codecs import BybitBigCodec
from chain.collectors.cex.big_stream import CexBigTradeStream
from chain.collectors.cex.factory import Wiring, build_big_stream
from chain.collectors.cex.ws_transport import WsTransportError
from chain.domain import CEX_BIG_SOURCES, BigTradeCell, CexVenue
from chain.ports import BigTradeStream
from chain.testing import ManualClock, default_rules, make_settings

from .rest_support import MINUTE_MS, no_sleep, recorded
from .ws_support import FAST, Drop, FakeConn, FakeConnect, Jump, Msg, Step, recorded_ws

T0 = 1_798_016_400_000
ACK = Msg('{"success":true,"op":"subscribe"}')
AGG = BigAggConfig(tiers_usd=(100_000, 500_000, 1_000_000), bin_usd=50)
_REPLAY = replace(FAST, idle_timeout_s=300.0)


def _trade(ts: int, usd: float, trade_id: str, at_ms: int | None = None) -> Msg:
    row = {"T": ts, "S": "Buy", "v": str(usd / 50_000), "p": "50000", "i": trade_id, "BT": False}
    return Msg(json.dumps({"topic": "publicTrade.BTCUSDT", "data": [row]}), at_ms or ts + 20)


def _stream(clock: ManualClock, connect: FakeConnect) -> CexBigTradeStream:
    codec = BybitBigCodec("wss://bybit.test", "USDT")
    return CexBigTradeStream(codec, agg=AGG, connect=connect, config=_REPLAY, clock=clock)


async def _take(stream: BigTradeStream, count: int) -> list[BigTradeCell]:
    cells: list[BigTradeCell] = []
    async with asyncio.timeout(5), aclosing(stream.cells("BTC")) as iterator:  # type: ignore[type-var]
        async for cell in iterator:
            cells.append(cell)
            if len(cells) == count:
                break
    return cells


def _reference(venue: str, bin_usd: float, tiers: tuple[float, ...]) -> dict[Any, list[float]]:
    """不经被测代码，直接从原文算：(分钟, 桶, 档) → [买, 卖, 笔数]。"""
    rows: list[tuple[int, bool, float, float]] = []
    for message in recorded_ws(venue):
        body = {} if message.text == "pong" else json.loads(message.text)
        if venue == "binance":
            rows.append((body["T"], not body["m"], float(body["p"]), float(body["q"])))
        elif venue == "bybit":
            for r in body.get("data", []):
                rows.append((r["T"], r["S"] == "Buy", float(r["p"]), float(r["v"])))
        else:
            for r in body.get("data", []):
                rows.append(
                    (int(r["ts"]), r["side"] == "buy", float(r["px"]), float(r["sz"]) / 100)
                )
    cells: dict[Any, list[float]] = {}
    for (ts, buy), group in itertools.groupby(rows, key=lambda r: r[:2]):
        fills = [(price, base) for _, _, price, base in group]
        usd, size = sum(p * q for p, q in fills), sum(q for _, q in fills)
        tier = sum(usd >= floor for floor in tiers)
        if tier:
            price_bin = usd / size // bin_usd * bin_usd
            cell = cells.setdefault((ts // MINUTE_MS * MINUTE_MS, price_bin, tier), [0, 0, 0])
            cell[0 if buy else 1] += size
            cell[2] += 1
    return cells


@pytest.mark.parametrize("venue", ["binance", "bybit", "okx"])
async def test_recorded_cells_match_independent_computation(venue: CexVenue) -> None:
    rules = default_rules().panorama.big
    expected = _reference(venue, rules.store_bin_usd, rules.tiers_usd)
    assert len(expected) >= 2
    messages = recorded_ws(venue)
    clock = ManualClock(messages[0].at_ms or 0)
    after = ((messages[-1].at_ms or 0) // MINUTE_MS + 1) * MINUTE_MS + 4_000
    connect = FakeConnect(clock, [FakeConn(clock, [*messages, Jump(after)])])
    wiring = Wiring(make_settings(ws_ping_timeout_s=300.0), clock, _rest(), connect, no_sleep)
    stream = build_big_stream(venue, wiring, rules)
    cells = await _take(stream, len(expected))
    await stream.aclose()
    actual = {(c.open_ms, c.price_bin, c.tier): [c.buy_base, c.sell_base, c.n] for c in cells}
    assert actual.keys() == expected.keys()
    for key, values in expected.items():
        assert actual[key] == pytest.approx(values, abs=1e-6)


def _rest() -> httpx.AsyncClient:
    """只回答合约面值查询，内容取自真实录制。"""
    body = recorded("okx", "liq_orders").body("/public/instruments")
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=body))
    )


async def test_gap_reconnects_and_keeps_minute_open() -> None:
    clock = ManualClock(T0)
    before = FakeConn(clock, [ACK, _trade(T0 + 1_000, 150_000, "a"), Drop(at_ms=T0 + 2_000)])
    after = FakeConn(
        clock,
        [
            ACK,
            _trade(T0 + 1_000, 150_000, "a", at_ms=T0 + 9_000),  # 重连后重放
            _trade(T0 + 9_000, 250_000, "b"),
            Jump(T0 + MINUTE_MS + 3_500),
        ],
    )
    connect = FakeConnect(clock, [before, WsTransportError("refused"), after])
    stream = _stream(clock, connect)
    assert isinstance(stream, BigTradeStream)
    (cell,) = await _take(stream, 1)
    assert (cell.open_ms, cell.buy_base, cell.n) == (T0, 8.0, 2)
    assert len(connect.urls) == 3


async def test_health_follows_connection() -> None:
    clock = ManualClock(T0)
    steps: list[Step] = [ACK, _trade(T0, 150_000, "a"), Jump(T0 + MINUTE_MS + 4_000)]
    stream = _stream(clock, FakeConnect(clock, [FakeConn(clock, steps)]))
    assert stream.health().error == "尚未连接"
    async with asyncio.timeout(5), aclosing(stream.cells("BTC")) as iterator:
        await anext(iterator)
        health = stream.health()
        assert (health.source, health.ok) == (CEX_BIG_SOURCES["bybit"], True)
        assert health.latency_ms == 20
        clock.advance(400_000)
        assert "未收到报文" in (stream.health().error or "")
        with pytest.raises(RuntimeError, match="已有进行中的迭代"):
            await anext(stream.cells("BTC"))
    assert not stream.health().ok


async def test_unparseable_stream_turns_unhealthy() -> None:
    clock = ManualClock(T0)
    broken = [Msg('{"topic":"publicTrade.BTCUSDT","data":[{}]}', T0 + i) for i in range(25)]
    stream = _stream(clock, FakeConnect(clock, [FakeConn(clock, [ACK, *broken])]))
    task = asyncio.create_task(_take(stream, 1))
    await _until(lambda: "格式可能已变" in (stream.health().error or ""))
    await stream.aclose()
    assert await task == []


async def test_rejected_subscription_reconnects() -> None:
    clock = ManualClock(T0)
    denied = Msg('{"success":false,"op":"subscribe","ret_msg":"nope"}')
    good: list[Step] = [ACK, _trade(T0, 150_000, "a"), Jump(T0 + MINUTE_MS + 4_000)]
    connect = FakeConnect(clock, [FakeConn(clock, [denied]), FakeConn(clock, good)])
    assert len(await _take(_stream(clock, connect), 1)) == 1
    assert connect.conns[0].closed


async def test_close_ends_iteration_and_runs_hook_once() -> None:
    clock = ManualClock(T0)
    closed: list[int] = []

    async def hook() -> None:
        closed.append(1)

    stream = CexBigTradeStream(
        BybitBigCodec("wss://bybit.test", "USDT"),
        agg=AGG,
        connect=FakeConnect(clock, [FakeConn(clock, [ACK])]),
        config=_REPLAY,
        clock=clock,
        on_close=hook,
    )
    task = asyncio.create_task(_take(stream, 1))
    await _until(lambda: stream.health().ok or stream.health().last_ok_ms is not None)
    await stream.aclose()
    await stream.aclose()
    assert await task == []
    assert closed == [1]
    assert [cell async for cell in stream.cells("BTC")] == []


async def _until(condition: object) -> None:
    assert callable(condition)
    async with asyncio.timeout(3):
        while not condition():  # noqa: ASYNC110 - 等的是流内部状态，没有事件可等
            await asyncio.sleep(0.005)
