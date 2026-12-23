"""动向判定的回放：人工夹具（期望值手算）与录制的真实成交明细。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final, cast

import pytest

from chain.calc.hl import (
    MoverIdentity,
    MovesState,
    confirm_moves,
    initial_moves_state,
    step_moves,
    to_smart_events,
    tracked_trades,
)
from chain.calc.state_codec import dump_state
from chain.domain import HlAccountState, HlTrackedTrade, HlTrade
from chain.testing import NOW_MS, make_account, make_position, make_trade, synthetic_address
from contract import SmartEvent

from .support import PROFILE_RULES, logged

FIXTURES: Final = Path(__file__).with_name("fixtures")
CASES: Final[list[dict[str, Any]]] = json.loads(
    (FIXTURES / "moves_cases.json").read_text(encoding="utf-8")
)["cases"]
RECORDED: Final[list[dict[str, Any]]] = json.loads(
    (FIXTURES / "recorded_fills.json").read_text(encoding="utf-8")
)["accounts"]
COUNTERPARTY: Final = 900
ANY_SIZE: Final = PROFILE_RULES.model_copy(
    update={"moves": PROFILE_RULES.moves.model_copy(update={"min_usd": 1e-9})}
)
"""录制的两个地址单笔只有几十到几千美元，回放时放开金额门槛。"""


def _public_trade(index: int, row: list[Any]) -> HlTrade:
    offset, side, size, price, tid = row[:5]
    buyer, seller = (index, COUNTERPARTY) if side == "buy" else (COUNTERPARTY, index)
    return make_trade(tid, buyer, seller, size, price, ts_ms=NOW_MS + offset)


def _account(index: int, raw: dict[str, Any]) -> HlAccountState:
    ts_ms = NOW_MS + raw["offset_ms"]
    if raw["size"] == 0:
        return make_account(index, None, ts_ms=ts_ms)
    position = make_position(
        index, raw["size"], raw["entry"], liq_price=raw["liq"], leverage=raw["leverage"]
    )
    return make_account(index, position, ts_ms=ts_ms)


def _feed(index: int, trades: list[HlTrackedTrade], now_ms: int) -> MovesState:
    watch = {synthetic_address(index): MoverIdentity("smart", False, None)}
    ordered = sorted(trades, key=lambda t: (t.ts_ms, t.tid, t.address))
    return step_moves(
        initial_moves_state(ANY_SIZE), ordered, watch, now_ms=now_ms, window_h=72, rules=ANY_SIZE
    )


def _publish(index: int, state: MovesState, now_ms: int) -> tuple[SmartEvent, ...]:
    watch = {synthetic_address(index): MoverIdentity("smart", False, None)}
    return to_smart_events(
        state, watch, now_ms=now_ms, window_h=72, max_events=1_000, rules=ANY_SIZE
    )


# ---------- 人工夹具 ----------


def _replay_case(case: dict[str, Any]) -> tuple[SmartEvent, ...]:
    """按运行时的做法：每来一笔就用缓存仓位判定，并把缓存推到成交之后。"""
    me, size = synthetic_address(1), case["start"]
    rows: list[HlTrackedTrade] = []
    for raw in case["trades"]:
        rows += tracked_trades(_public_trade(1, raw), {me: size})
        size = rows[-1].new_size_base
    account = _account(1, case["account"])
    state = confirm_moves(_feed(1, rows, account.ts_ms), account, "BTC", ANY_SIZE)
    return _publish(1, state, account.ts_ms)


@pytest.mark.parametrize("case", CASES, ids=lambda c: cast("str", c["name"]))
def test_case(case: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    (event,) = _replay_case(case)
    want = case["expect"]
    assert (event.action, event.side) == (want["action"], want["side"])
    assert event.delta_btc == pytest.approx(want["delta"])
    assert event.pos_btc == pytest.approx(want["pos"])
    assert event.price == pytest.approx(want["price"])
    assert (event.leverage, event.entry_px, event.liq_px) == (
        want["leverage"], want["entry"], want["liq"],
    )  # fmt: skip
    assert event.confirmed
    mismatches = logged(caplog, "hl_move_mismatch")
    assert len(mismatches) == int(want["mismatch"])
    if mismatches:
        predicted = case["start"] + sum(t[2] if t[1] == "buy" else -t[2] for t in case["trades"])
        assert mismatches[0]["predicted"] == pytest.approx(predicted)
        assert mismatches[0]["actual"] == case["account"]["size"]


def test_every_action_has_at_least_three_cases_plus_a_mismatch() -> None:
    clean = [c["expect"]["action"] for c in CASES if not c["expect"]["mismatch"]]
    assert all(clean.count(a) >= 3 for a in ("open", "add", "reduce", "close", "flip"))
    assert any(c["expect"]["mismatch"] for c in CASES)


# ---------- 录制的真实成交 ----------


def _recorded_trades(account: dict[str, Any]) -> list[HlTrackedTrade]:
    index = account["index"]
    rows: list[HlTrackedTrade] = []
    for raw in account["fills"]:
        rows += tracked_trades(_public_trade(index, raw), {synthetic_address(index): raw[5]})
    return rows


def _official(direction: str) -> set[str]:
    """接口的动作原文对应哪些归类；它不区分开仓与加仓、减仓与平仓。"""
    if ">" in direction:
        return {"flip"}
    return {"open", "add"} if direction.startswith("Open") else {"reduce", "close"}


@pytest.mark.parametrize("account", RECORDED, ids=lambda a: f"account{a['index']}")
def test_recorded_actions_match_the_exchange_wording(account: dict[str, Any]) -> None:
    trades = _recorded_trades(account)
    assert len(trades) == len(account["fills"])
    for trade, raw in zip(trades, account["fills"], strict=True):
        assert trade.action in _official(raw[6]), raw
        side = "short" if raw[6].endswith("Short") else "long"
        end = trade.new_size_base if trade.action in ("open", "add", "flip") else raw[5]
        assert (end > 0) == (side == "long"), raw


def test_recording_covers_all_five_actions() -> None:
    actions = [t.action for t in _recorded_trades(RECORDED[0])]
    assert all(actions.count(a) >= 3 for a in ("open", "add", "reduce", "close", "flip"))


@pytest.mark.parametrize("account", RECORDED, ids=lambda a: f"account{a['index']}")
def test_recorded_merge_keeps_the_position_chain(
    account: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """同一毫秒内 tid 次序与先后相反时，合并后的首尾仓位仍须首尾相接，并与真实仓位一致。"""
    polled = _account(account["index"], account["account"])
    state = _feed(account["index"], _recorded_trades(account), polled.ts_ms)
    for move in state.moves:
        assert abs(move.new_size - move.prev_size) == pytest.approx(move.traded_base)
    for before, after in zip(state.moves, state.moves[1:], strict=False):
        assert after.prev_size == pytest.approx(before.new_size, abs=1e-9)
    assert state.moves[-1].new_size == pytest.approx(account["account"]["size"])

    confirmed = confirm_moves(state, polled, "BTC", ANY_SIZE)
    assert not logged(caplog, "hl_move_mismatch")
    assert all(m.confirmed for m in confirmed.moves)
    last = _publish(account["index"], confirmed, polled.ts_ms)[0]
    assert (last.leverage, last.entry_px, last.liq_px) == (
        account["account"]["leverage"], account["account"]["entry"], account["account"]["liq"],
    )  # fmt: skip


def test_recorded_merged_moves_match_the_hand_worked_list() -> None:
    account = RECORDED[1]
    state = _feed(account["index"], _recorded_trades(account), NOW_MS + 2_000_000)
    events = _publish(account["index"], state, NOW_MS + 2_000_000)[::-1]
    assert [
        {"action": e.action, "side": e.side, "delta": e.delta_btc, "pos": e.pos_btc} for e in events
    ] == account["merged"]


def test_replaying_twice_is_byte_identical() -> None:
    trades = _recorded_trades(RECORDED[0])
    once, again = (dump_state(_feed(1, trades, NOW_MS + 6_000_000)) for _ in range(2))
    assert once == again


def test_truncated_replay_is_a_prefix() -> None:
    """只喂到某一时刻的结果，除了最后一个还可能续并的动作，与全量回放的前半段相同。"""
    trades = _recorded_trades(RECORDED[0])
    full = _feed(1, trades, NOW_MS + 6_000_000).moves
    for cut in range(20, len(trades), 37):
        part = _feed(1, trades[:cut], NOW_MS + 6_000_000).moves
        assert part[:-1] == full[: len(part) - 1]
