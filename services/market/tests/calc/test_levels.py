"""_levels：破位确认位 / 目标位的已验证系数与量能分档（P2 规格 3.2）。"""

from __future__ import annotations

import pytest

from market.calc._levels import BreakoutLevels, breakout_levels, vol_tag
from market.rules.p2 import load_structure_rules

RULES = load_structure_rules().breakout


def test_upward_levels_use_verified_coefficients() -> None:
    # 箱体 96,650–97,150（宽 500）：0.25 / 0.75 / 1.15 倍箱宽
    assert breakout_levels(97_150.0, 96_650.0, 1, RULES) == BreakoutLevels(
        brk_px=97_275.0, tp1=97_525.0, tp2=97_725.0
    )


def test_downward_levels_mirror_from_the_low_edge() -> None:
    levels = breakout_levels(97_150.0, 96_650.0, -1, RULES)
    assert levels == BreakoutLevels(brk_px=96_525.0, tp1=96_275.0, tp2=96_075.0)
    assert levels.tp2 < levels.tp1 < levels.brk_px < 96_650.0


@pytest.mark.parametrize(("high", "low"), [(100.0, 100.0), (99.0, 100.0)])
def test_degenerate_box_is_rejected(high: float, low: float) -> None:
    with pytest.raises(ValueError, match="上沿必须高于下沿"):
        breakout_levels(high, low, 1, RULES)


@pytest.mark.parametrize(
    ("vol_rel", "expected"),
    [
        (None, None),
        (0.4, "thin"),
        (1.49, "thin"),
        (1.5, "warm"),
        (1.82, "warm"),
        (2.5, "warm"),
        (2.51, "hot"),
    ],
)
def test_vol_tag_boundaries(vol_rel: float | None, expected: str | None) -> None:
    assert vol_tag(vol_rel, RULES) == expected
