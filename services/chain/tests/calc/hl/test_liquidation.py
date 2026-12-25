"""被追踪大户的强平：疑似 → 确认 / 排除 → 对外事件。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from chain.calc.hl import confirm_liquidation, detect_suspect, to_liq_event
from chain.calc.hl.liquidation import liquidation_fills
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
    [
        (20.0, 20.0),
        (32.0, 8.0),  # 大仓位的第一步：只平 20%
        (32.39, 7.61),
        (32.41, None),  # 少了 18.975%，不到门槛
        (-5.0, 40.0),
        (40.0, None),
        (55.0, None),
    ],
)
def test_a_fifth_of_the_position_gone_is_enough(cur_size: float, reduced: float | None) -> None:
    suspect = _detect(cur_size=cur_size)
    assert (None if suspect is None else suspect.row.size_base) == pytest.approx(reduced)


@dataclasses.dataclass(frozen=True, slots=True)
class _Step:
    """2026-12-24 的一次真实 20% 分步强平：两次查询到的仓位、强平价、期间的标记价、强平成交。"""

    prev_size: float
    new_size: float
    liq_price: float
    price_lo: float
    price_hi: float
    filled: float
    avg_price: float


_REAL_STEPS = (
    _Step(-62.92786, -50.34229, 49_373.5, 49_245.0, 49_313.0, 12.58557, 49_254.27),
    _Step(-62.79133, -50.23307, 49_519.5, 49_385.0, 49_469.0, 12.55826, 49_448.76),
    _Step(-132.56579, -106.05264, 49_891.2, 49_800.0, 49_850.0, 26.51315, 49_861.03),
    _Step(-106.05264, -84.84212, 49_891.2, 49_802.0, 49_942.0, 21.21052, 49_942.62),
)
"""前三条里第一、三条查询之前的强平价库里没有，用分步之后的代替：强平之后它只会离现价更远，更难满足。"""


@pytest.mark.parametrize("step", _REAL_STEPS, ids=lambda s: f"{-s.prev_size:g}")
def test_real_first_steps_become_suspects_and_are_confirmed(step: _Step) -> None:
    """数量按最小下单单位向下取整，四次都略小于 20%：门槛写 20 仍会全部漏掉。"""
    exact = (abs(step.prev_size) - abs(step.new_size)) / abs(step.prev_size) * 100
    assert 19.9999 < exact < 20
    suspect = _detect(
        step.prev_size, step.new_size, liq=step.liq_price, lo=step.price_lo, hi=step.price_hi
    )
    assert suspect is not None
    assert suspect.row.side == "short"
    assert suspect.row.size_base == pytest.approx(step.filled)
    fill = _fill(1, step.filled, step.avg_price, -99_418.0, dir="Close Short")
    row = confirm_liquidation(suspect, [fill])
    assert (row.status, row.size_base) == ("confirmed", step.filled)
    assert row.ntl_usd == pytest.approx(step.filled * step.avg_price)


@pytest.mark.parametrize("lots", range(1_234_567, 1_234_577))
def test_every_lot_rounded_fifth_is_a_suspect(lots: int) -> None:
    """仓位不是 5 个最小单位的整数倍时，20% 要向下取整；余数取遍都不能漏。"""
    prev, new = lots / 1e5, (lots - lots // 5) / 1e5
    assert _detect(prev * 5, new * 5) is not None


def test_the_same_drop_on_the_users_own_order_is_rejected() -> None:
    """降低门槛只多查几次成交；主动减仓 20% 没有强平标记，仍然排除。"""
    suspect = _detect(cur_size=32.0)
    assert suspect is not None
    own = _fill(1, 8.0, 94_100.0, -23_200.0, liq_user=None, liq_method=None)
    assert confirm_liquidation(suspect, [own]).status == "rejected"


def test_steps_seen_in_separate_rounds_are_separate_events() -> None:
    """先 20%、再全平：各自一条、各算各的成交，合计等于两步之和。"""
    whole = [
        _fill(1, 8.0, 94_000.0, -24_000.0, ts_ms=NOW_MS - GAP_MS - 10 * SECOND_MS),
        _fill(2, 32.0, 93_500.0, -112_000.0, ts_ms=NOW_MS - 10 * SECOND_MS),
    ]
    sizes, edges = (40.0, 32.0, 0.0), (NOW_MS - 2 * GAP_MS, NOW_MS - GAP_MS, NOW_MS)
    rows = []
    for i in (0, 1):
        suspect = detect_suspect(
            _cur(sizes[i], ts_ms=edges[i]), _cur(sizes[i + 1], ts_ms=edges[i + 1]),
            price_lo=93_400.0, price_hi=94_200.0, rules=RULES,
        )  # fmt: skip
        assert suspect is not None
        rows.append(confirm_liquidation(suspect, whole))
    assert [(r.status, r.size_base) for r in rows] == [("confirmed", 8.0), ("confirmed", 32.0)]
    assert len({to_liq_event(r).id for r in rows}) == 2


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


def test_only_marked_fills_inside_the_window_are_liquidation_fills() -> None:
    suspect = _detect()
    assert suspect is not None
    late = _fill(2, 10.0, 93_600.0, -1.0, ts_ms=suspect.to_ms)
    early = _fill(1, 10.0, 94_000.0, -1.0, ts_ms=suspect.from_ms)
    others = (
        _fill(3, 1.0, 94_000.0, -1.0, liq_user=None),
        _fill(4, 1.0, 94_000.0, -1.0, ts_ms=suspect.from_ms - 1),
        _fill(5, 1.0, 94_000.0, -1.0, ts_ms=suspect.to_ms + 1),
    )
    assert liquidation_fills(suspect, (late, *others, early)) == (early, late)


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
