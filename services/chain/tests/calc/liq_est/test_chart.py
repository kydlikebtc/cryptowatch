"""强度曲线与成带：滑动平均、分位门槛、局部峰、每侧上限。"""

from __future__ import annotations

import random

import pytest

from chain.calc.liq_est._chart import Chart, build_chart, top_bands
from chain.calc.mathx import percentile

from .helpers import RULES

WIDTH = RULES.bands.model_bin_usd
CENTER = 2_000  # 现价 100 000 对应的桶


def _chart(long: dict[int, float], short: dict[int, float] | None = None) -> Chart:
    return build_chart({"long": long, "short": short or {}}, CENTER * WIDTH, RULES)


def test_smoothing_is_a_centred_mean_of_three() -> None:
    chart = _chart({1_900: 9.0, 1_901: 3.0})
    assert [chart.long.at(i) for i in range(1_898, 1_904)] == [0, 3, 4, 4, 1, 0]
    assert chart.peak == 4
    assert chart.rel(4) == 100
    assert chart.rel(1) == 25


def test_range_is_fifteen_percent_and_edges_still_see_outside_neighbours() -> None:
    first = 1_701  # 100 010 × 0.85 = 85 008.5，往上取整到桶下沿 85 050
    raw = {first - 1: 9.0, first - 2: 9.0}
    chart = build_chart({"long": raw, "short": {}}, 100_010.0, RULES)
    assert chart.long.first == first
    assert first + len(chart.long.smooth) - 1 == 2_300  # 115 011.5 往下取整到 115 000
    assert chart.long.at(first) == 3
    assert chart.long.at(first - 1) == 0


def test_strength_uses_percentiles_of_non_empty_bins_on_that_side() -> None:
    rng = random.Random(3)  # noqa: S311 —— 可复现的测试数据
    long = {i: rng.uniform(1, 100) for i in range(1_800, 1_950)}
    chart = _chart(long, {2_100: 1e9})
    filled = [v for v in chart.long.smooth if v > 0]
    assert chart.long.high == percentile(filled, 90)
    assert chart.long.med == percentile(filled, 75)
    assert chart.long.strength(chart.long.high) == "high"
    assert chart.long.strength(chart.long.med) == "med"
    assert chart.long.strength(chart.long.med * 0.999) is None
    assert chart.long.strength(0.0) is None


def test_bands_are_capped_per_side_and_sorted_by_price() -> None:
    long = {1_700 + 5 * i: 1.0 for i in range(59)}
    long |= {1_700 + 20 * i: 50.0 + i for i in range(3, 10)}
    short = {2_100: 80.0}
    chart = _chart(long, short)
    bands = top_bands(chart, RULES)
    assert [b.side for b in bands] == ["short"] + ["long"] * 5
    assert [b.first for b in bands] == sorted((b.first for b in bands), reverse=True)
    # 峰值最大的 5 个：i = 5..9
    assert [b.peak for b in bands[1:]] == [1_700 + 20 * i for i in range(9, 4, -1)]
    assert all(b.last - b.first == 2 for b in bands)


def test_neighbouring_peaks_share_no_bin() -> None:
    rng = random.Random(4)  # noqa: S311 —— 可复现的测试数据
    chart = _chart({i: rng.uniform(0, 100) for i in range(1_750, 1_990)})
    bands = [b for b in top_bands(chart, RULES) if b.side == "long"]
    assert len(bands) == 5
    for upper, lower in zip(bands, bands[1:], strict=False):  # noqa: RUF007 —— 顺带保证都有值
        assert lower.last < upper.first
    for band in bands:
        assert band.first <= band.peak <= band.last
        assert band.value == max(chart.long.at(i) for i in range(band.first, band.last + 1))
        assert min(chart.long.at(i) for i in range(band.first, band.last + 1)) >= chart.long.med


def test_valley_belongs_to_the_lower_band() -> None:
    # 平滑后两峰之间只隔一个谷底，谷底也在 med 以上。
    raw = {i: 1.0 for i in range(1_700, 1_760)}  # noqa: C420 —— 后面要改值
    raw |= {1_800: 90.0, 1_801: 90.0, 1_802: 90.0, 1_803: 60.0, 1_804: 93.0, 1_805: 93.0,
            1_806: 93.0}  # fmt: skip
    chart = _chart(raw)
    upper, lower = (band for band in top_bands(chart, RULES) if band.value > 50)
    assert (lower.peak, upper.peak) == (1_801, 1_805)
    assert lower.last + 1 == upper.first


def test_empty_chart_has_no_bands() -> None:
    chart = _chart({})
    assert (chart.peak, chart.rel(1.0), top_bands(chart, RULES)) == (0.0, 0.0, ())


@pytest.mark.parametrize("bins", [1, 5])
def test_smoothing_window_comes_from_the_rules(bins: int) -> None:
    rules = RULES.model_copy(update={"bands": RULES.bands.model_copy(update={"smooth_bins": bins})})
    chart = build_chart({"long": {1_900: 5.0}, "short": {}}, CENTER * WIDTH, rules)
    assert chart.long.at(1_900) == 5 / bins
