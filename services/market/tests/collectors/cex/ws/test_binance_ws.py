"""币安 U 本位实时价流：录制回放、乱序丢弃、断线后的 REST 兜底与恢复、健康标记。"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex.binance_ws import (
    BINANCE_USDM_TICKER_PRICE_URL,
    BinancePriceStream,
    PriceFallback,
    binance_price_stream,
    binance_rest_last_price,
)
from market.collectors.cex.transport_ws import WsTransportError, aux_http_client
from market.config import Settings
from market.domain import LastPrice, SourceHealth
from market.ports import PriceStream
from netkit import HttpRequestError, ResponseFormatError

from .fakes import FAST, FIXTURES, FakeConn, FakeConnect, Jump, ManualClock, Msg, recorded

T0 = 1_797_658_950_000


def _agg(price: str, ts_ms: int, symbol: str = "BTCUSDT") -> str:
    return json.dumps(
        {"e": "aggTrade", "E": ts_ms, "s": symbol, "p": price, "q": "0.01", "T": ts_ms}
    )


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "RELAY_INGEST_SECRET": "unit-test-secret",
            "MARKET_HTTP_MAX_RETRIES": "0",
            "MARKET_HTTP_BACKOFF_BASE_S": "0",
        }
    )


def _stream(
    connect: FakeConnect,
    clock: ManualClock,
    fallback: PriceFallback | None = None,
    **kwargs: Any,
) -> BinancePriceStream:
    return BinancePriceStream(
        connect=connect,
        config=FAST,
        clock=clock,
        fallback=fallback,
        stale_s=5.0,
        poll_interval_s=2.0,
        **kwargs,
    )


class _Rest:
    """REST 兜底替身：每次调用把时钟往前拨 `step_ms`，返回当时的价。"""

    def __init__(self, clock: ManualClock, *, step_ms: int = 2_000) -> None:
        self._clock = clock
        self._step_ms = step_ms
        self.calls: list[int] = []
        self.error: Exception | None = None

    async def __call__(self, symbol: str) -> LastPrice:
        now = self._clock.now_ms()
        self.calls.append(now)
        self._clock.set(now + self._step_ms)
        if self.error is not None:
            raise self.error
        return LastPrice(
            venue="binance", symbol=symbol, price=47_000.0 + len(self.calls), ts_ms=now
        )


async def _take(
    stream: BinancePriceStream, count: int, *, until_price: float | None = None
) -> tuple[list[LastPrice], list[SourceHealth]]:
    """取前 `count` 笔价（或取到 `until_price` 为止），每笔产出时记录一次健康快照。"""
    ticks: list[LastPrice] = []
    healths: list[SourceHealth] = []
    async with asyncio.timeout(3), aclosing(stream.ticks("BTC")) as iterator:
        async for tick in iterator:
            ticks.append(tick)
            healths.append(stream.health())
            if len(ticks) == count or tick.price == until_price:
                break
    return ticks, healths


async def test_replays_recorded_agg_trades_as_last_prices() -> None:
    rows = recorded("binance", "aggTrade_btcusdt")
    clock = ManualClock(rows[0].at_ms or 0)
    connect = FakeConnect(clock, [FakeConn(clock, rows)])
    stream = _stream(connect, clock)
    assert isinstance(stream, PriceStream)
    assert stream.venue == "binance"
    assert stream.health().ok is False

    ticks, healths = await _take(stream, len(rows))

    assert connect.urls == ["wss://fstream.binance.com/market/ws/btcusdt@aggTrade"]
    assert connect.conns[0].sent == []  # 路径订阅，不发任何消息
    assert ticks[0] == LastPrice(
        venue="binance", symbol="BTC", price=46_947.40, ts_ms=1_797_658_953_047
    )
    assert ticks[-1] == LastPrice(
        venue="binance", symbol="BTC", price=46_944.00, ts_ms=1_797_658_978_081
    )
    assert [t.ts_ms for t in ticks] == sorted(t.ts_ms for t in ticks)
    assert all(h.ok for h in healths)
    assert healths[-1] == SourceHealth(
        source="binance.ws", ok=True, last_ok_ms=1_797_658_978_334, latency_ms=253
    )
    assert stream.health().ok is False  # 迭代结束后不再可用
    assert connect.conns[0].closed


async def test_out_of_order_foreign_and_malformed_messages_are_skipped() -> None:
    clock = ManualClock(T0)
    steps = [
        Msg(_agg("100.0", T0 + 200), T0 + 300),
        Msg(_agg("99.0", T0 + 100), T0 + 310),  # 比已产出的更旧
        Msg(_agg("3000.0", T0 + 320, symbol="ETHUSDT"), T0 + 330),
        Msg('{"result":null,"id":1}', T0 + 340),
        Msg("not json", T0 + 350),
        Msg(_agg("abc", T0 + 360), T0 + 370),
        Msg(_agg("101.0", T0 + 400), T0 + 410),
    ]
    stream = _stream(FakeConnect(clock, [FakeConn(clock, steps)]), clock)

    ticks, _ = await _take(stream, 2)

    assert [t.price for t in ticks] == [100.0, 101.0]


async def test_falls_back_to_rest_when_the_stream_is_down_and_recovers() -> None:
    clock = ManualClock(T0)
    rest = _Rest(clock)
    silent = FakeConn(
        clock,
        [
            Msg(_agg("46950.0", T0 + 100), T0 + 200),
            Jump(T0 + 5_300, pause_s=0.08),  # 行情流静默超过 5 秒
            # 成交时间取接收时刻：兜底价的时间戳不会比它更新，恢复后的第一笔不会被当成旧价丢掉
            Msg(_agg("46960.0", T0 + 60_100), T0 + 60_100),
        ],
    )
    stream = _stream(FakeConnect(clock, [silent]), clock, rest)

    ticks, healths = await _take(stream, 10_000, until_price=46_960.0)

    assert ticks[0].price == 46_950.0
    assert healths[0].ok is True
    assert ticks[1] == LastPrice(venue="binance", symbol="BTC", price=47_001.0, ts_ms=T0 + 5_300)
    assert healths[1].ok is False
    assert healths[1].error == "行情流超过 5 秒没有新价；REST 兜底中"
    assert healths[1].latency_ms is None
    assert ticks[2].price == 47_002.0
    gaps = [later - earlier for earlier, later in zip(rest.calls, rest.calls[1:], strict=False)]
    assert min(gaps) >= 2_000  # 轮询间隔
    assert len(rest.calls) == len(ticks) - 2  # 兜底产出的价一笔不丢
    assert ticks[-1].price == 46_960.0  # 行情流恢复
    assert healths[-1] == SourceHealth(
        source="binance.ws", ok=True, last_ok_ms=T0 + 60_100, latency_ms=0
    )


async def test_rest_price_newer_than_a_late_stream_tick_wins() -> None:
    clock = ManualClock(T0)
    rest = _Rest(clock, step_ms=0)
    conn = FakeConn(
        clock,
        [
            Jump(T0 + 5_500, pause_s=0.03),
            Msg(_agg("1.0", T0 + 5_400), T0 + 5_600),  # 成交早于已产出的兜底价
            Msg(_agg("2.0", T0 + 5_700), T0 + 5_800),
        ],
    )
    stream = _stream(FakeConnect(clock, [conn]), clock, rest)

    ticks, _ = await _take(stream, 10_000, until_price=2.0)

    assert [t.price for t in ticks] == [47_001.0, 2.0]
    assert [t.ts_ms for t in ticks] == [T0 + 5_500, T0 + 5_700]


async def test_polling_stops_once_the_stream_is_fresh_again() -> None:
    clock = ManualClock(T0)
    rest = _Rest(clock, step_ms=0)
    conn = FakeConn(
        clock,
        [
            Jump(T0 + 5_500, pause_s=0.03),
            Msg(_agg("1.0", T0 + 5_600), T0 + 5_700),
            Jump(T0 + 5_800, pause_s=0.05),  # 行情流是新的：这段时间不许再轮询
            Msg(_agg("2.0", T0 + 5_900), T0 + 6_000),
        ],
    )
    stream = _stream(FakeConnect(clock, [conn]), clock, rest)

    ticks, _ = await _take(stream, 10_000, until_price=2.0)

    assert rest.calls == [T0 + 5_500]  # 时钟没动，间隔未到也不重复轮询
    assert [t.price for t in ticks] == [47_001.0, 1.0, 2.0]


async def test_fallback_starts_when_the_stream_never_connects() -> None:
    clock = ManualClock(T0)
    rest = _Rest(clock, step_ms=6_000)
    refused = [WsTransportError("连接失败: OSError: refused")] * 500
    stream = _stream(FakeConnect(clock, refused), clock, rest)

    async def _advance() -> None:
        await asyncio.sleep(0.02)
        clock.set(T0 + 5_500)

    nudge = asyncio.create_task(_advance())
    ticks, healths = await _take(stream, 2)
    await nudge

    assert [t.price for t in ticks] == [47_001.0, 47_002.0]
    assert healths[-1].ok is False
    assert healths[-1].error is not None
    assert healths[-1].error.startswith("重连中: 连接失败")
    assert healths[-1].error.endswith("；REST 兜底中")
    assert healths[-1].last_ok_ms is not None


async def test_fallback_failure_is_reported_in_health_and_never_raised() -> None:
    clock = ManualClock(T0)
    rest = _Rest(clock)
    rest.error = HttpRequestError("timeout", path="/fapi/v2/ticker/price", attempts=1)
    conn = FakeConn(
        clock, [Jump(T0 + 5_500, pause_s=0.05), Msg(_agg("1.0", T0 + 9_000), T0 + 9_100)]
    )
    stream = _stream(FakeConnect(clock, [conn]), clock, rest)
    seen: list[SourceHealth] = []

    async with asyncio.timeout(3), aclosing(stream.ticks("BTC")) as iterator:
        task = asyncio.ensure_future(anext(iterator))
        await asyncio.sleep(0.03)
        seen.append(stream.health())
        tick = await task

    assert rest.calls != []
    assert seen[0].ok is False
    assert seen[0].error == "尚未连接；REST 兜底失败: timeout"
    assert tick.price == 1.0  # 兜底失败期间不产出，行情流恢复后继续


async def test_without_fallback_nothing_is_emitted_while_down() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(
        clock, [Jump(T0 + 6_000, pause_s=0.03), Msg(_agg("5.0", T0 + 6_100), T0 + 6_200)]
    )
    stream = _stream(FakeConnect(clock, [conn]), clock, None)
    seen: list[SourceHealth] = []

    async with asyncio.timeout(3), aclosing(stream.ticks("BTC")) as iterator:
        task = asyncio.ensure_future(anext(iterator))
        await asyncio.sleep(0.02)
        seen.append(stream.health())
        tick = await task

    assert seen[0].error == "尚未连接；未配置 REST 兜底"
    assert tick.price == 5.0


async def test_aclose_ends_the_iteration_and_releases_the_fallback_client_once() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock, [Msg(_agg("1.0", T0), T0)])
    released: list[int] = []

    async def _release() -> None:
        released.append(1)

    stream = _stream(FakeConnect(clock, [conn]), clock, None, on_close=_release)
    ticks: list[LastPrice] = []

    async def _consume() -> None:
        async for tick in stream.ticks("BTC"):
            ticks.append(tick)

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.03)
    with pytest.raises(RuntimeError, match="已有进行中"):
        await anext(stream.ticks("BTC"))
    await stream.aclose()
    await asyncio.wait_for(task, 1)
    await stream.aclose()

    assert [t.price for t in ticks] == [1.0]
    assert conn.closed
    assert released == [1]
    assert [t async for t in stream.ticks("BTC")] == []


def test_rejects_non_positive_intervals() -> None:
    clock = ManualClock(T0)
    with pytest.raises(ValueError, match="必须为正"):
        BinancePriceStream(
            connect=FakeConnect(clock),
            config=FAST,
            clock=clock,
            fallback=None,
            stale_s=0,
            poll_interval_s=1,
        )


def _ticker() -> dict[str, Any]:
    path = Path(FIXTURES / "binance" / "ws" / "ticker_price_BTCUSDT.json")
    body: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return body


@respx.mock
async def test_rest_fallback_reads_the_recorded_ticker_price(clean_env: pytest.MonkeyPatch) -> None:
    route = respx.get(BINANCE_USDM_TICKER_PRICE_URL).mock(
        return_value=httpx.Response(200, json=_ticker())
    )
    http = aux_http_client(_settings(), FixedClock(T0), venue="binance", source="binance.ws.x")
    try:
        tick = await binance_rest_last_price(http)("BTC")
    finally:
        await http.aclose()
    assert tick == LastPrice(
        venue="binance", symbol="BTC", price=46_952.90, ts_ms=1_797_659_041_344
    )
    assert dict(route.calls[0].request.url.params) == {"symbol": "BTCUSDT"}


@respx.mock
@pytest.mark.parametrize(
    "body",
    [
        {"symbol": "ETHUSDT", "price": "1", "time": 1},
        {"symbol": "BTCUSDT", "price": "0", "time": 1},
        {"symbol": "BTCUSDT", "price": "1"},
        [],
    ],
)
async def test_rest_fallback_rejects_unexpected_bodies(
    clean_env: pytest.MonkeyPatch, body: Any
) -> None:
    respx.get(BINANCE_USDM_TICKER_PRICE_URL).mock(return_value=httpx.Response(200, json=body))
    http = aux_http_client(_settings(), FixedClock(T0), venue="binance", source="binance.ws.x")
    try:
        with pytest.raises(ResponseFormatError):
            await binance_rest_last_price(http)("BTC")
    finally:
        await http.aclose()


@respx.mock
async def test_factory_wires_settings_and_a_default_rest_fallback(
    clean_env: pytest.MonkeyPatch,
) -> None:
    respx.get(BINANCE_USDM_TICKER_PRICE_URL).mock(return_value=httpx.Response(200, json=_ticker()))
    clock = ManualClock(T0)
    conn = FakeConn(clock, [Jump(T0 + 5_500, pause_s=0.2)])
    stream = binance_price_stream(_settings(), clock, connect=FakeConnect(clock, [conn]))

    ticks, healths = await _take(stream, 1)
    await stream.aclose()

    assert ticks[0].price == 46_952.90  # 来自自建的 REST 兜底
    assert healths[0].ok is False
    assert "REST 兜底中" in (healths[0].error or "")

    custom = binance_price_stream(_settings(), clock, fallback=_Rest(clock))  # 真实传输，不发起连接
    await custom.aclose()
