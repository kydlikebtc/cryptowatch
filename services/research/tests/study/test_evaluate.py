"""一串分数的表现：IC、分档收益、单调性、换手与空分占比。"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace

import pytest

from quant.labels import Label
from quant.scorer.model import BandCode
from quant.scorer.score import Conflict, ScoreResult
from research.study.evaluate import evaluate_scores

from .synthetic import STEP, T0, label, overlapping_returns


def band_for(score: int) -> BandCode:
    edges: tuple[tuple[int, BandCode], ...] = (
        (-50, "strong_bear"), (-15, "bear"), (14, "neutral"), (49, "bull"),
    )  # fmt: skip
    return next((code for top, code in edges if score <= top), "strong_bull")


def scored(i: int, score: int | None) -> ScoreResult:
    return ScoreResult(
        "scorer_v0_1", "abc", "factors-v1", T0 + i * STEP, True, score,
        None if score is None else band_for(score), 1.0 if score is not None else 0.4, 1.0,
        10, 19, (), Conflict(False, None),
    )  # fmt: skip


def series(scores: Sequence[int | None]) -> list[ScoreResult]:
    return [scored(i, score) for i, score in enumerate(scores)]


def labels(rets: Sequence[float]) -> dict[int, Label]:
    return {T0 + i * STEP: label(T0 + i * STEP, ret) for i, ret in enumerate(rets)}


def test_informative_scores_are_recognised() -> None:
    rng = random.Random(2)  # noqa: S311
    rets = overlapping_returns(rng, 2400, 6)
    noisy = [max(-100, min(100, round(12 * r + rng.gauss(0, 30)))) for r in rets]
    found = evaluate_scores(series(noisy), labels(rets), 24, "dev")
    assert (found.scorer_version, found.config_hash, found.segment) == ("scorer_v0_1", "abc", "dev")
    assert (found.n, found.window_h) == (2400, 24)
    assert found.n_eff == pytest.approx(400)
    assert found.ic is not None
    assert found.ic > 0.3
    assert found.t_adj is not None
    assert found.t_adj > 5
    assert found.monotonic is True
    assert [b.band for b in found.bands] == [
        "strong_bear", "bear", "neutral", "bull", "strong_bull"
    ]  # fmt: skip
    assert sum(b.n for b in found.bands) == 2400
    assert found.null_share == 0


def test_missing_scores_and_labels_are_counted_apart() -> None:
    scores = [20, None, 60, None, 0, -20, -60, 5]
    rets = labels([1.0] * 7)  # 最后一格没有标签
    found = evaluate_scores(series(scores), rets, 24, "holdout")
    assert found.n == 5
    assert found.null_share == pytest.approx(2 / 8)
    assert (found.ic, found.t_adj, found.monotonic) == (None, None, None)
    assert all(b.avg_ret_pct is None and b.up_share_pct is None for b in found.bands)


def test_band_returns_need_enough_cells() -> None:
    scores = [60] * 30 + [-60] * 29
    found = evaluate_scores(series(scores), labels([2.0] * 20 + [-1.0] * 39), 4, "dev")
    by = {b.band: b for b in found.bands}
    assert by["strong_bull"].n == 30
    assert by["strong_bull"].avg_ret_pct == pytest.approx(1.0)
    assert by["strong_bull"].up_share_pct == pytest.approx(200 / 3)
    assert (by["strong_bear"].n, by["strong_bear"].avg_ret_pct) == (29, None)
    assert found.monotonic is None


@pytest.mark.parametrize(("bull", "expected"), [(1.0, True), (0.5, True), (0.4, False)])
def test_monotonic_means_never_falling(bull: float, expected: bool) -> None:
    scores = [0] * 40 + [30] * 40
    rets = labels([0.5] * 40 + [bull] * 40)
    assert evaluate_scores(series(scores), rets, 4, "dev").monotonic is expected


def test_turnover_counts_only_neighbouring_cells() -> None:
    cells = series([0, 0, 30, 30, None, -30, 0])
    assert evaluate_scores(cells, {}, 24, "dev").turnover == pytest.approx(2 / 4)
    apart = [cells[0], cells[2], cells[5]]
    assert evaluate_scores(apart, {}, 24, "dev").turnover is None


def test_short_samples_give_an_ic_but_no_t() -> None:
    found = evaluate_scores(series([1, 2, 3, 4]), labels([1.0, 2.0, 3.0, 4.0]), 24, "dev")
    assert found.ic == pytest.approx(1.0)
    assert found.t_adj is None


def test_bad_inputs_are_refused() -> None:
    good = series([1, 2])
    for bad in (
        [], good[::-1], [good[0], good[0]], [good[0], replace(good[1], config_hash="other")],
        [replace(good[0], official=False)],
    ):  # fmt: skip
        with pytest.raises(ValueError, match="分数"):
            evaluate_scores(bad, {}, 24, "dev")
