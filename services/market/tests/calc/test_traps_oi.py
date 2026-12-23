"""calc/_traps_oi：按时刻取 OI 快照（只取不晚于该时刻的）、K 线内 OI 增量、线性插值分位数。"""

from __future__ import annotations

import pytest

from market.calc._traps_oi import build_lookup, percentile

from .pdt_bars import mk, oi_at, open_ms


def ms(index: int) -> int:
    return open_ms(index, "4h")


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [
        ([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 10.0, 12.0], 90, 10.0),
        ([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0], 90, 9.1),  # 秩 8.1：9 + 0.1 × 1
        ([3.0, 1.0, 2.0], 50, 2.0),
        ([3.0, 1.0, 2.0], 100, 3.0),
        ([7.0], 90, 7.0),
    ],
)
def test_percentile_interpolates_linearly(values: list[float], pct: float, expected: float) -> None:
    assert percentile(values, pct) == pytest.approx(expected)


def test_percentile_rejects_empty_sample() -> None:
    with pytest.raises(ValueError, match="样本"):
        percentile([], 90)


def test_oi_lookup_takes_the_latest_snapshot_not_after_the_moment() -> None:
    snaps = [oi_at(ms(1) - 11 * 60_000, 1.0), oi_at(ms(2) - 30_000, 2.0), oi_at(ms(2), 3.0),
             oi_at(ms(3) + 1_000, 4.0)]  # fmt: skip
    lookup = build_lookup(snaps, "binance", tol_min=10)
    assert lookup.at(ms(1)) is None  # 最近一条在 11 分钟前，超出容差
    assert lookup.at(ms(2) - 1) == 2.0
    assert lookup.at(ms(2)) == 3.0  # 恰在该时刻的算数
    assert lookup.at(ms(3)) is None  # 晚 1 秒的那条属于未来，不用；再往前的又太旧
    assert lookup.at(ms(0)) is None  # 之前没有快照


def test_oi_lookup_rejects_foreign_or_unsorted_snapshots() -> None:
    with pytest.raises(ValueError, match="场所"):
        build_lookup([oi_at(ms(0), 1.0, "bybit")], "binance", tol_min=10)
    with pytest.raises(ValueError, match="升序"):
        build_lookup([oi_at(ms(1), 1.0), oi_at(ms(0), 1.0)], "binance", tol_min=10)


def test_bar_delta_needs_both_ends() -> None:
    lookup = build_lookup([oi_at(ms(0), 100.0), oi_at(ms(1) - 60_000, 130.0)], "binance", 10)
    assert lookup.delta(mk(0, 100.0)) == 30.0
    assert lookup.delta(mk(1, 100.0)) is None  # 收盘时刻取不到
    assert lookup.delta(mk(-1, 100.0)) is None  # 开盘时刻取不到


def test_duplicate_timestamps_keep_the_later_snapshot() -> None:
    lookup = build_lookup([oi_at(ms(0), 1.0), oi_at(ms(0), 2.0)], "binance", tol_min=10)
    assert lookup.at(ms(0)) == 2.0


@pytest.mark.parametrize("pct", [-1, 100.5])
def test_percentile_rejects_out_of_range_pct(pct: float) -> None:
    with pytest.raises(ValueError, match="分位"):
        percentile([1.0, 2.0], pct)
