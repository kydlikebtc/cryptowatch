"""$1,000 成本带、原班剩仓、近 1 小时加减仓、原班登记。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from chain.calc.hl import build_cost_bands, update_cohorts
from chain.calc.hl.cost_bands import cost_bands_with_history, hide_unwatched_flows
from chain.domain import (
    HlCohortRow,
    HlPosition,
    HlPositionChange,
    HlPositionCur,
    PositionSide,
    TrackedPosition,
)
from chain.testing import NOW_MS, make_position, make_position_cur, synthetic_address
from contract import CostBand

from .support import HOUR_MS, PRICE, RULES, tracked

WIDTH = 1_000.0


def _bands(
    rows: Sequence[TrackedPosition],
    cohorts: Sequence[HlCohortRow] = (),
    changes: Sequence[HlPositionChange] = (),
) -> dict[float, CostBand]:
    bands = build_cost_bands(rows, PRICE, cohorts, changes, now_ms=NOW_MS, rules=RULES)
    return {b.lo: b for b in bands}


def _usd_m(btc: float, price: float = PRICE) -> float:
    return round(btc * price / 1e6, 3)


def _cohort(
    index: int, size: float, *, lo: float = 95_000.0, side: PositionSide = "long",
    closed: bool = False,
) -> HlCohortRow:  # fmt: skip
    closed_ms = NOW_MS - 1 if closed else None
    return HlCohortRow(lo, side, synthetic_address(index), NOW_MS - 9 * HOUR_MS, size, closed_ms)


def _change(prev: float, new: float, *, mark: float = 97_500.0, ago_ms: int = 60_000,
            index: int = 1) -> HlPositionChange:  # fmt: skip
    return HlPositionChange(
        NOW_MS - ago_ms, synthetic_address(index), "BTC", prev, new, None, None, mark, None, "poll"
    )


def test_bands_sum_both_sides_and_are_descending() -> None:
    rows = [
        tracked(1, 3.0, 95_000.0), tracked(2, -1.0, 95_999.9),
        tracked(3, 2.0, 96_000.0), tracked(4, -2.5, 99_400.0),
    ]  # fmt: skip
    built = build_cost_bands(rows, PRICE, (), (), now_ms=NOW_MS, rules=RULES)
    assert [(b.lo, b.hi, b.n) for b in built] == [
        (99_000, 100_000, 1), (96_000, 97_000, 1), (95_000, 96_000, 2),
    ]  # fmt: skip
    assert (built[2].long_usd_m, built[2].short_usd_m) == (_usd_m(3), _usd_m(1))


@pytest.mark.parametrize(
    ("long_btc", "short_btc", "entry", "state"),
    [
        (5.0, 1.0, 97_100.0, "at_price"),
        (5.0, 4.1, 95_500.0, "mixed"),  # 相差 18%
        (5.0, 4.0, 95_500.0, "long_profit_below"),  # 恰好 20% 不算混合
        (5.0, 1.0, 95_500.0, "long_profit_below"),
        (5.0, 1.0, 99_500.0, "long_trapped_above"),
        (1.0, 5.0, 95_500.0, "short_trapped_below"),
        (1.0, 5.0, 99_500.0, "short_profit_above"),
        (0.0, 5.0, 99_500.0, "short_profit_above"),
    ],
)
def test_state_by_net_side_and_position(
    long_btc: float, short_btc: float, entry: float, state: str
) -> None:
    rows = [tracked(1, -short_btc, entry)]
    rows += [tracked(2, long_btc, entry)] if long_btc else []
    (band,) = _bands(rows).values()
    assert band.state_code == state
    assert band.state_label == RULES.cost_band.labels[band.state_code]


def test_range_uses_the_band_midpoint() -> None:
    # ±15% = 82,794.25 – 112,015.75
    rows = [
        tracked(1, 1.0, 82_100.0), tracked(2, 1.0, 83_100.0),
        tracked(3, 1.0, 111_900.0), tracked(4, 1.0, 112_010.0),
    ]  # fmt: skip
    assert list(_bands(rows)) == [111_000, 83_000]


def test_max_bands_keeps_the_nearest_to_price() -> None:
    rules = RULES.model_copy(
        update={"cost_band": RULES.cost_band.model_copy(update={"max_bands": 3})}
    )
    rows = [tracked(i, 1.0, 90_500.0 + i * 1_000) for i in range(12)]
    built = build_cost_bands(rows, PRICE, (), (), now_ms=NOW_MS, rules=rules)
    assert [b.lo for b in built] == [98_000, 97_000, 96_000]


# ---------- 原班剩仓 ----------


def test_cohort_remaining_share() -> None:
    rows = [
        tracked(1, 10.0, 95_100.0),  # 没动
        tracked(2, 4.0, 95_100.0),  # 减到四成
        tracked(3, 30.0, 95_100.0),  # 加了仓，只按初始 10 计
        tracked(4, -8.0, 95_100.0),  # 已反手，登记还没来得及关：按 0 计
        tracked(6, -5.0, 95_100.0),  # 空头原班
    ]
    cohorts = [
        _cohort(1, 10.0), _cohort(2, 10.0), _cohort(3, 10.0), _cohort(4, 10.0),
        _cohort(5, 10.0, closed=True), _cohort(6, 10.0, side="short"),
    ]  # fmt: skip
    assert _bands(rows, cohorts)[95_000].cohort_remain_pct == round(29 / 60 * 100, 2)


def test_cohort_uses_current_size_wherever_the_average_moved() -> None:
    # 加仓后均价移到别的带，原班仍按登记时的带统计。
    rows = [tracked(i, 10.0, 96_500.0) for i in range(1, 6)] + [tracked(9, 1.0, 95_100.0)]
    bands = _bands(rows, [_cohort(i, 10.0) for i in range(1, 6)])
    assert bands[95_000].cohort_remain_pct == 100.0
    assert bands[96_000].cohort_remain_pct is None


def test_stale_cohort_members_are_left_out() -> None:
    rows = [tracked(i, 5.0, 95_100.0) for i in range(1, 6)]
    cohorts = [_cohort(i, 10.0) for i in range(1, 7)]  # 6 号仓位已过期、不在输入里
    assert _bands(rows, cohorts)[95_000].cohort_remain_pct == 50.0


def test_members_dropped_from_tracking_count_with_their_last_known_size() -> None:
    """减到小额后转入冷层的恰好是减得最多的人：不计他们就会显示「原班人马全在」。"""
    rows = [tracked(i, 10.0, 95_100.0) for i in range(1, 6)]
    cohorts = [_cohort(i, 10.0) for i in range(1, 11)]
    last = {synthetic_address(i): make_position(i, 0.1, 95_100.0) for i in range(6, 11)}

    def remain(known: Mapping[str, HlPosition | None], limit: float | None = 20.0) -> float | None:
        bands = cost_bands_with_history(
            rows, PRICE, cohorts, (), last_known=known, max_unknown_pct=limit, now_ms=NOW_MS,
            rules=RULES,
        )  # fmt: skip
        return {b.lo: b for b in bands}[95_000].cohort_remain_pct

    assert remain(last) == 50.5
    gone = dict.fromkeys(last)
    assert remain(gone) == 50.0  # 最后一次看到时已经没有仓位
    # 一半的初始仓位不知道现状：宁可不给，也不拿剩下的一半冒充全部
    assert remain({}) is None
    assert remain({}, None) == 100.0
    # 仍在跟踪的以现在的仓位为准
    assert remain({**last, synthetic_address(1): None}) == 50.5


def test_cohort_needs_enough_accounts() -> None:
    rows = [tracked(i, 5.0, 95_100.0) for i in range(1, 5)]
    four = [_cohort(i, 10.0) for i in range(1, 5)]
    assert _bands(rows, four)[95_000].cohort_remain_pct is None
    # 同一地址先多后空登记了两行，仍只算一户。
    both = [*four, _cohort(4, 3.0, side="short", closed=True)]
    assert _bands(rows, both)[95_000].cohort_remain_pct is None
    assert _bands(rows, [*four, _cohort(7, 5.0, closed=True)])[95_000].cohort_remain_pct == round(
        20 / 45 * 100, 2
    )


# ---------- 近 1 小时加减仓 ----------


def test_flows_only_on_the_price_band() -> None:
    rows = [tracked(1, 5.0, 97_100.0), tracked(2, 5.0, 95_100.0)]
    changes = [
        _change(0.0, 4.0, mark=97_000.0),
        _change(10.0, 7.0, mark=97_200.0),
        _change(-2.0, 3.0, mark=97_999.0),  # 反手：减 2、加 3
        _change(-1.0, -1.5, mark=97_500.0),
        _change(0.0, 9.0, mark=96_999.9),  # 观测时价格不在该带
        _change(0.0, 9.0, mark=98_000.0),
    ]
    bands = _bands(rows, (), changes)
    add = 4 * 97_000 + 3 * 97_999 + 0.5 * 97_500
    sub = 3 * 97_200 + 2 * 97_999
    assert bands[97_000].add_1h_usd_m == round(add / 1e6, 3)
    assert bands[97_000].sub_1h_usd_m == round(sub / 1e6, 3)
    assert (bands[95_000].add_1h_usd_m, bands[95_000].sub_1h_usd_m) == (None, None)


def test_flow_window_is_bounded_on_both_ends() -> None:
    changes = [
        _change(0.0, 1.0, ago_ms=HOUR_MS + 1),
        _change(0.0, 2.0, ago_ms=HOUR_MS),
        _change(0.0, 4.0, ago_ms=0),
        _change(0.0, 8.0, ago_ms=-1),  # 晚于本轮时刻的一律不看
    ]
    band = _bands([tracked(1, 5.0, 97_100.0)], (), changes)[97_000]
    assert band.add_1h_usd_m == _usd_m(6, 97_500)
    assert band.sub_1h_usd_m == 0


@pytest.mark.parametrize(
    ("watched_since_ms", "shown"),
    [
        (NOW_MS - 9 * HOUR_MS, True),
        (NOW_MS - HOUR_MS, True),
        (NOW_MS - HOUR_MS + 1, False),  # 窗口最开头有 1 毫秒没人看着
        (NOW_MS, False),
        (None, False),
    ],
)
def test_flows_need_the_whole_window_watched(watched_since_ms: int | None, shown: bool) -> None:
    """停机或休眠期间的变化都是恢复后才查到的，算进「近 1 小时」会把几小时的量记成一小时。"""
    rows = [tracked(1, 5.0, 97_100.0), tracked(2, 5.0, 95_100.0)]
    changes = [_change(0.0, 4.0), _change(10.0, 7.0)]
    bands = tuple(_bands(rows, (), changes).values())
    seen = hide_unwatched_flows(bands, watched_since_ms, now_ms=NOW_MS, rules=RULES)
    if shown:
        assert seen == bands
        return
    assert [(b.add_1h_usd_m, b.sub_1h_usd_m) for b in seen] == [(None, None)] * 2
    # 只动这两项：其余字段逐值不变。
    without = {"add_1h_usd_m", "sub_1h_usd_m"}
    assert [b.model_dump(exclude=without) for b in seen] == [
        b.model_dump(exclude=without) for b in bands
    ]


# ---------- 原班登记 ----------


def _cur(size: float, entry: float = 95_400.0) -> HlPositionCur:
    position = None if size == 0 else make_position(1, size, entry)
    return make_position_cur(1, position)


def test_first_sight_registers_the_current_average_band() -> None:
    assert update_cohorts(None, _cur(-6.0), WIDTH) == (
        HlCohortRow(95_000.0, "short", synthetic_address(1), NOW_MS, 6.0),
    )


def test_flat_closes_the_open_row() -> None:
    row = _cohort(1, 6.0)
    (closed,) = update_cohorts(row, _cur(0.0), WIDTH)
    assert closed.closed_ms == NOW_MS
    assert (closed.first_ms, closed.first_size_base) == (row.first_ms, 6.0)


def test_flip_closes_the_old_row_and_registers_a_new_one() -> None:
    closed, opened = update_cohorts(_cohort(1, 6.0), _cur(-2.0, 97_300.0), WIDTH)
    assert (closed.side, closed.closed_ms) == ("long", NOW_MS)
    assert opened == HlCohortRow(97_000.0, "short", synthetic_address(1), NOW_MS, 2.0)


@pytest.mark.parametrize("size", [1.0, 6.0, 60.0])
def test_same_side_changes_write_nothing(size: float) -> None:
    assert update_cohorts(_cohort(1, 6.0), _cur(size, 96_900.0), WIDTH) == ()


def test_no_position_and_no_row_writes_nothing() -> None:
    assert update_cohorts(None, _cur(0.0), WIDTH) == ()
