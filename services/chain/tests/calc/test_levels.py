"""清算档的代表价位。"""

from __future__ import annotations

import pytest

from chain.calc.levels import liq_level


@pytest.mark.parametrize(
    ("price", "short", "long"),
    [
        (97_000.0, 98_125.0, 98_125.0),  # 现价在档下方：空头档取中点
        (98_000.0, 98_125.0, 98_125.0),
        (98_100.0, 98_125.0, 98_050.0),  # 现价在档内：两个方向各在自己那一侧
        (98_125.0, 98_187.5, 98_062.5),
        (98_200.0, 98_225.0, 98_125.0),
        (99_000.0, 98_125.0, 98_125.0),
    ],
)
def test_level_is_the_midpoint_on_the_right_side(price: float, short: float, long: float) -> None:
    assert liq_level(98_000.0, 250.0, price, "short") == short
    assert liq_level(98_000.0, 250.0, price, "long") == long
