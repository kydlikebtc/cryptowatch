"""规则共用的时间窗口工具：最近一个已收盘窗口、同时段窗口。"""

from __future__ import annotations

from market.domain_p2 import BarAgg
from market.sentinel.rules._windows import same_slot_windows, trailing_window

from .factories import DAY, MIN, T0, H, bar

M15 = 15 * MIN


def _bars(count: int, end_open: int = T0 - M15) -> list[BarAgg]:
    return [bar("15m", end_open - i * M15) for i in reversed(range(count))]


def test_trailing_window_is_the_last_closed_bar() -> None:
    bars = _bars(8)
    window = trailing_window(bars, M15, T0)
    assert window is not None
    assert [b.open_ms for b in window] == [T0 - M15]
    two = trailing_window(bars, 2 * M15, T0 + MIN)
    assert two is not None
    assert [b.open_ms for b in two] == [T0 - 2 * M15, T0 - M15]


def test_trailing_window_rejects_bad_lengths_and_empty_series() -> None:
    bars = _bars(8)
    assert trailing_window([], M15, T0) is None
    assert trailing_window(bars, 20 * MIN, T0) is None  # 不是 15 分钟的整数倍
    assert trailing_window(bars, 0, T0) is None
    assert trailing_window(bars, 10 * MIN, T0) is None


def test_trailing_window_freshness() -> None:
    bars = _bars(8)
    assert trailing_window(bars, M15, T0 + M15 - 1) is not None
    assert trailing_window(bars, M15, T0 + M15) is None  # 下一根本该收盘了
    assert trailing_window(bars, M15, T0 - 1) is None  # 最后一根还没收盘：未来数据


def test_trailing_window_with_a_gap_is_rejected() -> None:
    bars = [b for b in _bars(8) if b.open_ms != T0 - 2 * M15]
    assert trailing_window(bars, M15, T0) is not None
    assert trailing_window(bars, 2 * M15, T0) is None
    assert trailing_window(_bars(1), 2 * M15, T0) is None  # 历史不够长


def test_same_slot_windows_skip_days_with_missing_bars() -> None:
    window = (bar("15m", T0 - M15),)
    history = [bar("15m", T0 - M15 - d * DAY, vol=float(d)) for d in (5, 3, 2, 1)]
    history.append(bar("15m", T0 - 2 * DAY))  # 别的时段，不算
    history.sort(key=lambda b: b.open_ms)
    slots = same_slot_windows([*history, *window], window, 7)
    assert [chunk[0].vol_base for chunk in slots] == [1.0, 2.0, 3.0, 5.0]
    assert same_slot_windows(history, window, 2) == slots[:2]
    assert same_slot_windows(history, (), 7) == ()


def test_same_slot_windows_need_every_bar_of_a_multi_bar_window() -> None:
    window = (bar("1h", T0 - 2 * H), bar("1h", T0 - H))
    full = [bar("1h", T0 - 2 * H - DAY), bar("1h", T0 - H - DAY)]
    half = [bar("1h", T0 - 2 * H - 2 * DAY)]
    slots = same_slot_windows([*half, *full, *window], window, 3)
    assert len(slots) == 1
    assert [b.open_ms for b in slots[0]] == [T0 - 2 * H - DAY, T0 - H - DAY]
