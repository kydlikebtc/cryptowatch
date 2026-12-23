"""与 P2 助推因子的交叉一致性（P4 规格第 16 节），用录制的真实数据。

夹具里的期望值由 P2 自己的代码在同一份 1h 主动买卖量上算出；`quant` 不 import `market`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pytest

from quant.series import HOUR_MS, Bar, Point

from .fakes import FakeReader
from .flow_vol_helpers import PERP, SPOT, reader_of, run, value

FIXTURE: Final[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "flow_cross_p2.json").read_text(encoding="utf-8")
)
EXPECTED: Final[list[dict[str, Any]]] = FIXTURE["expected"]
BOOSTERS: Final = ("F_zperp_24h", "F_zperp_7d", "F_spot_perp24")


def _bars(rows: list[list[float]]) -> tuple[Bar, ...]:
    start: int = FIXTURE["start_ms"]
    return tuple(
        Bar(start + i * HOUR_MS, start + (i + 1) * HOUR_MS, 1.0, 1.0, 1.0, 1.0, buy + sell, buy,
            sell, 1.0)
        for i, (buy, sell) in enumerate(rows)
    )  # fmt: skip


@pytest.fixture(scope="module")
def recorded() -> FakeReader:
    points = {
        f"p2.booster.{name}": [Point(e["t_ms"], e["t_ms"], e[name], None) for e in EXPECTED]
        for name in BOOSTERS
    }
    return reader_of({SPOT: _bars(FIXTURE["spot"]), PERP: _bars(FIXTURE["perp"])}, points)


@pytest.mark.parametrize("index", range(len(EXPECTED)))
def test_spot_z_minus_perp_z_equals_the_p2_booster(recorded: FakeReader, index: int) -> None:
    t_ms = EXPECTED[index]["t_ms"]
    spot = value(run("F_zspot_24h", recorded, t_ms))
    perp = value(run("F_zperp_24h", recorded, t_ms))
    gap = value(run("F_spot_perp24", recorded, t_ms))
    assert abs((spot - perp) - gap) < 1e-9


@pytest.mark.parametrize("index", range(len(EXPECTED)))
def test_the_same_function_on_perp_reproduces_the_perp_boosters(
    recorded: FakeReader, index: int
) -> None:
    """算法真的相同：同一个函数换成永续序列，就得到 P2 的两个永续 z。"""
    t_ms = EXPECTED[index]["t_ms"]
    for window_h, name in ((24, "F_zperp_24h"), (168, "F_zperp_7d")):
        mine = value(run("F_zspot_24h", recorded, t_ms, market="perp", window_h=window_h))
        assert abs(mine - EXPECTED[index][name]) < 1e-9
