"""被追踪大户的强平：疑似 → 确认 / 排除 → 对外事件。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from chain.calc.hl import confirm_liquidation, detect_suspect, to_liq_event
from chain.calc.hl.types import LiqSuspect
from chain.domain import HlFill, HlLiqEventRow, HlPositionCur
from chain.testing import (
    NOW_MS,
    assert_no_full_address,
    make_fill,
    make_position,
    make_position_cur,
    synthetic_address,
)

from .support import RULES, SECOND_MS, logged

LIQ = 94_000.0
GAP_MS = 120 * SECOND_MS
ME = synthetic_address(1)


def _cur(
    size: float, *, liq: float | None = LIQ, ts_ms: int = NOW_MS, value: float = 400_000.0
) -> HlPositionCur:
    position = None if size == 0 else make_position(1, size, 97_000.0, liq_price=liq, ts_ms=ts_ms)
    return make_position_cur(1, position, ts_ms=ts_ms, account_value_usd=value)


def _detect(
    prev_size: float = 40.0,
    cur_size: float = 0.0,
    *,
    liq: float | None = LIQ,
    lo: float = 93_900.0,
    hi: float = 96_500.0,
) -> LiqSuspect | None:
    return detect_suspect(
        _cur(prev_size, liq=liq, ts_ms=NOW_MS - GAP_MS),
        _cur(cur_size, value=1_000.0),
        price_lo=lo,
        price_hi=hi,
        rules=RULES,
    )


def test_suspect_carries_estimates_and_the_query_window(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    suspect = _detect()
    assert suspect == LiqSuspect(
        row=HlLiqEventRow(
            NOW_MS, ME, "BTC", "long", 40.0, LIQ, 40 * LIQ, "suspected",
            prev_account_value_usd=400_000.0,
        ),
        from_ms=NOW_MS - GAP_MS,
        to_ms=NOW_MS,
    )  # fmt: skip
    (ctx,) = logged(caplog, "hl_liq_suspected")
    assert (ctx["prev_size"], ctx["new_size"], ctx["liq_price"]) == (40.0, 0.0, LIQ)


@pytest.mark.parametrize(
    ("cur_size", "reduced"),
    [(20.0, 20.0), (20.1, None), (-5.0, 40.0), (40.0, None), (55.0, None)],
)
def test_needs_at_least_half_the_position_gone(cur_size: float, reduced: float | None) -> None:
    suspect = _detect(cur_size=cur_size)
    assert (None if suspect is None else suspect.row.size_base) == reduced


def test_short_side() -> None:
    suspect = _detect(-40.0, 0.0, liq=101_000.0, lo=98_000.0, hi=100_900.0)
    assert suspect is not None
    assert (suspect.row.side, suspect.row.price) == ("short", 101_000.0)


@pytest.mark.parametrize(
    ("lo", "hi", "hit"),
    [
        (94_949.4, 96_000.0, True),  # 94,949.4 × 0.99 = 93,999.9
        (94_950.0, 96_000.0, False),
        (92_000.0, 93_070.0, True),  # 93,070 × 1.01 = 94,000.7
        (92_000.0, 93_069.0, False),
    ],
)
def test_liq_price_must_fall_in_the_widened_range(lo: float, hi: float, hit: bool) -> None:
    assert (_detect(lo=lo, hi=hi) is not None) == hit


def test_notional_threshold_uses_the_liq_price() -> None:
    size = 500_000 / LIQ
    assert _detect(size + 1e-6) is not None
    assert _detect(size - 1e-6) is None


def test_missing_history_or_liq_price_is_never_a_suspect() -> None:
    assert _detect(liq=None) is None
    assert _detect(prev_size=0.0) is None
    first = detect_suspect(None, _cur(0.0), price_lo=1.0, price_hi=1e6, rules=RULES)
    assert first is None


# ---------- 确认 ----------


def _fill(tid: int, size: float, price: float, pnl: float, **overrides: Any) -> HlFill:
    fields: dict[str, Any] = {
        "price": price, "dir": "Close Long", "liq_user": ME, "liq_method": "market",
        "ts_ms": NOW_MS - 30 * SECOND_MS, **overrides,
    }  # fmt: skip
    return make_fill(1, tid, "sell", size, 40.0, closed_pnl_usd=pnl, **fields)


def _confirm(*fills: HlFill) -> HlLiqEventRow:
    suspect = _detect()
    assert suspect is not None
    return confirm_liquidation(suspect, fills)


def test_confirmed_totals_come_from_the_liquidation_fills(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    row = _confirm(_fill(1, 10.0, 94_000.0, -30_000.0), _fill(2, 30.0, 93_600.0, -102_000.0))
    assert row.status == "confirmed"
    assert (row.ts_ms, row.address, row.side) == (NOW_MS, ME, "long")
    assert row.size_base == 40.0
    assert row.price == pytest.approx(93_700.0)
    assert row.ntl_usd == pytest.approx(40 * 93_700.0)
    assert (row.method, row.closed_pnl_usd) == ("market", -132_000.0)
    assert row.prev_account_value_usd == 400_000.0
    (ctx,) = logged(caplog, "hl_liq_confirmed")
    assert ctx["fills_n"] == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"liq_user": None, "liq_method": None},  # 普通平仓：方向字段一模一样
        {"liq_user": synthetic_address(2)},  # 自己是别人强平的对手方
        {"symbol": "ETH"},
        {"ts_ms": NOW_MS - GAP_MS - 1},
        {"ts_ms": NOW_MS + 1},
    ],
)
def test_anything_else_is_a_voluntary_close(
    overrides: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    row = _confirm(_fill(1, 40.0, 94_100.0, -116_000.0, **overrides))
    assert row.status == "rejected"
    assert (row.size_base, row.price, row.ts_ms) == (40.0, LIQ, NOW_MS)
    assert (row.method, row.closed_pnl_usd) == (None, None)
    (ctx,) = logged(caplog, "hl_liq_rejected")
    assert ctx["fills_n"] == 1


def test_only_the_marked_fills_are_counted_and_method_is_the_first_one() -> None:
    row = _confirm(
        _fill(9, 8.0, 93_000.0, -32_000.0, liq_method="backstop", ts_ms=NOW_MS),
        _fill(1, 20.0, 95_000.0, -40_000.0, liq_user=None, liq_method=None),
        _fill(2, 12.0, 94_000.0, -36_000.0, ts_ms=NOW_MS - GAP_MS),
    )
    assert (row.size_base, row.method, row.closed_pnl_usd) == (20.0, "market", -68_000.0)
    assert row.price == pytest.approx((8 * 93_000 + 12 * 94_000) / 20)


def test_no_fills_is_rejected() -> None:
    assert _confirm().status == "rejected"


# ---------- 对外 ----------

CONFIRMED = HlLiqEventRow(
    NOW_MS, ME, "BTC", "long", 40.0, 93_700.0, 3_748_000.0, "confirmed", "market", -132_000.0,
    400_000.0,
)  # fmt: skip


def test_public_event_is_masked_and_has_damage() -> None:
    event = to_liq_event(CONFIRMED)
    assert event.id == f"{event.addr_id}:{NOW_MS}"
    assert event.addr_short == f"{ME[:6]}…{ME[-4:]}"
    assert (event.size_btc, event.price, event.ntl_usd_m) == (40.0, 93_700.0, 3.748)
    assert (event.side, event.method, event.closed_pnl_usd) == ("long", "market", -132_000.0)
    assert event.damage_pct == 33.0
    assert_no_full_address(event)


@pytest.mark.parametrize(
    ("overrides", "shown_value"),
    [
        ({"closed_pnl_usd": None}, 400_000.0),
        ({"prev_account_value_usd": None}, None),
        ({"prev_account_value_usd": 0.0}, 0.0),
        ({"prev_account_value_usd": -5.0}, None),  # 契约不许负值，也没有意义
    ],
)
def test_damage_is_null_when_it_cannot_be_computed(
    overrides: dict[str, Any], shown_value: float | None
) -> None:
    event = to_liq_event(dataclasses.replace(CONFIRMED, **overrides))
    assert event.damage_pct is None
    assert event.prev_account_value_usd == shown_value


@pytest.mark.parametrize("status", ["suspected", "rejected"])
def test_only_confirmed_rows_can_be_published(status: Any) -> None:
    with pytest.raises(ValueError, match="confirmed"):
        to_liq_event(dataclasses.replace(CONFIRMED, status=status))
