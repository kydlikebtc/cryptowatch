"""WS 报文解析：录制的真实报文（已脱敏）+ 边界样例。"""

from __future__ import annotations

import json

import pytest

from chain.collectors.hl import parse_ws
from chain.collectors.hl.parse_ws import Ack, Data, Pong, Refused, Unknown
from chain.testing import NOW_MS, assert_no_full_address, synthetic_address
from netkit import ResponseFormatError

from .hl_replay import PONG, load_ws, raw_trade, ws_texts


def test_recorded_frames_are_recognised() -> None:
    kinds = [type(parse_ws.decode(text)) for text in ws_texts("trades_session1")]
    assert kinds[0] is Ack
    assert Pong in kinds
    assert kinds.count(Data) == len(kinds) - 2


def test_recorded_errors() -> None:
    frames = [parse_ws.decode(text) for text in ws_texts("errors")]
    assert [type(frame) for frame in frames] == [Refused, Refused, Unknown, Unknown]
    assert isinstance(frames[0], Refused)
    assert_no_full_address(frames[0].reason)


def test_refusals_hide_addresses() -> None:
    address = synthetic_address(3)
    text = json.dumps({"channel": "error", "data": f"Invalid subscription {address}"})
    frame = parse_ws.decode(text)
    assert isinstance(frame, Refused)
    assert_no_full_address(frame.reason)


@pytest.mark.parametrize("text", ["not json", "[]", "{}", '{"channel": 3}'])
def test_undecodable_messages(text: str) -> None:
    with pytest.raises(ResponseFormatError):
        parse_ws.decode(text)


def test_other_channels_are_ignored() -> None:
    assert parse_ws.decode('{"channel": "notification", "data": {}}') == Unknown("notification")
    assert parse_ws.decode(PONG) == Pong()


def test_subscribe_message() -> None:
    body = json.loads(parse_ws.subscribe_message({"type": "trades", "coin": "BTC"}))
    assert body == {"method": "subscribe", "subscription": {"type": "trades", "coin": "BTC"}}


def test_recorded_trades() -> None:
    row = next(r for r in load_ws("trades_session1") if r["msg"]["channel"] == "trades")
    batch = parse_ws.parse_trades(row["msg"]["data"], "BTC")
    assert (len(batch.trades), batch.errors) == (30, ())
    assert [t.ts_ms for t in batch.trades] == sorted(t.ts_ms for t in batch.trades)
    assert {t.taker_side for t in batch.trades} <= {"buy", "sell"}


def test_side_is_the_taker_and_users_are_buyer_then_seller() -> None:
    buyer, seller = synthetic_address(1), synthetic_address(2)
    raw = raw_trade(1, NOW_MS, side="A", users=["0x" + buyer[2:].upper(), seller])
    trade = parse_ws.parse_trades([raw], "BTC").trades[0]
    assert (trade.taker_side, trade.buyer, trade.seller) == ("sell", buyer, seller)


def test_out_of_order_batches_are_sorted_and_other_coins_dropped() -> None:
    rows = [raw_trade(2, 200), raw_trade(1, 100), raw_trade(3, 150, coin="ETH")]
    assert [t.tid for t in parse_ws.parse_trades(rows, "BTC").trades] == [1, 2]


def test_one_bad_trade_does_not_sink_the_batch() -> None:
    rows = [
        raw_trade(1, 100),
        raw_trade(2, 101, px="0"),
        raw_trade(3, 102, users=["0x1"]),
        raw_trade(4, 103, side="?"),
        "junk",
        raw_trade(5, 104),
    ]
    batch = parse_ws.parse_trades(rows, "BTC")
    assert [t.tid for t in batch.trades] == [1, 5]
    assert len(batch.errors) == 4


def test_trades_payload_must_be_a_list() -> None:
    with pytest.raises(ResponseFormatError):
        parse_ws.parse_trades({"coin": "BTC"}, "BTC")


def test_recorded_active_ctx() -> None:
    row = next(r for r in load_ws("active_asset_ctx") if r["msg"]["channel"] == "activeAssetCtx")
    ctx = parse_ws.parse_active_ctx(row["msg"]["data"], "BTC", row["recv_ms"])
    assert ctx is not None
    assert (ctx.ts_ms, ctx.mark_price, ctx.oi_base) == (row["recv_ms"], 47327.0, 47156.82876)
    assert parse_ws.parse_active_ctx(row["msg"]["data"], "ETH", 0) is None


def test_recorded_user_state() -> None:
    row = next(
        r for r in load_ws("clearinghouse_state") if r["msg"]["channel"] == "clearinghouseState"
    )
    state = parse_ws.parse_user_state(row["msg"]["data"], "BTC")
    assert state.address == row["msg"]["data"]["user"]
    assert (state.n_positions, len(state.positions)) == (17, 1)
    assert state.ts_ms == 1798016796378
