"""三所成交报文：真实录制解码、方向、单位、应答与坏报文。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from chain.collectors.cex.big_codecs import (
    BINANCE_FAPI_WS_URL,
    BigCodec,
    BinanceBigCodec,
    BybitBigCodec,
    Ignored,
    OkxBigCodec,
    Prints,
    Rejected,
    Subscribed,
)
from netkit import CollectorError, ResponseFormatError

from .ws_support import recorded_ws


async def _face(_symbol: str) -> float:
    return 0.01


def _codec(venue: str) -> BigCodec:
    if venue == "binance":
        return BinanceBigCodec(f"{BINANCE_FAPI_WS_URL}/", "USDT")
    if venue == "bybit":
        return BybitBigCodec("wss://bybit.test", "USDT")
    return OkxBigCodec(_face, "wss://okx.test", "USDT")


def _raw_rows(venue: str, text: str) -> list[tuple[bool, float, float]]:
    """不经被测代码、直接从原文算出的 (主动买, 价, 币数量)。"""
    if text == "pong":
        return []
    body: dict[str, Any] = json.loads(text)
    if venue == "binance":
        return [(not body["m"], float(body["p"]), float(body["q"]))]
    if venue == "bybit":
        return [(r["S"] == "Buy", float(r["p"]), float(r["v"])) for r in body.get("data", [])]
    return [
        (r["side"] == "buy", float(r["px"]), float(r["sz"]) / 100) for r in body.get("data", [])
    ]


@pytest.mark.parametrize("venue", ["binance", "bybit", "okx"])
async def test_recorded_messages(venue: str) -> None:
    codec = _codec(venue)
    await codec.prepare("BTC")
    count = 0
    for message in recorded_ws(venue):
        decoded = codec.decode(message.text, "BTC")
        expected = _raw_rows(venue, message.text)
        if not expected:
            assert isinstance(decoded, (Subscribed, Ignored))
            continue
        assert isinstance(decoded, Prints)
        actual = [(p.taker_buy, p.price, p.base) for p in decoded.items]
        assert [a[:2] for a in actual] == [e[:2] for e in expected]
        assert [a[2] for a in actual] == pytest.approx([e[2] for e in expected])
        assert message.at_ms is not None
        assert all(0 <= message.at_ms - p.ts_ms < 5_000 for p in decoded.items)
        count += len(actual)
    assert count > 100


def test_addresses_and_subscriptions() -> None:
    binance, bybit, okx = (_codec(v) for v in ("binance", "bybit", "okx"))
    assert binance.url("BTC") == "wss://fstream.binance.com/market/ws/btcusdt@aggTrade"
    assert (binance.subscribe_messages("BTC"), binance.heartbeat) == ((), None)
    assert json.loads(bybit.subscribe_messages("BTC")[0])["args"] == ["publicTrade.BTCUSDT"]
    assert json.loads(bybit.heartbeat or "") == {"op": "ping"}
    assert json.loads(okx.subscribe_messages("BTC")[0])["args"] == [
        {"channel": "trades", "instId": "BTC-USDT-SWAP"}
    ]
    assert (okx.url("BTC"), okx.heartbeat) == ("wss://okx.test", "ping")


def test_other_symbols_and_channels_are_ignored() -> None:
    cases = {
        "binance": ['{"e":"aggTrade","s":"ETHUSDT"}', '{"e":"markPriceUpdate","s":"BTCUSDT"}'],
        "bybit": ['{"topic":"publicTrade.ETHUSDT","data":[]}', '{"op":"pong"}'],
        "okx": [
            "pong",
            '{"arg":{"channel":"tickers","instId":"BTC-USDT-SWAP"},"data":[]}',
            '{"arg":{"channel":"trades","instId":"ETH-USDT-SWAP"},"data":[]}',
            '{"event":"notice","code":"1","msg":"x"}',
            '{"event":"channel-conn-count"}',
        ],
    }
    for venue, texts in cases.items():
        assert all(isinstance(_codec(venue).decode(text, "BTC"), Ignored) for text in texts)


def test_rejections() -> None:
    bybit, okx = _codec("bybit"), _codec("okx")
    denied = '{"op":"subscribe","success":false,"ret_msg":"error:handler not found"}'
    assert bybit.decode(denied, "BTC") == Rejected("订阅被拒: error:handler not found")
    assert isinstance(okx.decode('{"event":"error","code":"60018","msg":"x"}', "BTC"), Rejected)
    upgrade = okx.decode('{"event":"notice","code":"64008","msg":"upgrade"}', "BTC")
    assert upgrade == Rejected("服务端升级，连接即将关闭")


def _bybit(**overrides: object) -> str:
    row = {"T": 1, "S": "Buy", "v": "1", "p": "2", "i": "a", "BT": False, **overrides}
    return json.dumps({"topic": "publicTrade.BTCUSDT", "data": [row]})


def test_bybit_block_trades_are_excluded() -> None:
    assert _codec("bybit").decode(_bybit(BT=True), "BTC") == Prints(())


async def test_malformed_messages_raise() -> None:
    okx = _codec("okx")
    trade = {"tradeId": "1", "px": "1", "sz": "1", "side": "?", "ts": "1"}
    arg = {"channel": "trades", "instId": "BTC-USDT-SWAP"}
    okx_text = json.dumps({"arg": arg, "data": [trade]})
    with pytest.raises(ResponseFormatError, match="面值尚未加载"):
        okx.decode(okx_text, "BTC")
    await okx.prepare("BTC")
    with pytest.raises(ResponseFormatError, match="方向非法"):
        okx.decode(okx_text, "BTC")
    for bad in (_bybit(S="buy"), _bybit(i=""), _bybit(v="0"), "not json"):
        with pytest.raises(ResponseFormatError):
            _codec("bybit").decode(bad, "BTC")
    agg = '{"e":"aggTrade","s":"BTCUSDT","m":"true"}'
    with pytest.raises(ResponseFormatError, match="布尔"):
        _codec("binance").decode(agg, "BTC")


async def test_okx_face_refresh_failure_keeps_old_value() -> None:
    faces: list[float | None] = [None, 0.01, None]

    async def load(_symbol: str) -> float:
        value = faces.pop(0)
        if value is None:
            raise CollectorError("boom")
        return value

    codec = OkxBigCodec(load, "wss://okx.test", "USDT")
    with pytest.raises(CollectorError):  # 从没成功过：当作建连失败
        await codec.prepare("BTC")
    await codec.prepare("BTC")
    await codec.prepare("BTC")
    message = next(m for m in recorded_ws("okx") if '"data"' in m.text)
    decoded = codec.decode(message.text, "BTC")
    assert isinstance(decoded, Prints)
    assert decoded.items[0].base == pytest.approx(3.7328)
