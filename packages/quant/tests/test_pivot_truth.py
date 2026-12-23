"""疑似拐点的真值：三种决出情形、边界、两个基准率、截断重算（规格 6.1）。"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from quant.pivots.truth import (
    ConfirmedPivot,
    Decision,
    PivotRow,
    base_rates,
    counted_rows,
    decide,
    is_new_extreme,
)
from quant.series import Bar

from .pivot_world import H4, candle, condition_values

END = 1_000 * H4


def _bars(highs: list[float]) -> tuple[Bar, ...]:
    """最高价按给定数列，第一根开盘在 0；最低价是它的镜像。"""
    return tuple(
        candle(len(highs) - i, high=h, low=200.0 - h, end_ms=len(highs) * H4)
        for i, h in enumerate(highs)
    )


def _row(index: int, kind: str = "high") -> PivotRow:
    return PivotRow(index * H4, kind, condition_values(), None, None)  # type: ignore[arg-type]


def _pivot(index: int, confirmed_bar: int, kind: str = "high") -> ConfirmedPivot:
    """极值在第 index 根、由第 confirmed_bar 根收盘确认。"""
    return ConfirmedPivot(kind, 0.0, index * H4, (confirmed_bar + 1) * H4)  # type: ignore[arg-type]


HILL = [101.0, 102.0, 105.0, 104.0, 103.0, 102.0, 101.5, 106.0, 107.0]


@pytest.mark.parametrize("kind", ["high", "low"])
def test_new_extreme(kind: str) -> None:
    bars = _bars([101.0] * 11 + [102.0])
    assert is_new_extreme(bars, kind, 12) is True  # type: ignore[arg-type]
    assert is_new_extreme(_bars([101.0] * 12), kind, 12) is False  # type: ignore[arg-type]
    assert is_new_extreme(bars[1:], kind, 12) is None  # type: ignore[arg-type]
    gap = (*bars[:4], *bars[5:])
    assert is_new_extreme(gap, kind, 12) is None  # type: ignore[arg-type]
    # 更早的高点不在窗口里
    assert is_new_extreme(_bars([500.0, *[101.0] * 11, 102.0]), kind, 12) is True  # type: ignore[arg-type]


def test_new_extreme_edge_inputs() -> None:
    assert is_new_extreme((), "high", 12) is None
    with pytest.raises(ValueError, match="lookback"):
        is_new_extreme(_bars([1.0, 2.0]), "high", 1)


@pytest.mark.parametrize("kind", ["high", "low"])
@pytest.mark.parametrize("extreme", [1, 2, 3])
def test_hit_when_a_pivot_lands_within_reach(kind: str, extreme: int) -> None:
    got = decide(_row(2, kind), _bars(HILL[:7]), [_pivot(extreme, 5, kind)], reach=1)
    assert got == Decision(True, 6 * H4)


@pytest.mark.parametrize("pivot", [_pivot(0, 5), _pivot(4, 5), _pivot(2, 5, "low")])
def test_other_pivots_do_not_count(pivot: ConfirmedPivot) -> None:
    assert decide(_row(2), _bars(HILL[:7]), [pivot], reach=1) == Decision(None, None)


@pytest.mark.parametrize("kind", ["high", "low"])
def test_miss_when_price_breaks_the_window_first(kind: str) -> None:
    got = decide(_row(2, kind), _bars(HILL), [], reach=1)
    assert got == Decision(False, 8 * H4), "第 7 根越过 105，收盘在第 8 格"


def test_next_bar_extends_the_window_instead_of_breaking_it() -> None:
    # b 的下一根更高：窗口最高价随之抬高，不算越过；拐点落在 b+1 仍是命中。
    bars = _bars([101.0, 102.0, 105.0, 106.0, 105.5, 103.0])
    assert decide(_row(2), bars, [], reach=1) == Decision(None, None)
    assert decide(_row(2), bars, [_pivot(3, 5)], reach=1) == Decision(True, 6 * H4)
    assert decide(_row(2), bars, [], reach=0) == Decision(False, 4 * H4)


def test_touching_the_high_is_not_a_break() -> None:
    assert decide(_row(2), _bars([101, 102, 105, 104, 105, 105]), [], reach=1).is_pivot is None


def test_the_earlier_event_wins() -> None:
    hit_first = decide(_row(2), _bars(HILL), [_pivot(2, 5)], reach=1)
    assert hit_first == Decision(True, 6 * H4)
    miss_first = decide(_row(2), _bars(HILL), [_pivot(2, 8)], reach=1)
    assert miss_first == Decision(False, 8 * H4)


def test_undecided_until_the_window_has_closed() -> None:
    assert decide(_row(2), _bars(HILL[:3]), [], reach=1) == Decision(None, None)
    assert decide(_row(2), (), [], reach=1) == Decision(None, None)
    assert decide(_row(2), _bars(HILL)[7:], [], reach=1).is_pivot is None, "窗口里一根都没有"


def test_pivots_confirmed_after_the_last_bar_are_ignored() -> None:
    assert decide(_row(2), _bars(HILL[:5]), [_pivot(2, 5)], reach=1) == Decision(None, None)


def test_a_decided_row_keeps_its_verdict() -> None:
    done = replace(_row(2), is_pivot=False, decided_ms=5 * H4)
    assert decide(done, _bars(HILL), [_pivot(2, 5)], reach=1) == Decision(False, 5 * H4)


def test_base_rates_use_different_denominators() -> None:
    bars = _bars(HILL)
    rows = [
        replace(_row(2), is_pivot=True, decided_ms=6 * H4),
        replace(_row(7), is_pivot=False, decided_ms=9 * H4),
        replace(_row(8), is_pivot=None, decided_ms=None),
        replace(_row(1, "low"), is_pivot=True, decided_ms=6 * H4),
    ]
    pivots = [_pivot(2, 5), _pivot(5, 7, "low")]
    got = base_rates(rows, bars, pivots, "high", from_ms=0, as_of_ms=9 * H4, reach=1)
    assert got.all_bars == pytest.approx(3 / 9)
    assert got.n_bars == 9
    assert (got.rows, got.n_rows) == (0.5, 2)
    # 只看确认前：既没有命中，也没有已决的行。
    early = base_rates(rows, bars, pivots, "high", from_ms=0, as_of_ms=5 * H4, reach=1)
    assert (early.all_bars, early.n_bars, early.rows, early.n_rows) == (0.0, 5, None, 0)
    # 窗口左开：第一根收盘恰好在 from_ms 上不算。
    late = base_rates(rows, bars, pivots, "high", from_ms=6 * H4, as_of_ms=9 * H4, reach=1)
    assert (late.n_bars, late.all_bars, late.n_rows) == (3, 0.0, 1)
    empty = base_rates([], (), [], "low", from_ms=0, as_of_ms=9 * H4, reach=1)
    assert (empty.all_bars, empty.rows, empty.n_bars, empty.n_rows) == (None, None, 0, 0)


@pytest.mark.parametrize("confirmed_bar", [1, 2])
def test_a_pivot_confirmed_by_the_bars_own_close_is_flagged(confirmed_bar: int) -> None:
    """样本条收盘时拐点已经确认：结论当场可见，不是「之后出现的拐点」。"""
    found = decide(_row(2), _bars(HILL[:7]), [_pivot(1, confirmed_bar)], reach=1)
    row = replace(_row(2), is_pivot=found.is_pivot, decided_ms=found.decided_ms)
    assert row.confirmed_on_close is True
    later = decide(_row(2), _bars(HILL[:7]), [_pivot(1, 3)], reach=1)
    assert replace(_row(2), decided_ms=later.decided_ms).confirmed_on_close is False
    assert _row(2).confirmed_on_close is False, "未决的行不算"


def test_counted_rows_leave_out_same_bar_confirmations() -> None:
    known = replace(_row(2), is_pivot=True, decided_ms=3 * H4)
    hit = replace(_row(3), is_pivot=True, decided_ms=6 * H4)
    rows = [known, hit, _row(4), replace(_row(3, "low"), is_pivot=True, decided_ms=6 * H4)]
    assert counted_rows(rows, "high", as_of_ms=9 * H4) == (hit,)
    assert counted_rows(rows, "high", as_of_ms=5 * H4) == ()
    assert counted_rows(rows, "high", as_of_ms=9 * H4, from_ms=6 * H4) == (), "窗口左开"


def test_base_rates_leave_out_bars_whose_pivot_is_already_confirmed() -> None:
    """极值在第 2 根、由第 2 根自己的收盘确认：第 2、3 根收盘时都已经知道了，只有第 1 根算命中。"""
    rows = [
        replace(_row(2), is_pivot=True, decided_ms=3 * H4),
        replace(_row(7), is_pivot=False, decided_ms=9 * H4),
    ]
    got = base_rates(rows, _bars(HILL), [_pivot(2, 2)], "high", from_ms=0, as_of_ms=9 * H4, reach=1)
    assert got.all_bars == pytest.approx(1 / 7)
    assert got.n_bars == 7
    assert (got.rows, got.n_rows) == (0.0, 1)


def _toy_zigzag(bars: tuple[Bar, ...], need: float) -> list[ConfirmedPivot]:
    """测试专用的简单 ZigZag：收盘价自极值回撤 `need` 即确认。"""
    out: list[ConfirmedPivot] = []
    leg, ext, ext_ms = 1, bars[0].high, bars[0].open_ms
    for b in bars[1:]:
        price = b.high if leg == 1 else b.low
        if (price - ext) * leg > 0:
            ext, ext_ms = price, b.open_ms
        elif (ext - b.close) * leg >= need:
            out.append(ConfirmedPivot("high" if leg == 1 else "low", ext, ext_ms, b.close_ms))
            leg, ext, ext_ms = -leg, (b.low if leg == 1 else b.high), b.open_ms
    return out


def test_truncated_history_gives_the_same_statistics() -> None:
    """逐根推进时每一刻的判定，与拿全部数据事后重算、再筛 `decided_ms ≤ T` 的结果相同。"""
    rng = random.Random(7)  # noqa: S311 - 只为造数
    price, bars = 100.0, []
    for i in range(400):
        price += rng.gauss(0, 1)
        high, low = price + rng.random(), price - rng.random()
        bars.append(candle(400 - i, open_=price, close=price, high=high, low=low, end_ms=400 * H4))
    series = tuple(bars)
    pivots = _toy_zigzag(series, 3.0)
    assert len(pivots) > 20

    rows = [_row(i, kind) for kind in ("high", "low") for i in range(12, 400)
            if is_new_extreme(series[: i + 1], kind, 12)]  # fmt: skip
    full = [decide(r, series, pivots, reach=1) for r in rows]
    assert {d.is_pivot for d in full} >= {True, False}
    for cut in (60, 173, 311, 400):
        t_ms = cut * H4
        seen = series[:cut]
        known = [p for p in pivots if p.confirmed_ms <= t_ms]
        for row, final in zip(rows, full, strict=True):
            if row.bar_ms + H4 > t_ms:
                continue
            now = decide(row, seen, known, reach=1)
            later = final.decided_ms is not None and final.decided_ms <= t_ms
            assert now == (final if later else Decision(None, None))
        decided = [replace(r, is_pivot=d.is_pivot, decided_ms=d.decided_ms)
                   for r, d in zip(rows, full, strict=True)]  # fmt: skip
        assert base_rates(decided, series, pivots, "high", from_ms=0, as_of_ms=t_ms, reach=1) == (
            base_rates([r for r in decided if (r.decided_ms or END) <= t_ms], seen, known, "high",
                       from_ms=0, as_of_ms=t_ms, reach=1)
        )  # fmt: skip
