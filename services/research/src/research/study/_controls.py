"""定权的对照组（P4 规格 5.3 第 5 步）：等权、带符号约束的岭回归、先验等权版。只作比较，不上线。

各组用同一批入选因子、同一种合成办法，权重逐折只用训练窗定、只在测试窗上量 IC，所以彼此可比。
但因子是看过整个开发区之后选出来的，除 `prior` 外三组的数字都偏乐观：只能互相比较，不能当成
样本外证据，也因此不给 t 与 p。`prior` 用的是预先写死的权重，没有这个问题。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import fmean
from typing import Final

from quant.labels import Label
from quant.series import OFFICIAL_STEP_MS
from quant.stats.effn import overlap_n_eff
from quant.stats.rank import spearman
from research.study._allocation import share_clusters, shrink_to_family
from research.study._factor_stats import monthly_ic, pair_up
from research.study.splits import Fold

__all__ = ["ControlFold", "ControlResult", "ControlSetup", "composite", "run_controls",
           "signed_ridge"]  # fmt: skip

_MAX_SWEEPS: Final = 1000
_TOLERANCE: Final = 1e-12

Signed = dict[str, float]
"""因子 → 带方向的权重。"""


@dataclass(frozen=True, slots=True)
class ControlSetup:
    """对照组的输入。

    Attributes:
        norms: 因子 → 格 → 标准化值（缺数据的格不在里面）。
        labels: 格 → 主目标窗口的标签。
        signs: 入选因子 → 实测方向。
        family / clusters: 定权用的族与相关簇。
        prior: 先验等权版核心层的带方向权重。
        min_coverage: 有数据的权重占比低于它的格不合成，与打分的门槛相同。
        shrink / penalty / min_month_n: 族内收缩、岭回归罚项、月度 IC 的最少格数。
    """

    norms: Mapping[str, Mapping[int, float]]
    labels: Mapping[int, Label]
    window_h: int
    signs: Mapping[str, int]
    family: Mapping[str, str]
    clusters: Sequence[Sequence[str]]
    prior: Mapping[str, float]
    min_coverage: float
    shrink: float
    penalty: float
    min_month_n: int


@dataclass(frozen=True, slots=True)
class ControlFold:
    """一折：测试窗上的 IC 与样本数，以及训练窗定出的权重（定不出来为空）。"""

    test_from_ms: int
    n: int
    ic: float | None
    weights: Signed


@dataclass(frozen=True, slots=True)
class ControlResult:
    """一组在全部测试窗上连起来的 IC；一格都合成不出来时 `ic` 为 None。"""

    name: str
    n: int
    n_eff: float
    ic: float | None
    folds: tuple[ControlFold, ...]


def _standardize(values: Sequence[float]) -> tuple[list[float], float]:
    """均值 0、总体方差 1；返回（标准化值，原标准差），常数列标准差为 0。"""
    mean = fmean(values)
    centered = [value - mean for value in values]
    scale = math.sqrt(math.sumprod(centered, centered) / len(centered))
    return ([value / scale for value in centered] if scale > 0 else centered), scale


def signed_ridge(
    columns: Sequence[Sequence[float]], target: Sequence[float], penalty: float
) -> list[float]:
    """系数不为负的岭回归：`min ‖y − Zβ‖² ÷ n + penalty × ‖β‖²`，`β ≥ 0`，坐标下降。

    Args:
        columns: 各特征一列，已按预期方向翻成「越大越偏多」。
        target: 未来收益。

    Returns:
        作用在原始特征上的系数；常数列、常数目标为 0。
    """
    n = len(target)
    y, spread = _standardize(target)
    scaled = [_standardize(column) for column in columns]
    if spread == 0:
        return [0.0] * len(columns)
    gram = [[math.sumprod(a, b) / n for b, _ in scaled] for a, _ in scaled]
    pull = [math.sumprod(column, y) / n for column, _ in scaled]
    beta = [0.0] * len(columns)
    for _ in range(_MAX_SWEEPS):
        moved = 0.0
        for j, (_, scale) in enumerate(scaled):
            if scale == 0:
                continue
            others = math.sumprod(gram[j], beta) - gram[j][j] * beta[j]
            fresh = max(0.0, (pull[j] - others) / (gram[j][j] + penalty))
            moved, beta[j] = max(moved, abs(fresh - beta[j])), fresh
        if moved < _TOLERANCE:
            break
    return [b / scale if scale > 0 else 0.0 for b, (_, scale) in zip(beta, scaled, strict=True)]


def composite(
    signed: Mapping[str, float],
    norms: Mapping[str, Mapping[int, float]],
    grid: Iterable[int],
    min_coverage: float,
) -> dict[int, float]:
    """加权平均的标准化值；缺数据的因子剔除、按剩余权重归一，剩余不足门槛的格不出值。"""
    whole = math.fsum(abs(weight) for weight in signed.values())
    found: dict[int, float] = {}
    for ts_ms in grid:
        usable = [(w, norms[k][ts_ms]) for k, w in signed.items() if ts_ms in norms[k]]
        weight = math.fsum(abs(w) for w, _ in usable)
        if weight > 0 and weight >= min_coverage * whole:
            found[ts_ms] = math.fsum(w * norm for w, norm in usable) / weight
    return found


def _train_labels(setup: ControlSetup, fold: Fold) -> dict[int, Label]:
    return {ts: v for ts, v in setup.labels.items() if fold.train_from_ms <= ts <= fold.train_to_ms}


def _icir_weights(setup: ControlSetup, fold: Fold) -> Signed:
    """与正式定权相同的前两步，只是 ICIR 取自训练窗；方向与整体相反的不给权重。"""
    labels, strength = _train_labels(setup, fold), dict[str, float]()
    for factor_id, sign in setup.signs.items():
        icir = monthly_ic(pair_up(setup.norms[factor_id], labels), setup.min_month_n).icir
        if icir is not None and icir * sign > 0:
            strength[factor_id] = abs(icir)
    shared = share_clusters(shrink_to_family(strength, setup.family, setup.shrink), setup.clusters)
    return {factor_id: setup.signs[factor_id] * value for factor_id, value in shared.items()}


def _equal_weights(setup: ControlSetup, _fold: Fold) -> Signed:
    return {factor_id: float(sign) for factor_id, sign in setup.signs.items()}


def _ridge_weights(setup: ControlSetup, fold: Fold) -> Signed:
    """只用全部入选因子都有值的训练格；没有这样的格就不出权重。"""
    labels, signs = _train_labels(setup, fold), setup.signs
    cells = [ts for ts in labels if all(ts in setup.norms[k] for k in signs)]
    if not signs or not cells:
        return {}
    columns = [[sign * setup.norms[k][ts] for ts in cells] for k, sign in signs.items()]
    beta = signed_ridge(columns, [labels[ts].ret_pct for ts in cells], setup.penalty)
    return {k: sign * b for (k, sign), b in zip(signs.items(), beta, strict=True) if b > 0}


def _prior_weights(setup: ControlSetup, _fold: Fold) -> Signed:
    return dict(setup.prior)


_GROUPS: Final[tuple[tuple[str, Callable[[ControlSetup, Fold], Signed]], ...]] = (
    ("icir", _icir_weights),
    ("equal", _equal_weights),
    ("ridge", _ridge_weights),
    ("prior", _prior_weights),
)


def _measure(
    name: str,
    weigh: Callable[[ControlSetup, Fold], Signed],
    setup: ControlSetup,
    folds: Sequence[Fold],
) -> ControlResult:
    xs: list[float] = []
    ys: list[float] = []
    parts: list[ControlFold] = []
    for fold in folds:
        weights = weigh(setup, fold)
        grid = range(fold.test_from_ms, fold.test_to_ms + 1, OFFICIAL_STEP_MS)
        mixed = composite(weights, setup.norms, grid, setup.min_coverage)
        pairs = pair_up(mixed, setup.labels)
        parts.append(
            ControlFold(fold.test_from_ms, len(pairs.x), spearman(pairs.x, pairs.y), weights)
        )
        xs += pairs.x
        ys += pairs.y
    n = len(xs)
    return ControlResult(name, n, overlap_n_eff(n, setup.window_h), spearman(xs, ys), tuple(parts))


def run_controls(setup: ControlSetup, folds: Sequence[Fold]) -> tuple[ControlResult, ...]:
    """逐折训练、测试，返回四组结果：`icir`（正式做法）、`equal`、`ridge`、`prior`。"""
    return tuple(_measure(name, weigh, setup, folds) for name, weigh in _GROUPS)
