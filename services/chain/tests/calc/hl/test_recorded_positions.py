"""录制的真实仓位：强平价为空的不进任何档，缺失比例与手算一致（规格第 14 节）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pytest

from chain.calc.hl import build_coverage, build_liq_map
from chain.domain import TrackedPosition
from chain.testing import make_ctx, make_position, make_tracked

from .support import RULES

RAW: Final[dict[str, Any]] = json.loads(
    (Path(__file__).with_name("fixtures") / "recorded_positions.json").read_text(encoding="utf-8")
)
MARK: Final[float] = RAW["mark"]
WANT: Final[dict[str, Any]] = RAW["expect"]
ROWS: Final[tuple[TrackedPosition, ...]] = tuple(
    make_tracked(make_position(i, size, entry, liq_price=liq, leverage=leverage, mark_price=MARK))
    for i, (size, entry, liq, leverage, _) in enumerate(RAW["positions"])
)


def _big() -> list[TrackedPosition]:
    return [r for r in ROWS if abs(r.position.size_base) * MARK >= RULES.liq_map.min_pos_usd]


def test_missing_share_matches_the_hand_worked_value() -> None:
    cov = build_coverage(
        ROWS, (), make_ctx(MARK), hot_n=0, universe_n=50, was_ok=False, rules=RULES
    )
    big = _big()
    assert len(big) == WANT["n_over_threshold"]
    total = sum(abs(r.position.size_base) for r in big)
    assert cov.liq_px_missing_pct == pytest.approx(WANT["missing_size"] / total * 100, abs=0.005)


def test_only_positions_with_a_liq_price_in_range_are_binned() -> None:
    built = build_liq_map(ROWS, MARK, None, RULES)
    got = [
        [b.px, "long" if b.long_usd_m else "short", b.long_usd_m + b.short_usd_m]
        for b in built.bins
    ]
    assert got == [[px, side, round(size * MARK / 1e6, 3)] for px, side, size in WANT["bins"]]
    assert all(b.n == 1 for b in built.bins)


def test_every_missing_liq_price_belongs_to_a_long() -> None:
    missing = [r.position for r in ROWS if r.position.liq_price is None]
    assert len(missing) == 10
    assert all(p.side == "long" for p in missing)
