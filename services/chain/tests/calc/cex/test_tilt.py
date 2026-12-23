"""大户倾向：取值、变化、基线粒度与样本数、派生指标、共识、停用场所。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from chain.calc.cex import build_tilt
from chain.calc.cex.tilt import live_tilt
from chain.calc.mathx import percentile_rank, zscore
from chain.domain import CexVenue, RatioKind, RatioPoint
from chain.testing import NOW_MS, make_ratio_points
from contract import CEX_VENUES, TILT_ROWS, CexTilt, TiltRow

from .helpers import HOUR, RULES

DAY = 24 * HOUR
Ratios = dict[tuple[CexVenue, RatioKind], tuple[RatioPoint, ...]]
FULL_5M = 30 * 288
FULL_1H = 60 * 24


def _tail(
    venue: CexVenue, kind: RatioKind, shares: Sequence[float], *, hourly: bool = False
) -> tuple[RatioPoint, ...]:
    """以 `NOW_MS` 为最后一点的序列。"""
    step = HOUR if hourly else 300_000
    start = NOW_MS - (len(shares) - 1) * step
    return make_ratio_points(venue, kind, start, shares, period="1h" if hourly else "5m")


def _tilt(ratios: Ratios, venues: Sequence[CexVenue] = CEX_VENUES, now_ms: int = NOW_MS) -> CexTilt:
    return build_tilt(ratios, venues=venues, now_ms=now_ms, rules=RULES)


def _row(tilt: CexTilt, venue: CexVenue, kind: RatioKind) -> TiltRow:
    return next(r for r in tilt.rows if (r.venue, r.kind) == (venue, kind))


def _wave(count: int, last: float) -> list[float]:
    """0.4 与 0.6 交替（均值 0.5、标准差 0.1），最后一点换成 `last`。"""
    return [0.4 if i % 2 else 0.6 for i in range(count - 1)] + [last]


def test_empty_input_keeps_all_rows_null() -> None:
    tilt = _tilt({})
    assert tuple((r.venue, r.kind) for r in tilt.rows) == TILT_ROWS
    assert all(r.long_share_pct is None and r.as_of_ms is None for r in tilt.rows)
    assert all(d.size_ratio is None and d.net_long_index is None for d in tilt.derived)
    assert (tilt.consensus.label, tilt.consensus.z_min) == (None, 1.0)
    assert len(tilt.notes) == 4


def test_current_value_and_changes() -> None:
    shares = [0.5] * 289
    shares[0], shares[288 - 12], shares[288] = 0.52, 0.55, 0.61
    row = _row(
        _tilt({("binance", "top_position"): _tail("binance", "top_position", shares)}),
        "binance", "top_position",
    )  # fmt: skip
    assert (row.long_share_pct, row.d1h, row.d24h, row.as_of_ms) == (61.0, 6.0, 9.0, NOW_MS)
    assert (row.pctl, row.z) == (None, None)  # 样本不足 30 天 × 80%


@pytest.mark.parametrize(("extra_ms", "expected"), [(300_000, 0.0), (300_001, None)])
def test_change_tolerance_is_one_period(extra_ms: int, expected: float | None) -> None:
    key: tuple[CexVenue, RatioKind] = ("binance", "all_account")
    series = tuple(
        RatioPoint("binance", "BTC", "all_account", ts_ms, "5m", 0.5)
        for ts_ms in (NOW_MS - HOUR - extra_ms, NOW_MS)
    )
    assert _row(_tilt({key: series}), *key).d1h == expected


def test_hourly_change_never_compares_a_point_with_itself() -> None:
    key: tuple[CexVenue, RatioKind] = ("okx", "top_position")
    single = _tail("okx", "top_position", [0.5], hourly=True)
    assert _row(_tilt({key: single}), *key).d1h is None
    pair = _tail("okx", "top_position", [0.5, 0.6], hourly=True)
    assert _row(_tilt({key: pair}), *key).d1h == 10.0


def test_future_points_are_ignored() -> None:
    key: tuple[CexVenue, RatioKind] = ("binance", "top_account")
    points = _tail("binance", "top_account", [0.5, 0.6, 0.9])
    row = _row(_tilt({key: points}, now_ms=NOW_MS - 1), *key)
    assert (row.long_share_pct, row.as_of_ms) == (60.0, NOW_MS - 300_000)
    assert _row(_tilt({key: points}, now_ms=NOW_MS - DAY), *key).long_share_pct is None


@pytest.mark.parametrize(("count", "ready"), [(6_912, True), (6_911, False)])
def test_baseline_needs_eighty_percent_of_samples(count: int, ready: bool) -> None:
    key: tuple[CexVenue, RatioKind] = ("binance", "top_position")
    shares = _wave(count, 0.65)
    row = _row(_tilt({key: _tail("binance", "top_position", shares)}), *key)
    if not ready:
        assert (row.pctl, row.z) == (None, None)
        return
    assert row.z == pytest.approx(zscore(shares, 0.65), abs=1e-4)
    assert row.pctl == pytest.approx(percentile_rank(shares, 0.65), abs=0.01)


def test_okx_baseline_uses_hourly_points_only() -> None:
    key: tuple[CexVenue, RatioKind] = ("okx", "top_position")
    hourly = _tail("okx", "top_position", _wave(FULL_1H, 0.5), hourly=True)
    fine = _tail("okx", "top_position", [0.99] * 500)
    mixed = tuple(sorted((*hourly, *fine), key=lambda p: p.ts_ms))
    row = _row(_tilt({key: mixed}), *key)
    assert row.long_share_pct == 50.0  # 同一时刻取基线粒度
    assert row.z == pytest.approx(0.0, abs=1e-2)
    only_fine = _row(_tilt({key: _tail("okx", "top_position", [0.5] * FULL_5M)}), *key)
    assert only_fine.z is None


def test_points_older_than_the_window_do_not_count() -> None:
    key: tuple[CexVenue, RatioKind] = ("binance", "top_position")
    old = _tail("binance", "top_position", [0.99] * 5_000 + _wave(FULL_5M, 0.65))
    row = _row(_tilt({key: old}), *key)
    assert row.z == pytest.approx(1.5, abs=1e-2)


def _single(shares: dict[RatioKind, float], venue: CexVenue = "binance") -> Ratios:
    return {(venue, kind): _tail(venue, kind, [share]) for kind, share in shares.items()}


def test_derived_metrics() -> None:
    tilt = _tilt(_single({"top_position": 0.6, "top_account": 0.5, "all_account": 0.44}))
    first, second = tilt.derived
    assert (first.venue, second.venue) == ("binance", "okx")
    assert first.size_ratio == pytest.approx(1.5)
    assert first.divergence_pp == pytest.approx(6.0)
    assert first.net_long_index == pytest.approx(0.2)
    assert (second.size_ratio, second.divergence_pp, second.net_long_index) == (None, None, None)


@pytest.mark.parametrize(("position", "account"), [(1.0, 0.5), (0.0, 0.5), (0.5, 1.0), (0.5, 0.0)])
def test_size_ratio_is_null_at_the_extremes(position: float, account: float) -> None:
    derived = _tilt(_single({"top_position": position, "top_account": account})).derived[0]
    assert derived.size_ratio is None
    assert derived.net_long_index == pytest.approx(2 * position - 1)


def _both(binance: float, okx: float) -> Ratios:
    return {
        ("binance", "top_position"): _tail(
            "binance", "top_position", _wave(FULL_5M, 0.5 + binance / 10)
        ),
        ("okx", "top_position"): _tail(
            "okx", "top_position", _wave(FULL_1H, 0.5 + okx / 10), hourly=True
        ),
    }


@pytest.mark.parametrize(
    ("binance", "okx", "label"),
    [
        (1.5, 1.5, "aligned_long"),
        (-1.5, -1.5, "aligned_short"),
        (1.5, -1.5, "split"),
        (1.5, 0.5, "neutral"),
        (0.5, -0.5, "neutral"),
    ],
)
def test_consensus(binance: float, okx: float, label: str) -> None:
    assert _tilt(_both(binance, okx)).consensus.label == label


def test_consensus_needs_both_venues() -> None:
    ratios = _both(1.5, 1.5)
    tilt = _tilt(ratios, venues=("binance", "bybit"))
    assert tilt.consensus.label is None
    assert tilt.consensus.z_binance is not None
    assert tuple((r.venue, r.kind) for r in tilt.rows) == TILT_ROWS
    assert _row(tilt, "okx", "top_position").long_share_pct is None
    assert tilt.derived[1].net_long_index is None


def test_flat_history_has_no_z_score() -> None:
    key: tuple[CexVenue, RatioKind] = ("bybit", "all_account")
    row = _row(_tilt({key: _tail("bybit", "all_account", [0.5] * FULL_5M)}), *key)
    assert (row.z, row.pctl) == (None, 50.0)


# ---------------------------------------------------------------- 停更
def test_stale_ratio_keeps_the_share_but_drops_z_and_consensus() -> None:
    ratios: Ratios = {
        ("binance", "top_position"): _tail("binance", "top_position", _wave(FULL_5M, 0.65)),
        ("okx", "top_position"): _tail("okx", "top_position", _wave(FULL_1H, 0.65), hourly=True),
    }

    def at(now_ms: int) -> CexTilt:
        return live_tilt(ratios, venues=CEX_VENUES, now_ms=now_ms, rules=RULES, max_periods=3)

    live = at(NOW_MS + 15 * 60_000)
    assert live.consensus.label == "aligned_long"
    stale = at(NOW_MS + 16 * 60_000)
    row = _row(stale, "binance", "top_position")
    assert (row.long_share_pct, row.as_of_ms) == (65.0, NOW_MS)
    assert (row.z, row.pctl) == (None, None)
    assert _row(stale, "okx", "top_position").z is not None  # 1 小时粒度的还不算旧
    assert (stale.consensus.label, stale.consensus.z_binance) == (None, None)
    derived = {row.venue: row for row in stale.derived}
    assert derived["binance"].net_long_index is None  # 派生指标说的也是「现在」
    assert derived["okx"].net_long_index is not None
