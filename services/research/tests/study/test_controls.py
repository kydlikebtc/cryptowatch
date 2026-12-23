"""对照组：带符号约束的岭回归、加权合成，以及滚动前推上的样本外比较。"""

from __future__ import annotations

import math
import random
from dataclasses import replace

import pytest

from quant.stats.rank import spearman
from research.study._controls import (
    ControlSetup,
    composite,
    run_controls,
    signed_ridge,
)
from research.study.splits import walk_forward

from .synthetic import STEP, T0, autoregressive, label, overlapping_returns, squash


def _solve2(a: float, b: float, c: float, u: float, v: float) -> tuple[float, float]:
    """[[a, b], [b, c]] x = [u, v]。"""
    det = a * c - b * b
    return (c * u - b * v) / det, (a * v - b * u) / det


def _data(seed: int = 5, n: int = 400) -> tuple[list[float], list[float], list[float]]:
    rng = random.Random(seed)  # noqa: S311
    x1 = [rng.gauss(0, 1) for _ in range(n)]
    x2 = [0.5 * a + rng.gauss(0, 1) for a in x1]
    y = [0.6 * a + 0.3 * b + rng.gauss(0, 1) for a, b in zip(x1, x2, strict=True)]
    return x1, x2, y


def _standard(values: list[float]) -> list[float]:
    mean = math.fsum(values) / len(values)
    scale = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / len(values))
    return [(v - mean) / scale for v in values]


# ---------------------------------------------------------------- 岭回归
def test_ridge_matches_the_closed_form_when_nothing_binds() -> None:
    x1, x2, y = _data()
    n, z1, z2, t = len(y), _standard(x1), _standard(x2), _standard(y)
    rho = math.sumprod(z1, z2) / n
    expected = _solve2(1.5, rho, 1.5, math.sumprod(z1, t) / n, math.sumprod(z2, t) / n)
    assert min(expected) > 0
    beta = signed_ridge([x1, x2], y, 0.5)
    assert beta == pytest.approx(
        [b / math.sqrt(math.fsum((v - math.fsum(x) / n) ** 2 for v in x) / n)
         for b, x in zip(expected, (x1, x2), strict=True)]
    )  # fmt: skip


def test_a_wrongly_signed_coefficient_stops_at_zero() -> None:
    x1, x2, y = _data()
    beta = signed_ridge([x1, [-v for v in x2]], y, 0.5)
    assert beta[1] == 0
    alone = signed_ridge([x1], y, 0.5)
    assert beta[0] == pytest.approx(alone[0])


def test_ridge_gives_nothing_for_constant_or_useless_inputs() -> None:
    x1, _, y = _data()
    assert signed_ridge([[1.0] * len(y), x1], y, 0.5)[0] == 0
    assert signed_ridge([x1], [2.0] * len(y), 0.5) == [0.0]


# ---------------------------------------------------------------- 合成
def test_composite_reweights_over_what_is_available() -> None:
    norms = {"a": {0: 1.0, 1: 1.0, 2: 1.0}, "b": {0: -1.0, 1: 0.5}}
    signed = {"a": 3.0, "b": -1.0}
    assert composite(signed, norms, (0, 1, 2, 3), 0.6) == pytest.approx({0: 1.0, 1: 0.625, 2: 1.0})
    assert composite(signed, norms, (0, 1, 2), 0.9) == pytest.approx({0: 1.0, 1: 0.625})
    assert composite({}, norms, (0, 1), 0.6) == {}


# ---------------------------------------------------------------- 滚动前推
N = 6 * 365 * 2 + 200
FOLDS = walk_forward(T0, T0 + (N - 1) * STEP)


def _setup(strength: float) -> ControlSetup:
    rng = random.Random(9)  # noqa: S311
    rets = overlapping_returns(rng, N, 6)
    signal = [strength * r + 3 * e for r, e in zip(rets, autoregressive(rng, N, 0.6), strict=True)]
    columns = {"good": squash(signal), "bad": squash([-v for v in signal]),
               "junk": squash(autoregressive(rng, N, 0.9))}  # fmt: skip
    return ControlSetup(
        norms={k: {T0 + i * STEP: v for i, v in enumerate(col)} for k, col in columns.items()},
        labels={T0 + i * STEP: label(T0 + i * STEP, r) for i, r in enumerate(rets)},
        window_h=24, signs={"good": 1, "bad": -1, "junk": 1},
        family={"good": "F", "bad": "S", "junk": "P"}, clusters=(("good", "bad"),),
        prior={"junk": 5.0}, min_coverage=0.6, shrink=0.5, penalty=1.0, min_month_n=60,
    )  # fmt: skip


def test_controls_are_measured_only_on_test_windows() -> None:
    results = {r.name: r for r in run_controls(_setup(0.5), FOLDS)}
    assert list(results) == ["icir", "equal", "ridge", "prior"]
    cells = sum((f.test_to_ms - f.test_from_ms) // STEP + 1 for f in FOLDS)
    for name in ("icir", "equal", "ridge"):
        found = results[name]
        assert (found.n, len(found.folds)) == (cells, len(FOLDS))
        assert found.n_eff == pytest.approx(cells / 6)
        assert found.ic is not None
        assert found.ic > 0.1
    assert abs(results["prior"].ic or 0) < 0.1


def test_training_data_after_the_fold_is_never_used() -> None:
    """把每折测试窗开始之后的行情与因子全改掉，这一折的权重不变。"""
    setup, fold = _setup(0.5), FOLDS[0]
    honest = run_controls(setup, (fold,))
    norms = {
        k: {ts: v if ts < fold.test_from_ms - 17 * STEP else -v for ts, v in col.items()}
        for k, col in setup.norms.items()
    }
    labels = {
        ts: v if ts < fold.test_from_ms - 17 * STEP else label(ts, 99.0 if ts % 7 else -99.0)
        for ts, v in setup.labels.items()
    }
    other = replace(setup, norms=norms, labels=labels)
    poisoned = run_controls(other, (fold,))
    assert [r.folds[0].weights for r in poisoned] == [r.folds[0].weights for r in honest]


def test_no_members_means_only_the_prior_control() -> None:
    setup = _setup(0.0)
    empty = replace(setup, signs={}, family={})
    results = {r.name: r for r in run_controls(empty, FOLDS)}
    assert (results["icir"].n, results["icir"].ic) == (0, None)
    assert results["prior"].n > 0


def test_a_fold_where_nothing_works_is_skipped_not_filled_with_zero() -> None:
    setup = _setup(0.5)
    flipped = replace(setup, signs={"good": -1, "bad": 1})
    results = {r.name: r for r in run_controls(flipped, FOLDS)}
    assert results["ridge"].n == 0
    assert all(fold.weights == {} and fold.ic is None for fold in results["ridge"].folds)
    assert results["icir"].ic is None


def test_spearman_is_what_the_report_uses() -> None:
    setup, fold = _setup(0.5), FOLDS[0]
    (equal,) = [r for r in run_controls(setup, (fold,)) if r.name == "equal"]
    grid = range(fold.test_from_ms, fold.test_to_ms + 1, STEP)
    mixed = composite(equal.folds[0].weights, setup.norms, grid, 0.6)
    assert equal.ic == spearman(
        [mixed[ts] for ts in grid], [setup.labels[ts].ret_pct for ts in grid]
    )
