"""前向收益标签：口径手算对照、取条边界、覆盖率、空头取号、截断不变。"""

from __future__ import annotations

import math
from typing import Any

import pytest

from quant.labels import DirectedReturn, Label, directed, forward_label
from quant.series import HOUR_MS, MINUTE_MS, Bar

from .fakes import make_bar
from .label_bars import Q_MS, T, bar15, flat_bars, path_bars, without


def _label(bars: tuple[Bar, ...], t_ms: int = T, window_h: int = 1, **kw: Any) -> Label:
    out = forward_label(bars, t_ms, window_h, min_coverage=kw.pop("min_coverage", 0.9), **kw)
    assert isinstance(out, Label), out
    return out


def test_hand_computed_one_hour_label() -> None:
    bars = (
        bar15(T, 200, 204, 199, 202),
        bar15(T + Q_MS, 202, 210, 201, 208),
        bar15(T + 2 * Q_MS, 208, 209, 190, 194),
        bar15(T + 3 * Q_MS, 194, 206, 193, 205),
    )
    label = _label(bars)
    assert (label.t_ms, label.window_h, label.entry_px) == (T, 1, 200)
    assert (label.used, label.expected) == (4, 4)
    assert label.ret_pct == pytest.approx(2.5)  # 205 ÷ 200 − 1
    assert label.mfe_pct == pytest.approx(5.0)  # 210 ÷ 200 − 1
    assert label.mae_pct == pytest.approx(-5.0)  # 190 ÷ 200 − 1


def test_given_entry_price_replaces_the_first_open() -> None:
    label = _label(flat_bars(T, 4, 100.0), entry_px=80.0)
    assert label.entry_px == 80
    assert label.ret_pct == pytest.approx(25)
    assert label.mae_pct == pytest.approx(25), "窗口里从没跌回入场价时最大不利幅度可以为正"


def test_bar_containing_the_trigger_is_never_used() -> None:
    """触发在 08:07：08:00 那根混有触发前的价格，不用；窗口末那根 09:00–09:15 超出也不用。"""
    trigger = T + 7 * MINUTE_MS
    before = bar15(T, 100, 9_999, 1, 100)
    inside = flat_bars(T + Q_MS, 3)
    after = bar15(T + HOUR_MS, 100, 9_999, 1, 100)
    label = _label((before, *inside, after), trigger)
    assert (label.used, label.expected) == (3, 3)
    assert (label.ret_pct, label.mfe_pct, label.mae_pct) == (0, 0, 0)


def test_window_edges_on_the_quarter_hour() -> None:
    bars = (
        bar15(T - Q_MS, 100, 9_999, 1, 100),  # 收盘恰好在 t，开在 t 之前：不用
        *flat_bars(T, 4),
        bar15(T + HOUR_MS, 100, 9_999, 1, 100),  # 开盘恰好在 t + 1h：不用
    )
    label = _label(bars)
    assert (label.used, label.expected, label.mfe_pct, label.mae_pct) == (4, 4, 0, 0)


@pytest.mark.parametrize(("window_h", "expected"), [(1, 4), (4, 16), (24, 96), (72, 288)])
@pytest.mark.parametrize(("offset_ms", "lost"), [(0, 0), (1, 1), (Q_MS - 1, 1)])
def test_expected_count(window_h: int, expected: int, offset_ms: int, lost: int) -> None:
    label = _label(flat_bars(T, 400), T + offset_ms, window_h)
    assert label.used == label.expected == expected - lost


def test_coverage_threshold() -> None:
    bars = flat_bars(T, 96)
    # 87 ÷ 96 = 90.6% 够；86 ÷ 96 = 89.6% 不够。
    assert _label(without(bars, *range(10, 19)), window_h=24).used == 87
    missing_ten = without(bars, *range(10, 20))
    assert forward_label(missing_ten, T, 24, min_coverage=0.9) == "low_coverage"
    assert _label(missing_ten, window_h=24, min_coverage=0.89).used == 86


def test_missing_last_bar_gives_no_label() -> None:
    bars = without(flat_bars(T, 96), 95)
    assert forward_label(bars, T, 24, min_coverage=0.9) == "missing_last"
    # 一根都不许缺的短窗口：先报覆盖率不足。
    assert forward_label(flat_bars(T, 3), T, 1, min_coverage=0.9) == "low_coverage"


@pytest.mark.parametrize("bars", [(), flat_bars(T - 10 * Q_MS, 10), flat_bars(T + HOUR_MS, 10)])
def test_empty_window(bars: tuple[Bar, ...]) -> None:
    assert forward_label(bars, T, 1, min_coverage=0.9) == "no_entry"


def test_gap_at_the_start_enters_at_the_first_available_open() -> None:
    bars = without(path_bars(T, [101 + i for i in range(96)]), 0, 1)
    assert _label(bars, window_h=24).entry_px == 102


def test_future_and_past_bars_do_not_matter() -> None:
    """截断到 t + 窗口重算逐值相同；窗口之外再极端的数据也没有影响。"""
    closes = [100 + 3 * math.sin(i / 5) for i in range(96)]
    window = path_bars(T, closes)
    wild_before = path_bars(T - 50 * Q_MS, [1e9 if i % 2 else 1e-3 for i in range(50)])
    wild_after = path_bars(T + 96 * Q_MS, [1e9 if i % 2 else 1e-3 for i in range(50)])
    assert _label((*wild_before, *window, *wild_after), window_h=24) == _label(window, window_h=24)


def test_input_is_checked() -> None:
    bars = flat_bars(T, 4)
    with pytest.raises(ValueError, match="window_h"):
        forward_label(bars, T, 0, min_coverage=0.9)
    with pytest.raises(ValueError, match="min_coverage"):
        forward_label(bars, T, 1, min_coverage=90)
    for price in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match="入场价"):
            forward_label(bars, T, 1, min_coverage=0.9, entry_px=price)
    with pytest.raises(ValueError, match="升序"):
        forward_label((bars[0], bars[1], bars[1], bars[2], bars[3]), T, 1, min_coverage=0.9)
    hourly = tuple(make_bar(T + i * HOUR_MS, 100.0) for i in range(24))
    with pytest.raises(ValueError, match="15m"):
        forward_label(hourly, T, 24, min_coverage=0.0)


def test_direction_flips_signs_and_swaps_extremes() -> None:
    label = Label(T, 4, 100.0, ret_pct=2.0, mfe_pct=5.0, mae_pct=-3.0, used=16, expected=16)
    assert directed(label, 1) == DirectedReturn(2.0, 5.0, -3.0)
    # 做空：涨 2% 是亏；最低 −3% 才是最大有利，最高 +5% 是最大不利。
    assert directed(label, -1) == DirectedReturn(-2.0, 3.0, -5.0)


def test_short_view_equals_the_mirrored_price_path() -> None:
    """独立核对取号：把每个涨跌幅取反造出镜像走势，镜像的做多结果就是原走势的做空结果。"""
    moves = [0.4, -1.2, 2.0, 0.7]
    original = _label(path_bars(T, [100 + m for m in moves]))
    mirrored = _label(path_bars(T, [100 - m for m in moves]))
    short, mirror = directed(original, -1), directed(mirrored, 1)
    assert (short.ret_pct, short.mfe_pct, short.mae_pct) == pytest.approx(
        (mirror.ret_pct, mirror.mfe_pct, mirror.mae_pct)
    )


def test_flat_result_has_no_negative_zero() -> None:
    flat = directed(_label(flat_bars(T, 4)), -1)
    assert [math.copysign(1, v) for v in (flat.ret_pct, flat.mfe_pct, flat.mae_pct)] == [1, 1, 1]


def test_undirected_events_cannot_be_given_a_direction() -> None:
    label = _label(flat_bars(T, 4))
    with pytest.raises(ValueError, match="方向"):
        directed(label, 0)  # type: ignore[arg-type]
