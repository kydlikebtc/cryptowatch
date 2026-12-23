"""三所成交流的协议细节：订阅格式、taker 方向、数量单位、序号，以及录制报文的整段回放。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex.bybit_ws import BybitTradeCodec, bybit_trade_stream
from market.collectors.cex.coinbase_ws import coinbase_trade_stream
from market.collectors.cex.okx_ws import (
    OKX_INSTRUMENTS_URL,
    OkxTradeCodec,
    okx_contract_size_loader,
    okx_trade_stream,
)
from market.collectors.cex.trades_ws import (
    Ignored,
    Rejected,
    Subscribed,
    TradeBatch,
)
from market.collectors.cex.transport_ws import aux_http_client
from market.config import Settings
from netkit import ExchangeApiError, HttpRequestError, ResponseFormatError

from .fakes import (
    FIXTURES,
    MINUTE_MS,
    FakeConnect,
    Jump,
    ManualClock,
    Step,
    recorded,
    replay_minute,
)

BYBIT_T0 = 1_797_658_920_000
OKX_T0 = 1_797_658_980_000


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "RELAY_INGEST_SECRET": "unit-test-secret",
            "MARKET_HTTP_MAX_RETRIES": "0",
            "MARKET_HTTP_BACKOFF_BASE_S": "0",
        }
    )


async def _fixed_size(inst_id: str) -> float:
    return 0.01


# ---------------------------------------------------------------- Bybit
def test_bybit_subscribe_heartbeat_and_acks() -> None:
    codec = BybitTradeCodec()
    assert codec.subscribe_messages("BTC") == ('{"op":"subscribe","args":["publicTrade.BTCUSDT"]}',)
    assert codec.heartbeat == '{"op":"ping"}'
    ack, trade, *_ = recorded("bybit", "publicTrade_BTCUSDT")
    assert codec.decode(ack.text, "BTC") == Subscribed()
    pong = '{"success":true,"ret_msg":"pong","conn_id":"c","req_id":"","op":"ping"}'
    assert codec.decode(pong, "BTC") == Ignored()
    nack = '{"success":false,"ret_msg":"error:handler not found","op":"subscribe"}'
    assert codec.decode(nack, "BTC") == Rejected("订阅被拒: error:handler not found")
    assert codec.decode(trade.text, "ETH") == Ignored()  # 别的标的


def test_bybit_side_is_the_taker_side_and_size_is_in_base_coin() -> None:
    codec = BybitTradeCodec()
    first = recorded("bybit", "publicTrade_BTCUSDT")[1]
    decoded = codec.decode(first.text, "BTC")
    assert isinstance(decoded, TradeBatch)
    (trade,) = decoded.trades
    assert trade.trade_id == "4fc4f28a-5ba4-5e0c-87a1-6b3075b3bf1c"
    assert trade.ts_ms == 1_797_658_922_775
    assert trade.base == 0.001
    assert trade.taker_buy is True  # S="Buy"
    assert trade.seq_first is None  # seq 是跨序号，不连续，不能查缺口


def test_bybit_block_trades_are_excluded_and_bad_rows_rejected() -> None:
    codec = BybitTradeCodec()
    row = {"T": 1, "s": "BTCUSDT", "S": "Sell", "v": "2", "p": "1", "i": "x", "BT": True}
    block = json.dumps({"topic": "publicTrade.BTCUSDT", "data": [row]})
    assert codec.decode(block, "BTC") == TradeBatch(())
    for patch in ({"S": "Hold"}, {"i": ""}, {"v": "0"}, {"T": "x"}):
        bad = json.dumps({"topic": "publicTrade.BTCUSDT", "data": [{**row, "BT": False, **patch}]})
        with pytest.raises(ResponseFormatError):
            codec.decode(bad, "BTC")
    for data in ("oops", ["oops"]):
        with pytest.raises(ResponseFormatError):
            codec.decode(json.dumps({"topic": "publicTrade.BTCUSDT", "data": data}), "BTC")


# ---------------------------------------------------------------- OKX
async def test_okx_subscribe_heartbeat_events_and_notices() -> None:
    codec = OkxTradeCodec(_fixed_size)
    await codec.prepare("BTC")
    assert codec.url == "wss://ws.okx.com/ws/v5/public"
    assert codec.subscribe_messages("BTC") == (
        '{"op":"subscribe","args":[{"channel":"trades","instId":"BTC-USDT-SWAP"}]}',
    )
    assert codec.heartbeat == "ping"
    assert codec.decode("pong", "BTC") == Ignored()
    ack = recorded("okx", "trades_BTC-USDT-SWAP")[0]
    assert codec.decode(ack.text, "BTC") == Subscribed()
    error = '{"event":"error","code":"60012","msg":"Invalid request","connId":"a"}'
    assert codec.decode(error, "BTC") == Rejected("订阅被拒: 60012 Invalid request")
    upgrade = '{"event":"notice","code":"64008","msg":"The connection will soon be closed"}'
    assert codec.decode(upgrade, "BTC") == Rejected("服务端升级，连接即将关闭")
    port = '{"event":"notice","code":"64010","msg":"WebSocket port 8443 will be retired soon."}'
    assert codec.decode(port, "BTC") == Ignored()
    assert codec.decode('{"event":"channel-conn-count","connCount":"1"}', "BTC") == Ignored()
    other = '{"arg":{"channel":"tickers","instId":"BTC-USDT-SWAP"},"data":[]}'
    assert codec.decode(other, "BTC") == Ignored()


async def test_okx_contracts_are_converted_and_aggregation_gives_a_sequence_range() -> None:
    codec = OkxTradeCodec(_fixed_size)
    await codec.prepare("BTC")
    row = {
        "instId": "BTC-USDT-SWAP",
        "tradeId": "3321570300",
        "px": "46938.7",
        "sz": "301.49",
        "side": "sell",
        "ts": "1797659007000",
        "count": "3",
    }
    text = json.dumps({"arg": {"channel": "trades", "instId": "BTC-USDT-SWAP"}, "data": [row]})

    decoded = codec.decode(text, "BTC")

    assert isinstance(decoded, TradeBatch)
    (trade,) = decoded.trades
    assert trade.base == pytest.approx(3.0149)  # 301.49 张 × 0.01 BTC
    assert trade.taker_buy is False
    assert trade.count == 3
    assert (trade.seq_first, trade.seq_last) == (3_321_570_298, 3_321_570_300)
    assert codec.decode(text, "ETH") == Ignored()
    for patch in ({"side": "x"}, {"count": "0"}, {"sz": "-1"}, {"tradeId": None}):
        bad = json.dumps(
            {"arg": {"channel": "trades", "instId": "BTC-USDT-SWAP"}, "data": [{**row, **patch}]}
        )
        with pytest.raises(ResponseFormatError):
            codec.decode(bad, "BTC")
    for data in ("oops", ["oops"]):
        broken = {"arg": {"channel": "trades", "instId": "BTC-USDT-SWAP"}, "data": data}
        with pytest.raises(ResponseFormatError):
            codec.decode(json.dumps(broken), "BTC")


async def test_okx_refuses_to_convert_before_the_contract_size_is_known() -> None:
    codec = OkxTradeCodec(_fixed_size)
    trade = recorded("okx", "trades_BTC-USDT-SWAP")[1]
    with pytest.raises(ResponseFormatError, match="合约面值尚未加载"):
        codec.decode(trade.text, "BTC")


async def test_okx_prepare_keeps_the_last_good_contract_size_when_refresh_fails() -> None:
    answers: list[float | Exception] = [
        HttpRequestError("timeout", path="/api/v5/public/instruments", attempts=1),
        0.01,
        HttpRequestError("timeout", path="/api/v5/public/instruments", attempts=1),
    ]

    async def _loader(inst_id: str) -> float:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    codec = OkxTradeCodec(_loader)
    with pytest.raises(HttpRequestError):  # 从没成功过：不许猜面值
        await codec.prepare("BTC")
    await codec.prepare("BTC")
    await codec.prepare("BTC")  # 刷新失败，沿用 0.01
    trade = recorded("okx", "trades_BTC-USDT-SWAP")[1]
    decoded = codec.decode(trade.text, "BTC")
    assert isinstance(decoded, TradeBatch)
    assert decoded.trades[0].base == pytest.approx(0.01)  # 录制里第一笔 sz=1 张


def _instruments() -> dict[str, Any]:
    path = Path(FIXTURES / "okx" / "ws" / "instruments_BTC-USDT-SWAP.json")
    body: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return body


@respx.mock
async def test_okx_contract_size_comes_from_the_public_instruments_endpoint(
    clean_env: pytest.MonkeyPatch,
) -> None:
    route = respx.get(OKX_INSTRUMENTS_URL).mock(
        return_value=httpx.Response(200, json=_instruments())
    )
    http = aux_http_client(_settings(), FixedClock(OKX_T0), venue="okx", source="okx.ws.x")
    try:
        size = await okx_contract_size_loader(http)("BTC-USDT-SWAP")
    finally:
        await http.aclose()
    assert size == pytest.approx(0.01)
    assert dict(route.calls[0].request.url.params) == {
        "instType": "SWAP",
        "instId": "BTC-USDT-SWAP",
    }


@respx.mock
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"code": "51001", "msg": "Instrument ID does not exist", "data": []}, ExchangeApiError),
        ({"code": "0", "data": []}, ResponseFormatError),
        (
            {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "ctType": "inverse"}]},
            ResponseFormatError,
        ),
        (["not", "an", "object"], ResponseFormatError),
    ],
)
async def test_okx_contract_size_rejects_errors_and_non_linear_contracts(
    clean_env: pytest.MonkeyPatch, body: Any, error: type[Exception]
) -> None:
    respx.get(OKX_INSTRUMENTS_URL).mock(return_value=httpx.Response(200, json=body))
    http = aux_http_client(_settings(), FixedClock(OKX_T0), venue="okx", source="okx.ws.x")
    try:
        with pytest.raises(error):
            await okx_contract_size_loader(http)("BTC-USDT-SWAP")
    finally:
        await http.aclose()


async def test_okx_recording_replays_into_a_complete_minute() -> None:
    rows = recorded("okx", "trades_BTC-USDT-SWAP")
    ack = replace(rows[0], at_ms=OKX_T0 - 30_000)
    steps: list[Step] = [ack, *rows[1:], Jump(OKX_T0 + MINUTE_MS + 2_500)]

    _, full = await replay_minute(OkxTradeCodec(_fixed_size), steps, OKX_T0 - 30_000)

    assert full.open_ms == OKX_T0
    assert (full.venue, full.market) == ("okx", "perp")
    assert full.buy_base == pytest.approx(7.0958)
    assert full.sell_base == pytest.approx(4.8021)
    assert full.trades == 475  # 235 条聚合消息
    assert full.complete is True  # tradeId − count 连续，无缺口


async def test_okx_missing_message_is_detected_by_trade_id_continuity() -> None:
    rows = recorded("okx", "trades_BTC-USDT-SWAP")
    ack = replace(rows[0], at_ms=OKX_T0 - 30_000)
    steps: list[Step] = [ack, *rows[1:50], *rows[51:], Jump(OKX_T0 + MINUTE_MS + 2_500)]  # 丢一条

    _, full = await replay_minute(OkxTradeCodec(_fixed_size), steps, OKX_T0 - 30_000)

    assert full.trades < 475
    assert full.complete is False


# ---------------------------------------------------------------- 工厂
async def test_factories_build_streams_from_settings(clean_env: pytest.MonkeyPatch) -> None:
    settings = _settings()
    clock = ManualClock(BYBIT_T0)
    connect = FakeConnect(clock)

    bybit = bybit_trade_stream(settings, clock, connect=connect)
    coinbase = coinbase_trade_stream(settings, clock, connect=connect)
    okx = okx_trade_stream(settings, clock, connect=connect, contract_size=_fixed_size)
    okx_default = okx_trade_stream(
        settings, clock
    )  # 自建合约信息客户端与真实传输，但不发起任何连接

    assert [(s.venue, s.market) for s in (bybit, okx, coinbase)] == [
        ("bybit", "perp"),
        ("okx", "perp"),
        ("coinbase", "spot"),
    ]
    assert [s.health().source for s in (bybit, okx, coinbase)] == [
        "bybit.ws",
        "okx.ws",
        "coinbase.ws",
    ]
    for stream in (bybit, okx, coinbase, okx_default):
        await stream.aclose()
    assert connect.urls == []
