"""币安与 Bybit 强平流的协议细节：地址、订阅与心跳、方向含义、金额口径、坏报文。

币安的报文是 2026-12-23 实录的（`forceOrder_btcusdt.jsonl`）。Bybit 的订阅应答 / 心跳应答 /
订阅被拒是实录的；强平数据报文三次各约 30 秒都没录到，下面用的是官方文档示例的结构。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from common.clock import FixedClock
from market.collectors.cex.binance_liq_ws import BinanceLiqCodec, binance_liq_stream
from market.collectors.cex.bybit_liq_ws import BybitLiqCodec, bybit_liq_stream
from market.collectors.cex.liq_ws import LiqBatch, WsLiqStream
from market.collectors.cex.trades_ws import Ignored, Rejected, Subscribed
from market.config import Settings
from market.ports import LiqStream, TradeStream
from netkit import ResponseFormatError

from .fakes import FakeConnect, ManualClock, recorded

NOW_MS = 1_797_997_100_000


def _settings() -> Settings:
    return Settings.model_validate({"RELAY_INGEST_SECRET": "unit-test-secret"})


# ---------------------------------------------------------------- 币安
def _force_order(**patch: Any) -> str:
    order = {
        "s": "BTCUSDT", "S": "SELL", "o": "LIMIT", "f": "IOC", "q": "0.300", "p": "46802.40",
        "ap": "46978.20", "X": "FILLED", "l": "0.275", "z": "0.300", "T": 1_797_997_127_152,
        "ps": "BTCUSDT", "st": 1,
    }  # fmt: skip
    return json.dumps({"e": "forceOrder", "E": 1_797_997_128_155, "o": {**order, **patch}})


def test_binance_stream_is_in_the_url_and_subscription_is_confirmed_by_listing() -> None:
    codec = BinanceLiqCodec()
    assert (codec.venue, codec.lower_bound) == ("binance", True)
    assert codec.url("BTC") == "wss://fstream.binance.com/market/ws/btcusdt@forceOrder"
    assert codec.subscribe_messages("BTC") == ('{"method":"LIST_SUBSCRIPTIONS","id":1}',)
    assert codec.heartbeat == '{"method":"LIST_SUBSCRIPTIONS","id":2}'
    listed, beat, *_ = recorded("binance", "forceOrder_btcusdt")
    assert codec.decode(listed.text, "BTC") == Subscribed()
    assert codec.decode(beat.text, "BTC") == Subscribed()  # 心跳应答同时复核订阅还在
    assert codec.decode('{"result":null,"id":1}', "BTC") == Ignored()
    missing = codec.decode('{"result":["ethusdt@forceOrder"],"id":2}', "BTC")
    assert missing == Rejected("订阅列表里没有 btcusdt@forceOrder")
    refused = '{"error":{"code":2,"msg":"Invalid request: missing field `method`"},"id":1}'
    assert codec.decode(refused, "BTC") == Rejected(
        "请求被拒: 2 Invalid request: missing field `method`"
    )
    assert codec.decode('{"code":3,"msg":"Invalid JSON: expected value"}', "BTC") == Rejected(
        "请求被拒: 3 Invalid JSON: expected value"
    )
    assert codec.decode('{"e":"aggTrade","s":"BTCUSDT"}', "BTC") == Ignored()


def test_binance_sell_order_means_longs_were_liquidated() -> None:
    codec = BinanceLiqCodec()
    first = recorded("binance", "forceOrder_btcusdt")[2]

    decoded = codec.decode(first.text, "BTC")

    assert isinstance(decoded, LiqBatch)
    (event,) = decoded.events
    assert event.long_side is True  # 强平单 S="SELL"：被强平的是多头
    assert event.ts_ms == 1_797_997_123_124  # o.T 成交时间，不是事件时间 E
    assert event.usd == pytest.approx(0.031 * 47_001.60)  # 累计成交量 z × 成交均价 ap
    bought = codec.decode(_force_order(S="BUY"), "BTC")
    assert isinstance(bought, LiqBatch)
    assert bought.events[0].long_side is False
    assert bought.events[0].event_id != event.event_id


def test_binance_unfilled_order_falls_back_to_order_quantity_and_price() -> None:
    codec = BinanceLiqCodec()
    decoded = codec.decode(_force_order(z="0", ap="0", X="NEW"), "BTC")
    assert isinstance(decoded, LiqBatch)
    assert decoded.events[0].usd == pytest.approx(0.300 * 46_802.40)


def test_binance_other_symbols_are_ignored_and_bad_orders_rejected() -> None:
    codec = BinanceLiqCodec()
    assert codec.decode(_force_order(s="ETHUSDT"), "BTC") == Ignored()
    for patch in ({"S": "HOLD"}, {"T": "x"}, {"q": "0", "z": "0"}, {"p": "-1", "z": "0"}):
        with pytest.raises(ResponseFormatError):
            codec.decode(_force_order(**patch), "BTC")
    with pytest.raises(ResponseFormatError):
        codec.decode('{"e":"forceOrder","E":1,"o":"oops"}', "BTC")
    with pytest.raises(ResponseFormatError):
        codec.decode("not json", "BTC")


# ---------------------------------------------------------------- Bybit
def _bybit_liq(*rows: tuple[int, str, str, str], symbol: str = "BTCUSDT") -> str:
    """官方文档示例的结构：`data` 是数组，`S` 是仓位方向，`v` 成交量，`p` 破产价。"""
    data = [
        {"T": ts, "s": symbol, "S": side, "v": size, "p": price} for ts, side, size, price in rows
    ]
    body = {"topic": f"allLiquidation.{symbol}", "type": "snapshot", "ts": rows[0][0] + 275}
    return json.dumps({**body, "data": data})


def test_bybit_subscribe_heartbeat_and_recorded_acks() -> None:
    codec = BybitLiqCodec()
    assert (codec.venue, codec.lower_bound) == ("bybit", False)
    assert codec.url("BTC") == "wss://stream.bybit.com/v5/public/linear"
    assert codec.subscribe_messages("BTC") == (
        '{"op":"subscribe","args":["allLiquidation.BTCUSDT"]}',
    )
    assert codec.heartbeat == '{"op":"ping"}'
    ack, pong, nack = recorded("bybit", "allLiquidation_BTCUSDT")
    assert codec.decode(ack.text, "BTC") == Subscribed()
    assert codec.decode(pong.text, "BTC") == Ignored()
    assert codec.decode(nack.text, "BTC") == Rejected(
        "订阅被拒: error:handler not found,topic:allLiquidation.PEPE1000USDT"
    )


def test_bybit_side_is_the_position_side_so_buy_means_longs_were_liquidated() -> None:
    codec = BybitLiqCodec()
    text = _bybit_liq(
        (1_797_997_150_100, "Buy", "0.500", "46900.00"),
        (1_797_997_150_100, "Buy", "0.500", "46900.00"),  # 同一毫秒两笔一样的：是两条，不能去重掉
        (1_797_997_150_300, "Sell", "0.010", "47100.00"),
    )

    decoded = codec.decode(text, "BTC")

    assert isinstance(decoded, LiqBatch)
    first, second, third = decoded.events
    assert (first.long_side, third.long_side) == (True, False)  # 与币安的订单方向相反
    assert first.usd == pytest.approx(0.5 * 46_900.0)  # 成交量（标的币）× 破产价
    assert third.usd == pytest.approx(0.010 * 47_100.0)
    assert first.ts_ms == 1_797_997_150_100
    assert len({first.event_id, second.event_id, third.event_id}) == 3
    assert codec.decode(text, "BTC") == decoded  # 同一条报文重放得到同样的 id
    assert codec.decode(_bybit_liq((1, "Buy", "1", "1"), symbol="ETHUSDT"), "BTC") == Ignored()


def test_bybit_bad_rows_are_rejected() -> None:
    codec = BybitLiqCodec()
    for row in (
        (1, "Hold", "1", "1"),
        (1, "Buy", "0", "1"),
        (1, "Buy", "1", "x"),
    ):
        with pytest.raises(ResponseFormatError):
            codec.decode(_bybit_liq(row), "BTC")
    for data in ("oops", ["oops"]):
        bad = json.dumps({"topic": "allLiquidation.BTCUSDT", "ts": 1, "data": data})
        with pytest.raises(ResponseFormatError):
            codec.decode(bad, "BTC")
    no_time = json.dumps(
        {"topic": "allLiquidation.BTCUSDT", "data": [{"S": "Buy", "v": "1", "p": "1"}]}
    )
    with pytest.raises(ResponseFormatError):
        codec.decode(no_time, "BTC")


# ---------------------------------------------------------------- 工厂
async def test_factories_build_liq_streams_that_are_not_mistaken_for_trade_streams() -> None:
    clock = ManualClock(NOW_MS)
    connect = FakeConnect(clock)
    for factory, source in (
        (binance_liq_stream, "binance.liq.ws"),
        (bybit_liq_stream, "bybit.liq.ws"),
    ):
        stream = factory(_settings(), clock, connect=connect)
        assert isinstance(stream, WsLiqStream)
        assert isinstance(stream, LiqStream)
        candidate: object = stream
        assert not isinstance(candidate, TradeStream)  # 运行时按协议归类，不能被当成成交流
        health = stream.health()
        assert (health.source, health.ok, health.error) == (source, False, "尚未连接")
        await stream.aclose()


async def test_factories_default_to_the_real_transport() -> None:
    stream = bybit_liq_stream(_settings(), FixedClock(NOW_MS))
    assert stream.venue == "bybit"
    await stream.aclose()  # 没迭代过：不连网
