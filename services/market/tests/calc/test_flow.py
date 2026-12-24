"""同窗口净流：现货与永续的共同右端、逐窗口求和、覆盖不足与数据过旧为 null。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

import pytest

from contract import FLOW_WINDOWS_H, FlowWindow
from market.calc.flow import flow_windows
from market.calc.types import FlowInputs
from market.domain import Bar1m, MarketKind
from market.rules import MarketRules

NOW = 1_800_000_030_000  # 整点过 30 秒
MIN_MS = 60_000
HOUR_MS = 60 * MIN_MS
LAST_OPEN = NOW - NOW % MIN_MS - MIN_MS  # 最后一根已收盘 1m 条的开盘时刻
END = LAST_OPEN + MIN_MS
TOL_MS = 10 * MIN_MS

Flow = tuple[float, float] | None
"""(主动买, 主动卖)；None 表示这一分钟没有买卖量。"""


def _bars(
    market: MarketKind, minutes: int, flow: Callable[[int], Flow], *, last_open: int = LAST_OPEN
) -> list[Bar1m]:
    """截至 `last_open` 的最近 `minutes` 根 1m 条，升序；`flow(ago)` 的 ago 从 1（最近）起。"""
    out = []
    for ago in range(minutes, 0, -1):
        buy, sell = flow(ago) or (None, None)
        open_ms = last_open - (ago - 1) * MIN_MS
        out.append(Bar1m("binance", market, "BTC", open_ms, 1.0, 1.0, 1.0, 1.0, 9.0, buy, sell))
    return out


def _calc(
    rules: MarketRules, spot: Sequence[Bar1m], perp: Sequence[Bar1m], now_ms: int = NOW
) -> tuple[FlowWindow, ...]:
    rows = flow_windows(FlowInputs(spot, perp), now_ms, rules.spot, tolerance_ms=TOL_MS)
    assert tuple(row.hours for row in rows) == FLOW_WINDOWS_H
    return rows


def _null_rows() -> tuple[FlowWindow, ...]:
    return tuple(
        FlowWindow(hours=hours, end_ms=None, spot_net_btc=None, spot_vol_btc=None,
                   perp_net_btc=None, perp_vol_btc=None)
        for hours in FLOW_WINDOWS_H
    )  # fmt: skip


def test_no_bars_gives_three_null_rows(rules: MarketRules) -> None:
    assert _calc(rules, [], []) == _null_rows()
    assert _calc(rules, _bars("spot", 1440, lambda _: (1.0, 1.0)), []) == _null_rows()


def test_sums_match_hand_calculation_and_exclude_older_minutes(rules: MarketRules) -> None:
    def spot(ago: int) -> Flow:
        if ago <= 60:
            return 3.0, 1.0  # 近 1 小时净买 2 / 分钟
        return (1.0, 2.0) if ago <= 240 else (0.0, 1.0)

    perp = _bars("perp", 1500, lambda ago: (5.0, 4.0) if ago <= 1440 else (900.0, 0.0))
    rows = _calc(rules, _bars("spot", 4320, spot), perp)
    assert [row.end_ms for row in rows] == [END] * 3
    assert [row.spot_net_btc for row in rows] == pytest.approx([120.0, 120.0 - 180.0, -1260.0])
    assert [row.spot_vol_btc for row in rows] == pytest.approx([240.0, 780.0, 1980.0])
    assert [row.perp_net_btc for row in rows] == pytest.approx([60.0, 240.0, 1440.0])
    assert [row.perp_vol_btc for row in rows] == pytest.approx([540.0, 2160.0, 12_960.0])


@pytest.mark.parametrize("ahead", ["spot", "perp"])
def test_both_sides_end_at_the_last_minute_present_in_both(rules: MarketRules, ahead: str) -> None:
    """一边先到了最新一分钟：两边都退到共同的最后一分钟，先到的那一分钟不计入。"""

    def flow(ago: int) -> Flow:
        return (1000.0, 0.0) if ago == 1 else (2.0, 1.0)

    late = _bars("spot", 1500, lambda _: (2.0, 1.0), last_open=LAST_OPEN - MIN_MS)
    early = _bars("spot", 1500, flow)
    rows = _calc(rules, early, late) if ahead == "spot" else _calc(rules, late, early)
    for row in rows:
        assert row.end_ms == END - MIN_MS
        assert row.spot_net_btc == row.perp_net_btc == pytest.approx(60.0 * row.hours)


@pytest.mark.parametrize(
    ("hours", "missing", "has_value"),
    [(1, 3, True), (1, 4, False), (4, 12, True), (4, 13, False), (24, 72, True), (24, 73, False)],
)
def test_coverage_boundary_applies_to_each_side_on_its_own(
    rules: MarketRules, hours: int, missing: int, has_value: bool
) -> None:
    # 覆盖度 0.95：1 / 4 / 24 小时分别最多缺 3 / 12 / 72 分钟
    gap_from = hours * 60 - missing
    spot = _bars("spot", 1500, lambda ago: None if gap_from < ago <= hours * 60 else (2.0, 1.0))
    row = next(
        r for r in _calc(rules, spot, _bars("perp", 1500, lambda _: (2.0, 1.0)))
        if r.hours == hours
    )  # fmt: skip
    assert row.end_ms == END
    assert row.perp_net_btc == pytest.approx(60.0 * hours)
    if has_value:
        assert row.spot_net_btc == pytest.approx(60.0 * hours - missing)
        assert row.spot_vol_btc == pytest.approx(3 * (60.0 * hours - missing))
    else:
        assert (row.spot_net_btc, row.spot_vol_btc) == (None, None)


def test_short_history_only_fills_the_windows_it_covers(rules: MarketRules) -> None:
    rows = _calc(
        rules, _bars("spot", 240, lambda _: (2.0, 1.0)), _bars("perp", 60, lambda _: (2.0, 1.0))
    )
    assert [row.spot_net_btc for row in rows] == [60.0, 240.0, None]
    assert [row.perp_net_btc for row in rows] == [60.0, None, None]
    assert [row.end_ms for row in rows] == [END, END, None]  # 两侧都算不出时终点也不给


@pytest.mark.parametrize(("lag_ms", "has_value"), [(TOL_MS, True), (TOL_MS + 1, False)])
def test_an_old_window_is_not_passed_off_as_the_last_hours(
    rules: MarketRules, caplog: pytest.LogCaptureFixture, lag_ms: int, has_value: bool
) -> None:
    """一条序列停更后，共同右端会停在原地：超过容差就不再给数，不把旧窗口叫作「近 1 小时」。"""
    spot = _bars("spot", 1500, lambda _: (2.0, 1.0))
    with caplog.at_level(logging.WARNING, logger="market.calc.flow"):
        rows = _calc(rules, spot, _bars("perp", 1500, lambda _: (2.0, 1.0)), now_ms=END + lag_ms)
    assert (rows[0].end_ms == END) is has_value
    assert (rows == _null_rows()) is not has_value
    stale = [r for r in caplog.records if r.getMessage() == "flow_windows_stale"]
    assert len(stale) == (0 if has_value else 1)


def test_repeated_minutes_are_counted_once(rules: MarketRules) -> None:
    spot = _bars("spot", 60, lambda _: (2.0, 1.0))
    perp = _bars("perp", 60, lambda _: (2.0, 1.0))
    row = _calc(rules, sorted([*spot, spot[-1]], key=lambda b: b.open_ms), perp)[0]
    assert (row.spot_net_btc, row.spot_vol_btc) == (60.0, 180.0)


def test_negative_tolerance_is_rejected(rules: MarketRules) -> None:
    with pytest.raises(ValueError, match="tolerance_ms"):
        flow_windows(FlowInputs([], []), NOW, rules.spot, tolerance_ms=-1)
