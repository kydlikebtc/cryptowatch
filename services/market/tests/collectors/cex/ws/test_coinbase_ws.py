"""Coinbase 成交流的协议细节：maker 方向换算、last_match 锚点、trade_id 连续性与录制回放。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from market.collectors.cex.coinbase_ws import CoinbaseTradeCodec
from market.collectors.cex.trades_ws import Ignored, Rejected, SeqAnchor, Subscribed, TradeBatch
from netkit import ResponseFormatError

from .fakes import MINUTE_MS, Jump, Step, recorded, replay_minute

COINBASE_T0 = 1_797_658_920_000


def test_coinbase_subscribe_and_control_messages() -> None:
    codec = CoinbaseTradeCodec()
    assert codec.url == "wss://ws-feed.exchange.coinbase.com"
    assert codec.heartbeat is None
    assert codec.subscribe_messages("BTC") == (
        '{"type":"subscribe","product_ids":["BTC-USD"],"channels":["matches","heartbeat"]}',
    )
    ack, last_match, *_ = recorded("coinbase", "matches_BTC-USD")
    assert codec.decode(ack.text, "BTC") == Subscribed()
    assert codec.decode(last_match.text, "BTC") == SeqAnchor(1_194_198_175, 1_797_658_954_372)
    beat = '{"type":"heartbeat","last_trade_id":1,"product_id":"BTC-USD","sequence":2}'
    assert codec.decode(beat, "BTC") == Ignored()
    error = '{"type":"error","message":"Failed to subscribe","reason":"bad product"}'
    assert codec.decode(error, "BTC") == Rejected("订阅被拒: Failed to subscribe bad product")


def test_coinbase_side_is_the_maker_side() -> None:
    codec = CoinbaseTradeCodec()
    match = recorded("coinbase", "matches_BTC-USD")[2]  # side="buy"：买单被吃
    decoded = codec.decode(match.text, "BTC")
    assert isinstance(decoded, TradeBatch)
    (trade,) = decoded.trades
    assert trade.taker_buy is False  # maker 买 = taker 卖
    assert trade.base == 0.00000002
    assert trade.ts_ms == 1_797_658_954_538  # 2026-12-19T05:42:34.538424Z
    assert (trade.trade_id, trade.seq_first, trade.seq_last) == (
        "1194198176",
        1_194_198_176,
        1_194_198_176,
    )
    flipped = json.loads(match.text) | {"side": "sell"}
    taker_buy = codec.decode(json.dumps(flipped), "BTC")
    assert isinstance(taker_buy, TradeBatch)
    assert taker_buy.trades[0].taker_buy is True
    assert codec.decode(match.text, "ETH") == Ignored()


def test_coinbase_rejects_malformed_matches() -> None:
    codec = CoinbaseTradeCodec()
    good = json.loads(recorded("coinbase", "matches_BTC-USD")[2].text)
    for patch in (
        {"side": "x"},
        {"size": "0"},
        {"trade_id": "abc"},
        {"time": 12345},
        {"time": "yesterday"},
        {"time": "2026-12-19T05:42:34.538424"},  # 缺时区
    ):
        with pytest.raises(ResponseFormatError):
            codec.decode(json.dumps(good | patch), "BTC")


async def test_coinbase_recording_replays_without_counting_the_last_match() -> None:
    rows = recorded("coinbase", "matches_BTC-USD")
    ack = replace(rows[0], at_ms=COINBASE_T0 - 30_000)
    steps: list[Step] = [ack, *rows[1:], Jump(COINBASE_T0 + MINUTE_MS + 2_500)]

    _, full = await replay_minute(CoinbaseTradeCodec(), steps, COINBASE_T0 - 30_000)

    assert full.open_ms == COINBASE_T0
    assert (full.venue, full.market) == ("coinbase", "spot")
    assert full.buy_base == pytest.approx(0.10502854)
    assert full.sell_base == pytest.approx(1.44342312)
    assert full.trades == 220  # last_match 不计
    assert full.complete is True


async def test_coinbase_dropped_match_is_detected_by_trade_id_continuity() -> None:
    rows = recorded("coinbase", "matches_BTC-USD")
    ack = replace(rows[0], at_ms=COINBASE_T0 - 30_000)
    matches = [row for row in rows[2:] if '"type":"match"' in row.text]
    steps: list[Step] = [
        ack,
        rows[1],
        *matches[:40],
        *matches[41:],
        Jump(COINBASE_T0 + MINUTE_MS + 2_500),
    ]

    _, full = await replay_minute(CoinbaseTradeCodec(), steps, COINBASE_T0 - 30_000)

    assert full.trades == 219
    assert full.complete is False


async def test_coinbase_out_of_order_matches_are_all_counted_and_stay_complete() -> None:
    rows = recorded("coinbase", "matches_BTC-USD")
    ack = replace(rows[0], at_ms=COINBASE_T0 - 30_000)
    matches = [row for row in rows[2:] if '"type":"match"' in row.text]
    shuffled = [*matches[:40], matches[41], matches[40], *matches[42:]]
    steps: list[Step] = [ack, rows[1], *shuffled, Jump(COINBASE_T0 + MINUTE_MS + 2_500)]

    _, full = await replay_minute(CoinbaseTradeCodec(), steps, COINBASE_T0 - 30_000)

    assert full.trades == 220
    assert full.sell_base == pytest.approx(1.44342312)
    assert full.complete is True  # 缺的那笔在产出前补上了
