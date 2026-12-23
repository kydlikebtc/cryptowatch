"""动向判定：归类、合并、确认、对外事件（规格 5.6）。"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence

import pytest

from chain.calc.hl import (
    MoverIdentity,
    MovesState,
    classify_move,
    confirm_moves,
    initial_moves_state,
    step_moves,
    to_smart_events,
    tracked_trades,
)
from chain.calc.state_codec import dump_state, load_state
from chain.domain import HlTag, HlTrackedTrade, MoveAction, TakerSide
from chain.testing import (
    NOW_MS,
    assert_no_full_address,
    make_account,
    make_position,
    make_trade,
    synthetic_address,
)
from contract import RecentPnl, SmartEvent

from .support import HOUR_MS, PROFILE_RULES, SECOND_MS, logged

PX = 97_000.0
D7 = RecentPnl(pnl_usd=268_400.0, rounds_n=6, win_rate_pct=83.3)
WATCH = {
    synthetic_address(1): MoverIdentity("smart", False, D7),
    synthetic_address(2): MoverIdentity("weak", False, None),
    synthetic_address(3): MoverIdentity(None, True, None),
    synthetic_address(4): MoverIdentity("mm", True, None),
    synthetic_address(5): MoverIdentity("neutral", False, None),
}


def _trade(
    tid: int, side: TakerSide, size: float, prev: float, *, at: int = 0, index: int = 1,
    price: float = PX,
) -> HlTrackedTrade:  # fmt: skip
    new = prev + (size if side == "buy" else -size)
    action = classify_move(prev, new)
    return HlTrackedTrade(
        tid, synthetic_address(index), "BTC", NOW_MS + at, side, action, size, price, prev
    )


def _step(
    state: MovesState,
    *trades: HlTrackedTrade,
    watch: Mapping[str, MoverIdentity] = WATCH,
    now_ms: int = NOW_MS + 60 * SECOND_MS,
) -> MovesState:
    return step_moves(state, trades, watch, now_ms=now_ms, window_h=72, rules=PROFILE_RULES)


def _events(
    state: MovesState,
    *,
    watch: Mapping[str, MoverIdentity] = WATCH,
    now_ms: int = NOW_MS + 60 * SECOND_MS,
    max_events: int = 40,
) -> tuple[SmartEvent, ...]:
    return to_smart_events(
        state, watch, now_ms=now_ms, window_h=72, max_events=max_events, rules=PROFILE_RULES
    )


EMPTY = initial_moves_state(PROFILE_RULES)


@pytest.mark.parametrize(
    ("prev", "new", "action"),
    [
        (0.0, 3.0, "open"), (0.0, -3.0, "open"), (4e-10, 3.0, "open"),
        (2.0, 5.0, "add"), (-2.0, -5.0, "add"), (0.00001, 0.00002, "add"),
        (5.0, 2.0, "reduce"), (-5.0, -2.0, "reduce"), (5.0, 0.00001, "reduce"),
        (5.0, 0.0, "close"), (-5.0, 0.0, "close"), (0.3, 0.3 - 0.1 - 0.2, "close"),
        (5.0, -2.0, "flip"), (-5.0, 2.0, "flip"), (-0.00001, 7.0, "flip"),
    ],
)  # fmt: skip
def test_classify(prev: float, new: float, action: MoveAction) -> None:
    assert classify_move(prev, new) == action


@pytest.mark.parametrize(("prev", "new"), [(3.0, 3.0), (0.0, 0.0), (0.0, 5e-10), (2.0, 2.0)])
def test_classify_rejects_no_change(prev: float, new: float) -> None:
    with pytest.raises(ValueError, match="没有变化"):
        classify_move(prev, new)


# ---------- 成交流 → 被追踪地址的成交 ----------


def test_buyer_adds_and_seller_subtracts_whoever_is_taker() -> None:
    trade = make_trade(7, buyer=1, seller=2, size_base=3.0, price=PX, taker_side="sell")
    rows = tracked_trades(trade, {synthetic_address(1): 1.0, synthetic_address(2): 3.0})
    assert [(r.address, r.side, r.action, r.prev_size_base) for r in rows] == [
        (synthetic_address(1), "buy", "add", 1.0),
        (synthetic_address(2), "sell", "close", 3.0),
    ]
    assert [r.new_size_base for r in rows] == [4.0, 0.0]
    assert {(r.tid, r.symbol, r.ts_ms, r.size_base, r.price) for r in rows} == {
        (7, "BTC", NOW_MS, 3.0, PX)
    }


def test_only_tracked_parties_are_returned() -> None:
    trade = make_trade(7, buyer=1, seller=2)
    assert tracked_trades(trade, {}) == ()
    (seller,) = tracked_trades(trade, {synthetic_address(2): 0.0})
    assert (seller.address, seller.action) == (synthetic_address(2), "open")


def test_self_trade_changes_nothing() -> None:
    assert tracked_trades(make_trade(7, buyer=1, seller=1), {synthetic_address(1): 5.0}) == ()


# ---------- 合并 ----------


def test_same_side_within_the_window_merges() -> None:
    state = _step(
        EMPTY,
        _trade(1, "buy", 2.0, 0.0),
        _trade(2, "buy", 1.0, 2.0, at=8_000, price=97_300.0),
    )
    (move,) = state.moves
    assert (move.first_tid, move.first_ms, move.last_ms) == (1, NOW_MS, NOW_MS + 8_000)
    assert (move.prev_size, move.new_size, move.traded_base) == (0.0, 3.0, 3.0)
    assert move.traded_usd == 2 * PX + 97_300.0


def test_gap_side_change_or_other_address_starts_a_new_move() -> None:
    state = _step(
        EMPTY,
        _trade(1, "buy", 2.0, 0.0),
        _trade(2, "buy", 1.0, 0.0, at=500, index=2),
        _trade(3, "sell", 1.0, 2.0, at=1_000),
        _trade(4, "sell", 1.0, 1.0, at=9_001),
    )
    assert [(m.address, m.first_tid) for m in state.moves] == [
        (synthetic_address(1), 1), (synthetic_address(2), 2),
        (synthetic_address(1), 3), (synthetic_address(1), 4),
    ]  # fmt: skip


def test_window_is_measured_from_the_previous_trade() -> None:
    trades = [_trade(i, "buy", 1.0, float(i), at=i * 7_000) for i in range(5)]
    (move,) = _step(EMPTY, *trades).moves
    assert (move.prev_size, move.new_size) == (0.0, 5.0)


@pytest.mark.parametrize("split", range(1, 6))
def test_batches_give_the_same_state_as_one_pass(split: int) -> None:
    # 2、3、4 号同一毫秒：切在中间也不许漏掉或重复计入。
    trades = [
        _trade(9, "buy", 1.0, 0.0), _trade(2, "buy", 1.0, 2.0, at=100),
        _trade(3, "buy", 1.0, 1.0, at=100), _trade(4, "buy", 1.0, 3.0, at=100),
        _trade(5, "sell", 6.0, 4.0, at=200), _trade(6, "sell", 1.0, -2.0, at=900),
    ]  # fmt: skip
    whole = _step(EMPTY, *trades)
    batched = _step(_step(EMPTY, *trades[:split]), *trades[split:])
    assert batched == whole
    refed = _step(batched, *trades)
    assert refed == whole
    assert [(m.prev_size, m.new_size) for m in whole.moves] == [(0.0, 4.0), (4.0, -3.0)]


def _two_way_trades(dice: random.Random, count: int) -> list[HlTrackedTrade]:
    """同一地址的随机成交，常有同一毫秒里又买又卖（编号与先后无关）。"""
    at, size, rows = 0, 5.0, []
    for tid in dice.sample(range(1_000), count):
        at += dice.choice((0, 0, 500, 9_000))
        side: TakerSide = dice.choice(("buy", "sell"))
        rows.append(_trade(tid, side, dice.choice((1.0, 2.0, 5.0)), size, at=at))
        size = rows[-1].new_size_base or 0.5
    return sorted(rows, key=lambda t: (t.ts_ms, t.tid, t.address))


@pytest.mark.parametrize("seed", range(60))
def test_any_split_gives_the_same_state_even_with_two_way_milliseconds(seed: int) -> None:
    dice = random.Random(seed)  # noqa: S311 —— 可复现的测试数据
    trades = _two_way_trades(dice, 14)
    whole = _step(EMPTY, *trades)
    for split in range(1, len(trades)):
        assert _step(_step(EMPTY, *trades[:split]), *trades[split:]) == whole


def test_confirmed_small_moves_are_dropped_once_nothing_needs_them() -> None:
    """不到门槛的动作只为 `recent` 服务：之前几条够用就行，不必把 72 小时全背着。"""
    keep = PROFILE_RULES.moves.recent_max
    small = [_trade(i, "buy" if i % 2 else "sell", 0.1, 9.0, at=i * 10_000) for i in range(1, 41)]
    now_ms = NOW_MS + 900 * SECOND_MS
    flat = make_account(1, make_position(1, 9.0), ts_ms=NOW_MS + 400_000)
    settled = confirm_moves(_step(EMPTY, *small, now_ms=now_ms), flat, "BTC", PROFILE_RULES)
    state = _step(settled, _trade(90, "sell", 9.0, 9.0, at=500_000), now_ms=now_ms)
    assert [m.first_tid for m in state.moves] == [*range(41 - keep, 41), 90]
    more = [_trade(100 + i, "buy", 0.1, 1.0, at=600_000 + i * 10_000) for i in range(20)]
    after = _step(state, *more, now_ms=now_ms)
    (event,) = _events(after, now_ms=now_ms)
    assert [m.ts_ms - NOW_MS for m in event.recent] == [i * 10_000 for i in range(40, 35, -1)]


def test_unconfirmed_moves_are_never_dropped() -> None:
    """还没确认的不能丢：确认时要靠它们判断实际仓位属于哪一个动作。"""
    small = [_trade(i, "buy" if i % 2 else "sell", 0.1, 9.0, at=i * 10_000) for i in range(1, 41)]
    assert len(_step(EMPTY, *small, now_ms=NOW_MS + 900 * SECOND_MS).moves) == 40


def test_unwatched_addresses_are_ignored_but_advance_the_cursor() -> None:
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0, at=70, index=9))
    assert (state.moves, state.cursor_ms) == ((), NOW_MS + 70)
    assert _step(state, _trade(2, "buy", 2.0, 0.0, at=69)).moves == ()


def test_cursor_never_goes_back_without_trades() -> None:
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0))
    assert _step(state) == state


def test_moves_older_than_the_window_are_dropped() -> None:
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0), _trade(2, "sell", 1.0, 2.0, at=30_000))
    later = _step(state, now_ms=NOW_MS + 72 * HOUR_MS + 1)
    assert [m.first_tid for m in later.moves] == [2]


def test_state_survives_the_codec() -> None:
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0), _trade(2, "sell", 1.0, 2.0, at=30))
    assert load_state(MovesState, dump_state(state)) == state


# ---------- 确认 ----------


def test_confirm_only_touches_moves_the_poll_has_seen() -> None:
    state = _step(
        EMPTY,
        _trade(1, "buy", 2.0, 0.0),
        _trade(2, "sell", 1.0, 2.0, at=20_000),
        _trade(3, "buy", 5.0, 1.0, at=40_000),
        _trade(4, "buy", 5.0, 0.0, at=20_000, index=2),
    )
    account = make_account(1, make_position(1, 1.0, 95_000.0), ts_ms=NOW_MS + 20_000)
    after = confirm_moves(state, account, "BTC", PROFILE_RULES)
    by_tid = {m.first_tid: m for m in after.moves}
    assert {tid: m.confirmed for tid, m in by_tid.items()} == {1: True, 2: True, 3: False, 4: False}
    # 更早的那个只标确认，不拿现在的仓位去补。
    assert (by_tid[1].new_size, by_tid[1].leverage, by_tid[1].entry_px) == (2.0, None, None)
    assert (by_tid[2].new_size, by_tid[2].leverage, by_tid[2].entry_px) == (1.0, 10.0, 95_000.0)


def test_confirm_without_pending_moves_returns_the_same_state() -> None:
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0, at=5_000))
    early = make_account(1, None, ts_ms=NOW_MS + 4_999)
    assert confirm_moves(state, early, "BTC", PROFILE_RULES) is state
    stranger = make_account(8, None, ts_ms=NOW_MS + 60_000)
    assert confirm_moves(state, stranger, "BTC", PROFILE_RULES) is state


def test_later_trade_in_the_window_reopens_a_confirmed_move() -> None:
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0))
    account = make_account(1, make_position(1, 2.0, 97_000.0), ts_ms=NOW_MS + 3_000)
    confirmed = confirm_moves(state, account, "BTC", PROFILE_RULES)
    (move,) = _step(confirmed, _trade(2, "buy", 1.0, 2.0, at=7_000)).moves
    assert (move.confirmed, move.new_size, move.leverage, move.entry_px) == (False, 3.0, None, None)


def test_cache_corrected_between_two_merged_trades() -> None:
    # 第一笔时缓存以为没有仓位；轮询纠正成 102 之后来了第二笔：前后仓位以纠正后的为准。
    state = _step(EMPTY, _trade(1, "buy", 2.0, 0.0), _trade(2, "buy", 2.0, 102.0, at=5_000))
    (move,) = state.moves
    assert (move.prev_size, move.new_size, move.traded_base) == (100.0, 104.0, 4.0)


def test_buy_and_sell_in_one_millisecond_settles_the_move_that_fits(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 实际先卖 5 平掉、再买 8 开新仓，但卖单的 tid 更大：tid 不代表先后，按末端更接近实际的定。
    state = _step(EMPTY, _trade(3, "buy", 8.0, 0.0), _trade(9, "sell", 5.0, 5.0))
    account = make_account(1, make_position(1, 8.0, 97_000.0), ts_ms=NOW_MS + 9_000)
    after = confirm_moves(state, account, "BTC", PROFILE_RULES)
    assert {m.first_tid: (m.new_size, m.entry_px, m.confirmed) for m in after.moves} == {
        3: (8.0, 97_000.0, True),
        9: (0.0, None, True),
    }
    assert logged(caplog, "hl_move_mismatch") == []


@pytest.mark.parametrize(("actual", "mismatches"), [(100.0, 0), (99.9, 1)])
def test_mismatch_is_only_logged_beyond_the_tolerance(
    actual: float, mismatches: int, caplog: pytest.LogCaptureFixture
) -> None:
    # 预测 105：与 100 恰好差 5%（容差），与 99.9 差 5.1%。
    state = _step(EMPTY, _trade(1, "buy", 5.0, 100.0))
    account = make_account(1, make_position(1, actual), ts_ms=NOW_MS + 9_000)
    (move,) = confirm_moves(state, account, "BTC", PROFILE_RULES).moves
    assert move.new_size == actual
    assert len(logged(caplog, "hl_move_mismatch")) == mismatches


def test_small_mismatch_must_not_contradict_the_trade_direction() -> None:
    # 10 卖 0.3，实际却是 10.05（偏差 3.6%，在容差内）：仍然是减仓，不能变成「加仓」。
    state = _step(EMPTY, _trade(1, "sell", 0.3, 10.0))
    account = make_account(1, make_position(1, 10.05), ts_ms=NOW_MS + 9_000)
    (move,) = confirm_moves(state, account, "BTC", PROFILE_RULES).moves
    assert move.new_size == 10.05
    assert classify_move(move.prev_size, move.new_size) == "reduce"


# ---------- 对外事件 ----------


def test_event_fields_and_masking() -> None:
    state = _step(EMPTY, _trade(906, "buy", 5.0, 0.0), _trade(907, "buy", 5.0, 5.0, at=900,
                                                              price=97_200.0))  # fmt: skip
    (event,) = _events(state)
    assert event.id == f"{event.addr_id}:906"
    assert (event.ts_ms, event.tag, event.is_whale, event.d7) == (NOW_MS + 900, "smart", False, D7)
    assert (event.action, event.side, event.confirmed) == ("open", "long", False)
    assert (event.price, event.delta_btc, event.pos_btc) == (97_100.0, 10.0, 10.0)
    assert (event.delta_usd_m, event.pos_usd_m) == (0.971, 0.971)
    assert (event.leverage, event.entry_px, event.liq_px, event.recent) == (None, None, None, ())
    assert_no_full_address(event)


@pytest.mark.parametrize(("size", "shown"), [(2.58, True), (2.57, False)])
def test_notional_threshold(size: float, shown: bool) -> None:
    assert bool(_events(_step(EMPTY, _trade(1, "buy", size, 0.0)))) == shown


def test_notional_exactly_at_the_threshold_is_shown() -> None:
    assert PROFILE_RULES.moves.min_usd == 250_000
    assert _events(_step(EMPTY, _trade(1, "buy", 2.5, 0.0, price=100_000.0)))


@pytest.mark.parametrize(
    ("index", "shown"), [(1, True), (2, True), (3, True), (4, True), (5, False), (9, False)]
)
def test_only_smart_weak_or_whales(index: int, shown: bool) -> None:
    identity = WATCH.get(synthetic_address(index), MoverIdentity(None, False, None))
    everyone = {**WATCH, synthetic_address(index): identity}
    state = _step(EMPTY, _trade(1, "buy", 50.0, 0.0, index=index), watch=everyone)
    assert bool(_events(state, watch=everyone)) == shown


def test_address_that_lost_its_tag_is_hidden() -> None:
    state = _step(EMPTY, _trade(1, "buy", 50.0, 0.0))
    assert _events(state, watch={}) == ()


def test_recent_moves_are_earlier_ones_of_any_size() -> None:
    trades = [_trade(i, "buy" if i % 2 else "sell", 0.1 * i, 9.0, at=i * 10_000) for i in range(8)
              if i]  # fmt: skip
    state = _step(EMPTY, *trades, _trade(99, "sell", 9.7, 9.7, at=90_000))
    (event,) = _events(state, now_ms=NOW_MS + 100_000)
    assert (event.action, event.side, event.pos_btc) == ("close", "long", 0.0)
    assert [m.ts_ms - NOW_MS for m in event.recent] == [70_000, 60_000, 50_000, 40_000, 30_000]
    assert [m.action for m in event.recent] == ["add", "reduce", "add", "reduce", "add"]
    assert [m.delta_btc for m in event.recent] == [0.7, 0.6, 0.5, 0.4, 0.3]


def test_order_limit_and_window() -> None:
    trades: Sequence[HlTrackedTrade] = [
        _trade(1, "buy", 10.0, 0.0),
        _trade(2, "buy", 10.0, 0.0, at=20_000, index=2),
        _trade(3, "buy", 10.0, 0.0, at=20_000, index=3),
        _trade(4, "buy", 10.0, 0.0, at=30_000, index=4),
    ]
    state = _step(EMPTY, *trades)
    events = _events(state)
    keys = [(-e.ts_ms, e.id) for e in events]
    assert keys == sorted(keys)
    assert len(events) == 4
    assert _events(state, max_events=2) == events[:2]
    late = _events(state, now_ms=NOW_MS + 72 * HOUR_MS + 25_000)
    assert [e.ts_ms for e in late] == [NOW_MS + 30_000]


@pytest.mark.parametrize("tag", ["smart", None])
def test_unprofiled_whale_has_null_tag(tag: HlTag | None) -> None:
    watch = {synthetic_address(1): MoverIdentity(tag, True, None)}
    (event,) = _events(_step(EMPTY, _trade(1, "buy", 50.0, 0.0), watch=watch), watch=watch)
    assert (event.tag, event.is_whale, event.d7) == (tag, True, None)
