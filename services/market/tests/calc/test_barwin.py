"""calc/_barwin：序列校验、按时间取窗（左闭右开）、量能倍数（基线只看该根开盘之前）。"""

from __future__ import annotations

import pytest

from market.calc._barwin import DAY_MS, HOUR_MS, check_series, open_times, vol_rel, window

from .pdt_bars import mk, open_ms


def test_window_is_left_closed_right_open() -> None:
    bars = [mk(i, 100.0) for i in range(6)]
    opens = open_times(bars)
    assert opens == [open_ms(i) for i in range(6)]
    picked = window(bars, opens, open_ms(1), open_ms(4))
    assert [b.open_ms for b in picked] == [open_ms(1), open_ms(2), open_ms(3)]
    assert list(window(bars, opens, open_ms(1) + 1, open_ms(2))) == []
    assert list(window(bars, opens, open_ms(9), open_ms(12))) == []
    assert (DAY_MS, HOUR_MS) == (86_400_000, 3_600_000)


def test_vol_rel_uses_only_bars_before_the_one_being_judged() -> None:
    bars = [mk(i, 100.0, vol=100.0) for i in range(6)]
    judged = mk(6, 100.0, vol=250.0)
    future = [mk(7, 100.0, vol=9_999.0), mk(8, 100.0, vol=9_999.0)]
    series = [*bars, judged, *future]  # 被评估的那根自己和它之后的条都不进基线
    assert vol_rel(series, open_times(series), judged, base_days=1, min_bars=6) == 2.5
    # 基线窗口只有 1 天（6 根 4H）：更早的巨量条不算
    older = [mk(-1, 100.0, vol=9_999.0), *series]
    assert vol_rel(older, open_times(older), judged, base_days=1, min_bars=6) == 2.5


def test_vol_rel_is_none_without_a_usable_baseline() -> None:
    bars = [mk(i, 100.0, vol=100.0) for i in range(4)]
    judged = mk(4, 100.0, vol=250.0)
    series = [*bars, judged]
    assert vol_rel(series, open_times(series), judged, base_days=1, min_bars=5) is None  # 根数不够
    silent = [*(mk(i, 100.0, vol=0.0) for i in range(4)), judged]
    assert vol_rel(silent, open_times(silent), judged, base_days=1, min_bars=4) is None  # 均量为 0


def test_check_series_accepts_gaps_but_not_disorder_or_foreign_bars() -> None:
    check_series([], "4h")
    check_series([mk(0, 100.0), mk(2, 100.0), mk(7, 100.0)], "4h", venue="binance", market="perp")
    with pytest.raises(ValueError, match="周期"):
        check_series([mk(0, 100.0, tf="1h")], "4h")
    with pytest.raises(ValueError, match="场所"):
        check_series([mk(0, 100.0, venue="okx")], "4h", venue="binance")
    with pytest.raises(ValueError, match="市场"):
        check_series([mk(0, 100.0, market="spot")], "4h", market="perp")
    with pytest.raises(ValueError, match="升序"):
        check_series([mk(1, 100.0), mk(1, 100.0)], "4h")
