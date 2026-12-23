"""非负最小二乘、秩相关、新高新低、日振幅与带级命中提升。"""

from __future__ import annotations

import itertools
import math
import random

import pytest

from chain.calc.liq_est import nnls
from chain.calc.liq_est._metrics import (
    PricePath,
    band_lift,
    day_ranges_pct,
    new_extremes,
    spearman,
)
from chain.calc.liq_est._sample import Actuals, Snapshot

from .helpers import DAY, HOUR, PRICE, RULES, START_MS, STEP


def _residual(rows: list[list[float]], target: list[float], x: tuple[float, ...]) -> float:
    return math.fsum(
        (math.fsum(a * b for a, b in zip(row, x, strict=True)) - t) ** 2
        for row, t in zip(rows, target, strict=True)
    )


def test_nnls_recovers_a_non_negative_solution() -> None:
    rng = random.Random(1)  # noqa: S311 —— 可复现的测试数据
    truth = (0.3, 0.0, 2.0, 0.1, 5.0)
    rows = [[rng.uniform(0, 1e8) for _ in truth] for _ in range(50)]
    target = [math.fsum(a * x for a, x in zip(row, truth, strict=True)) for row in rows]
    assert nnls(rows, target) == pytest.approx(truth, abs=1e-6)


def test_nnls_clamps_what_least_squares_would_make_negative() -> None:
    # 无约束解是 (2, −1)；约束后第二个变量为 0，第一个重新拟合。
    rows, target = [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]], [2.0, -1.0, 1.0]
    assert nnls(rows, target) == pytest.approx((1.5, 0.0))
    assert nnls([[1.0], [1.0]], [-1.0, -2.0]) == (0.0,)


@pytest.mark.parametrize("seed", range(5))
def test_nnls_is_optimal_against_perturbations(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 —— 可复现的测试数据
    rows = [[rng.gauss(0, 1) for _ in range(3)] for _ in range(12)]
    target = [rng.gauss(0, 1) for _ in range(12)]
    best = nnls(rows, target)
    assert min(best) >= 0
    for step in itertools.product((-1e-3, 0.0, 1e-3), repeat=3):
        moved = tuple(max(0.0, x + d) for x, d in zip(best, step, strict=True))
        assert _residual(rows, target, best) <= _residual(rows, target, moved) + 1e-12


def test_nnls_handles_zero_and_collinear_columns() -> None:
    assert nnls([[0.0, 0.0]], [3.0]) == (0.0, 0.0)
    assert nnls([[0.0, 2.0], [0.0, 4.0]], [1.0, 2.0]) == pytest.approx((0.0, 0.5))
    twin = nnls([[1.0, 1.0], [2.0, 2.0]], [3.0, 6.0])
    assert sum(twin) == pytest.approx(3.0)


@pytest.mark.parametrize(
    ("rows", "target"),
    [([], []), ([[]], [1.0]), ([[1.0]], [1.0, 2.0]), ([[1.0], [1.0, 2.0]], [1.0, 2.0]),
     ([[1.0] * 9], [1.0])],
)  # fmt: skip
def test_nnls_rejects_bad_input(rows: list[list[float]], target: list[float]) -> None:
    with pytest.raises(ValueError, match=r"rows|变量"):
        nnls(rows, target)


def test_spearman() -> None:
    assert spearman([1, 2, 3, 4], [10, 20, 30, 1000]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    # 同值取平均秩：左 (1.5, 1.5, 3, 4)、右 (1, 2, 3, 4) → 4.5 ÷ √(4.5 × 5)
    assert spearman([5, 5, 6, 7], [1, 2, 3, 4]) == pytest.approx(4.5 / math.sqrt(22.5))
    assert spearman([1, 2], [1, 2]) is None
    assert spearman([1, 1, 1], [1, 2, 3]) is None
    assert spearman([1, 2, 3], [1, 2]) is None


def _path(lows: list[float], highs: list[float] | None = None) -> PricePath:
    opens = tuple(START_MS + i * STEP for i in range(len(lows)))
    return PricePath(opens, tuple(highs or [low + 1 for low in lows]), tuple(lows))


def test_new_extremes_need_a_full_day_of_history() -> None:
    lows = [100.0] * 288 + [100.0, 99.0, 99.0, 100.0]
    highs = [110.0] * 291 + [111.0]
    path = _path(lows, highs)
    end_ms = START_MS + 292 * STEP
    assert new_extremes(path, START_MS, end_ms) == [
        (START_MS + 289 * STEP, "long"),
        (START_MS + 291 * STEP, "short"),
    ]
    assert new_extremes(path, START_MS, START_MS + 289 * STEP) == []
    early = _path([100.0] * 10 + [1.0])
    assert new_extremes(early, START_MS, end_ms) == []


def test_old_lows_roll_out_of_the_window() -> None:
    path = _path([90.0] + [100.0] * 288 + [95.0])
    assert new_extremes(path, START_MS, START_MS + 2 * DAY) == [(START_MS + 289 * STEP, "long")]


def test_day_ranges() -> None:
    path = _path([100.0] * 288 + [200.0] * 288, [103.0] * 288 + [202.0] * 288)
    today = START_MS // DAY
    assert day_ranges_pct(path, frozenset({today, today + 1})) == pytest.approx([3.0, 1.0])
    assert day_ranges_pct(path, frozenset({today + 1})) == pytest.approx([1.0])


def _lift_case(hit_open: int | None) -> tuple[list[Snapshot], PricePath, Actuals]:
    """8 天平静后价格一路跌到 95 000；带在 96 025 附近，`hit_open` 是那次强平所在的桶。"""
    quiet = 8 * 288
    lows = [PRICE] * quiet + [PRICE - 50 * i for i in range(1, 101)]
    path = _path(lows)
    opens = frozenset(path.opens)
    usd = {} if hit_open is None else {path.opens[quiet + hit_open]: 1e6}
    raw = {("bybit", "long"): {1920: 5.0, 1921: 9.0, 1922: 5.0}, ("bybit", "short"): {}}
    snapshot = Snapshot(START_MS + quiet * STEP, PRICE, raw)  # type: ignore[arg-type]
    return [snapshot], path, Actuals({("bybit", "long"): usd}, {"bybit": opens})


def test_band_lift_compares_with_controls_at_other_distances() -> None:
    # 带心 1921.5 × 50 = 96 075，第 79 根（下标 78）触及；对照距离减半，只触及而没有强平。
    snapshots, path, actual = _lift_case(78)
    lift = band_lift(snapshots, {"bybit": 1.0}, path, actual, RULES, lambda: 0.5)
    assert lift == pytest.approx(RULES.calibration.random_draws)  # 对照零命中按 1 次算
    assert band_lift(snapshots, {"bybit": 1.0}, path, actual, RULES, lambda: 1.0) == 1.0


def test_band_lift_misses_and_unreachable_controls() -> None:
    snapshots, path, actual = _lift_case(None)
    assert band_lift(snapshots, {"bybit": 1.0}, path, actual, RULES, lambda: 0.5) == 0.0
    # 对照组放到 2 倍距离：72 小时内没有触及，不可评价。
    assert band_lift(snapshots, {"bybit": 1.0}, path, actual, RULES, lambda: 2.0) is None
    assert band_lift([], {"bybit": 1.0}, path, actual, RULES, lambda: 1.0) is None
    # 没有强平数据可比的触及不计入样本。
    blind = Actuals({}, {})
    assert band_lift(snapshots, {"bybit": 1.0}, path, blind, RULES, lambda: 1.0) is None


def test_touch_must_happen_within_the_hit_window() -> None:
    (snapshot,), path, actual = _lift_case(78)
    early = Snapshot(snapshot.at_ms - 72 * HOUR, snapshot.price, snapshot.raw)
    assert band_lift([early], {"bybit": 1.0}, path, actual, RULES, lambda: 1.0) is None
