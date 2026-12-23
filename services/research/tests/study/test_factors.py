"""单个因子的研究：样本数、IC、分层、稳定性、相关簇，以及检出力与误报率。"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import replace
from itertools import pairwise

import pytest

from quant.factors.spec import load_factor_set
from quant.labels import Label
from quant.series import DAY_MS
from quant.stats.rank import spearman
from research.study.factors import (
    FactorCorrelation,
    FactorStudy,
    correlation_clusters,
    study_factor,
)
from research.study.factors import _with_fdr as with_fdr

from .synthetic import STEP, T0, autoregressive, label, overlapping_returns, rows_of, squash

FACTORS = load_factor_set()


def _labels(rets: Sequence[float], window_h: int = 24) -> dict[int, Label]:
    return {T0 + i * STEP: label(T0 + i * STEP, ret, window_h) for i, ret in enumerate(rets)}


def _study(x: Sequence[float | None], rets: Sequence[float], window_h: int = 24) -> FactorStudy:
    above = {T0 + i * STEP: i % 2 == 0 for i in range(len(rets))}
    return study_factor("F_x", rows_of({"F_x": x}), _labels(rets, window_h), window_h, "dev", above)


def test_every_number_comes_with_its_sample_size() -> None:
    rng = random.Random(1)  # noqa: S311
    n = 2400
    x, y = squash(autoregressive(rng, n, 0.9)), overlapping_returns(rng, n, 6)
    study = _study(x, y)
    assert (study.factor_id, study.window_h, study.segment, study.n) == ("F_x", 24, "dev", n)
    assert study.n_eff == n / 6
    assert study.ic == spearman(x, y)
    assert not study.fdr_pass, "多重检验由调用方统一做"
    assert study.autocorr_1 == pytest.approx(0.9, abs=0.03)
    assert [(q.bucket, q.n) for q in study.quantiles] == [(b, n // 5) for b in range(1, 6)]
    assert math.isclose(sum(q.avg_ret_pct * q.n for q in study.quantiles) / n, sum(y) / n)
    cuts = {cut.cut: cut for cut in study.stability}
    assert list(cuts) == ["year:2022", "year:2023", "regime:above_ma55", "regime:below_ma55"]
    assert cuts["year:2022"].n == 365 * 6
    assert cuts["year:2022"].ic == spearman(x[: 365 * 6], y[: 365 * 6])
    assert cuts["regime:above_ma55"].n == cuts["regime:below_ma55"].n == n / 2
    assert cuts["regime:above_ma55"].ic == spearman(x[::2], y[::2])
    assert cuts["regime:above_ma55"].n_eff == n / 12


def test_monthly_ic_uses_calendar_months_and_sample_deviation() -> None:
    rng = random.Random(2)  # noqa: S311
    n = 90 * 6  # 2022 年 1、2、3 月，每天 6 格
    x, y = squash(autoregressive(rng, n, 0.5)), overlapping_returns(rng, n, 1)
    study = _study(x, y, 4)
    edges = [0, 31 * 6, 59 * 6, n]
    by_month = [spearman(x[a:b], y[a:b]) or 0 for a, b in pairwise(edges)]
    mean = sum(by_month) / 3
    std = math.sqrt(sum((ic - mean) ** 2 for ic in by_month) / 2)
    assert study.ic_monthly_mean == pytest.approx(mean)
    assert study.ic_monthly_std == pytest.approx(std)
    assert study.icir == pytest.approx(mean / std)


def test_missing_values_and_labels_shrink_the_sample_instead_of_becoming_zero() -> None:
    rng = random.Random(3)  # noqa: S311
    n = 600
    y = overlapping_returns(rng, n, 1)
    x: list[float | None] = [*squash(autoregressive(rng, n, 0.5))]
    x[100:200] = [None] * 100
    rows, labels = rows_of({"F_x": x}), _labels(y, 4)
    for i in range(500, 600):
        del labels[T0 + i * STEP]
    study = study_factor("F_x", rows, labels, 4, "dev", {})
    keep = [i for i in range(500) if x[i] is not None]
    assert study.n == 400
    assert study.ic == spearman([x[i] or 0 for i in keep], [y[i] for i in keep])
    regimes = [cut for cut in study.stability if cut.cut.startswith("regime")]
    assert [(cut.n, cut.ic) for cut in regimes] == [(0, None), (0, None)]


def test_a_factor_without_enough_data_reports_nulls_not_zeros() -> None:
    study = _study([0.1, 0.2, None, 0.3], [1.0, 2.0, 3.0, 4.0])
    assert study.n == 3
    assert study.ic == 1
    assert (study.t_adj, study.p, study.icir, study.ic_monthly_mean) == (None, None, None, None)
    assert study.quantiles == ()
    absent = study_factor("F_none", rows_of({"F_x": [0.1] * 4}), {}, 24, "dev", {})
    assert (absent.n, absent.n_eff, absent.ic, absent.autocorr_1) == (0, 0, None, None)
    assert [cut.cut for cut in absent.stability] == ["regime:above_ma55", "regime:below_ma55"]


def test_ties_stay_in_one_bucket() -> None:
    """只有两种取值的因子：同一个值不会被硬拆进不同的五分位组。"""
    x = [-1.0 if i % 10 < 4 else 1.0 for i in range(1000)]
    study = _study(x, [float(i % 7) for i in range(1000)])
    assert [(q.bucket, q.n) for q in study.quantiles] == [(2, 400), (4, 600)]


def test_clusters_are_transitive_and_follow_factor_order() -> None:
    a, b, c, d, e = FACTORS.ids[:5]
    pairs = [
        FactorCorrelation(c, a, -0.8, 500),
        FactorCorrelation(c, d, 0.71, 500),
        FactorCorrelation(b, e, 0.7, 500),
    ]
    assert correlation_clusters(pairs, FACTORS) == ((a, c, d),)
    assert correlation_clusters(pairs, FACTORS, threshold=0.6) == ((a, c, d), (b, e))
    assert correlation_clusters([], FACTORS) == ()


# ---------------------------------------------------------------- 检出力与误报率


def _universe(
    rng: random.Random, n: int, noise: int, signal: float
) -> tuple[dict[str, list[float]], dict[int, list[float]]]:
    """`noise` 个纯噪声因子（变化快慢各半）加两个真信号（一正一负）与各窗口的重叠收益。"""
    steps = overlapping_returns(rng, n + 18, 1)
    rets = {4 * k: [math.fsum(steps[i : i + k]) for i in range(n)] for k in (1, 6)}
    columns = {
        f"N_{i}": squash(autoregressive(rng, n, 0.97 if i % 2 else 0.3)) for i in range(noise)
    }
    if signal:
        # 只与下一格的冲击相关：真实因子的可预测部分就该这么小。
        columns["S_up"] = squash([signal * s + rng.gauss(0, 1) for s in steps[:n]])
        columns["S_down"] = squash([-signal * s + rng.gauss(0, 1) for s in steps[:n]])
    return columns, rets


def _run(columns: dict[str, list[float]], rets: dict[int, list[float]]) -> list[FactorStudy]:
    rows = rows_of(columns)
    studies = [
        study_factor(name, rows, _labels(ret, window_h), window_h, "dev", {})
        for name in columns
        for window_h, ret in rets.items()
    ]
    return list(with_fdr(studies, 0.1))


def test_real_signals_are_found_with_the_right_sign() -> None:
    columns, rets = _universe(random.Random(11), 6 * 365 * 2, 18, 0.12)  # noqa: S311
    studies = {(s.factor_id, s.window_h): s for s in _run(columns, rets)}
    up, down = studies["S_up", 4], studies["S_down", 4]
    assert up.fdr_pass
    assert down.fdr_pass
    assert up.ic is not None
    assert down.ic is not None
    assert 0.05 < up.ic < 0.2
    assert -0.2 < down.ic < -0.05
    assert up.quantiles[-1].avg_ret_pct > up.quantiles[0].avg_ret_pct
    assert down.quantiles[-1].avg_ret_pct < down.quantiles[0].avg_ret_pct
    false_hits = [key for key, s in studies.items() if s.fdr_pass and key[0].startswith("N_")]
    assert len(false_hits) <= 1


def test_pure_noise_rarely_passes_the_joint_test() -> None:
    """全是噪声时，「至少一个通过」的概率应不超过 q = 10%（40 轮，标准误约 4.7 个百分点）。"""
    rng = random.Random(12)  # noqa: S311
    wrong = 0
    for _ in range(40):
        columns, rets = _universe(rng, 720, 8, 0)
        wrong += any(study.fdr_pass for study in _run(columns, rets))
    assert wrong <= 9


def test_untested_studies_never_pass_and_are_not_counted() -> None:
    rng = random.Random(13)  # noqa: S311
    base = _study(squash(autoregressive(rng, 600, 0.5)), overlapping_returns(rng, 600, 6))
    strong, weak, none = replace(base, p=0.001), replace(base, p=0.9), replace(base, p=None)
    assert [s.fdr_pass for s in with_fdr([none, strong, weak], 0.1)] == [False, True, False]
    # 两个假设时 0.06 过不了 0.1 × 1/2；若把没检验的也当成假设，门槛会变成别的数。
    assert [s.fdr_pass for s in with_fdr([replace(base, p=0.06), weak], 0.1)] == [False, False]
    assert [s.fdr_pass for s in with_fdr([replace(base, p=0.06), none], 0.1)] == [True, False]


def test_windows_must_fit_the_grid() -> None:
    with pytest.raises(ValueError, match="整数倍"):
        _study([0.1] * 10, [0.1] * 10, 6)
    assert DAY_MS % STEP == 0
