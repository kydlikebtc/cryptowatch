"""清算地图与清算磁力。"""

from __future__ import annotations

import pytest

from chain.calc.hl import build_liq_map, build_magnet
from chain.domain import TrackedPosition
from contract import LiqMagnet, LiqMapBin

from .support import PRICE, RULES, logged, tracked


def _bins(rows: list[TrackedPosition]) -> dict[float, tuple[float, float, int]]:
    bins = build_liq_map(rows, PRICE, 80.0, RULES).bins
    return {b.px: (b.long_usd_m, b.short_usd_m, b.n) for b in bins}


def _usd_m(btc: float) -> float:
    return round(btc * PRICE / 1e6, 3)


def test_positions_are_binned_by_liq_price_and_side() -> None:
    rows = [
        tracked(1, 10.0, liq=90_249.9),
        tracked(2, 4.0, liq=90_000.0),
        tracked(3, 1.0, liq=90_250.0),
        tracked(4, -7.0, liq=101_600.0),
    ]
    assert _bins(rows) == {
        90_000.0: (_usd_m(14), 0.0, 2),
        90_250.0: (_usd_m(1), 0.0, 1),
        101_500.0: (0.0, _usd_m(7), 1),
    }


def test_map_carries_its_parameters_and_ascending_bins() -> None:
    rows = [tracked(1, -7.0, liq=101_600.0), tracked(2, 4.0, liq=90_000.0)]
    built = build_liq_map(rows, PRICE, 80.0, RULES)
    assert (built.bin_usd, built.min_pos_usd, built.range_pct) == (250, 50_000, 20)
    assert [b.px for b in built.bins] == [90_000.0, 101_500.0]


def test_missing_liq_price_never_enters_a_bin() -> None:
    rows = [tracked(1, 10.0, liq=None), tracked(2, 1.0, liq=90_000.0)]
    assert _bins(rows) == {90_000.0: (_usd_m(1), 0.0, 1)}


def test_small_positions_are_skipped_by_marked_notional() -> None:
    at_threshold = 50_000 / PRICE + 1e-9
    rows = [tracked(1, 0.5, liq=90_000.0), tracked(2, at_threshold, liq=80_000.0)]
    assert list(_bins(rows)) == [80_000.0]


def test_exact_size_threshold_and_range_edge_are_included() -> None:
    # 现价 100000：0.5 枚恰为 5 万美元，80000 与 120000 恰在 ±20% 边上。
    rows = [tracked(1, 0.5, liq=80_000.0), tracked(2, -0.5, liq=120_000.0)]
    built = build_liq_map(rows, 100_000.0, 80.0, RULES)
    assert [(b.px, b.long_usd_m, b.short_usd_m) for b in built.bins] == [
        (80_000.0, 0.05, 0.0),
        (120_000.0, 0.0, 0.05),
    ]


def test_wrong_side_is_dropped_and_counted(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    rows = [
        tracked(1, 10.0, liq=98_000.0),
        tracked(2, 10.0, liq=PRICE),
        tracked(3, -10.0, liq=96_000.0),
        tracked(4, -10.0, liq=PRICE),
        tracked(5, -10.0, liq=99_000.0),
    ]
    assert list(_bins(rows)) == [99_000.0]
    (ctx,) = logged(caplog, "hl_liq_wrong_side_dropped")
    assert ctx["n"] == 4
    assert ctx["ntl_usd"] == pytest.approx(40 * PRICE)


def test_only_the_configured_range_is_output() -> None:
    lo, hi = PRICE * 0.8, PRICE * 1.2
    rows = [
        tracked(1, 5.0, liq=lo + 1),
        tracked(2, 5.0, liq=lo - 1),
        tracked(3, -5.0, liq=hi - 1),
        tracked(4, -5.0, liq=hi + 1),
    ]
    assert list(_bins(rows)) == [77_750.0, 116_750.0]


def test_bin_around_the_price_can_hold_both_sides() -> None:
    rows = [tracked(1, 2.0, liq=97_300.0), tracked(2, -3.0, liq=97_450.0)]
    assert _bins(rows) == {97_250.0: (_usd_m(2), _usd_m(3), 2)}


# ---------- 磁力 ----------


def _bin(px: float, long_m: float = 0.0, short_m: float = 0.0) -> LiqMapBin:
    return LiqMapBin(px=px, long_usd_m=long_m, short_usd_m=short_m, n=1)


def _magnet(bins: list[LiqMapBin], coverage_pct: float | None = 80.0) -> LiqMagnet | None:
    return build_magnet(bins, PRICE, coverage_pct, RULES)


def test_magnet_bias_and_heaviest_levels() -> None:
    magnet = _magnet([
        _bin(90_000, long_m=30), _bin(92_500, long_m=10),
        _bin(101_500, short_m=45), _bin(104_500, short_m=15),
    ])  # fmt: skip
    assert magnet == LiqMagnet(
        bias=0.2, up_w_m=60, dn_w_m=40, up_px=101_625, dn_px=90_125, label="up", range_pct=10
    )


@pytest.mark.parametrize(
    ("up", "down", "label"),
    [
        (57.5, 42.5, "up"),  # bias 恰为 0.15
        (57.4, 42.6, "balanced"),
        (42.6, 57.4, "balanced"),
        (42.5, 57.5, "down"),
    ],
)
def test_magnet_label_thresholds(up: float, down: float, label: str) -> None:
    magnet = _magnet([_bin(90_000, long_m=down), _bin(101_500, short_m=up)])
    assert magnet is not None
    assert magnet.label == label


def test_magnet_ignores_levels_out_of_range_on_both_sides() -> None:
    # ±10% = 87,664.5 – 107,145.5，按档的中点判断。
    magnet = _magnet([
        _bin(87_500, long_m=100), _bin(87_750, long_m=20),
        _bin(107_000, short_m=20), _bin(107_250, short_m=100),
    ])  # fmt: skip
    assert magnet is not None
    assert (magnet.dn_w_m, magnet.up_w_m) == (20, 20)


def test_magnet_tie_takes_the_level_nearest_to_price() -> None:
    magnet = _magnet([
        _bin(90_000, long_m=20), _bin(95_000, long_m=20),
        _bin(99_000, short_m=20), _bin(103_000, short_m=20),
    ])  # fmt: skip
    assert magnet is not None
    assert (magnet.dn_px, magnet.up_px) == (95_125, 99_125)


def test_magnet_level_in_the_price_bin_is_not_on_the_wrong_side() -> None:
    """标记价 98,100，最近的空头在 98,000 档里：最重档位不能标在现价下方。"""
    magnet = build_magnet([_bin(98_000, long_m=20, short_m=40)], 98_100.0, 80.0, RULES)
    assert magnet is not None
    assert (magnet.up_px, magnet.dn_px) == (98_125, 98_050)


def test_magnet_one_sided() -> None:
    magnet = _magnet([_bin(101_500, short_m=25)])
    assert magnet is not None
    assert (magnet.bias, magnet.dn_px, magnet.up_px, magnet.label) == (1.0, None, 101_625, "up")


@pytest.mark.parametrize(
    ("total_m", "coverage_pct", "present"),
    [(20.0, 70.0, True), (19.999, 70.0, False), (20.0, 69.99, False), (20.0, None, False)],
)
def test_magnet_needs_size_and_coverage(
    total_m: float, coverage_pct: float | None, present: bool
) -> None:
    magnet = _magnet([_bin(101_500, short_m=total_m)], coverage_pct)
    assert (magnet is not None) == present


def test_magnet_without_any_bins_is_null() -> None:
    assert _magnet([]) is None


def test_map_embeds_the_magnet_built_from_its_own_bins() -> None:
    rows = [tracked(1, 400.0, liq=90_000.0), tracked(2, -100.0, liq=101_600.0)]
    built = build_liq_map(rows, PRICE, 75.0, RULES)
    assert built.magnet is not None
    assert built.magnet == build_magnet(built.bins, PRICE, 75.0, RULES)
    assert built.magnet.label == "down"
    assert build_liq_map(rows, PRICE, 60.0, RULES).magnet is None
