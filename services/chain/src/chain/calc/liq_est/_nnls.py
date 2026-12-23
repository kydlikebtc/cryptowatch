"""非负最小二乘：变量少（≤ 8），直接枚举正变量的子集，不引入数值库。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import combinations
from typing import Final

__all__ = ["nnls"]

_MAX_VARS: Final = 8
_SINGULAR: Final = 1e-12
_GAIN_EPS: Final = 1e-12


def nnls(rows: Sequence[Sequence[float]], target: Sequence[float]) -> tuple[float, ...]:
    """非负最小二乘 `min ‖A·x − b‖²，x ≥ 0`，枚举变量子集求解（变量不超过 8 个）。

    Args:
        rows: A 的各行，等长。
        target: b，长度等于行数。

    Returns:
        x，长度等于列数；A 全为 0 时返回全 0。

    Raises:
        ValueError: 空输入、行长不一、或变量超过 8 个。
    """
    if not rows or not rows[0] or len(rows) != len(target):
        raise ValueError("rows 不能为空，且行数要等于 target 的长度")
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        raise ValueError("rows 的各行必须等长")
    if width > _MAX_VARS:
        raise ValueError(f"变量至多 {_MAX_VARS} 个，实有 {width} 个")
    norms = [math.sqrt(math.fsum(row[j] * row[j] for row in rows)) for j in range(width)]
    active = [j for j in range(width) if norms[j] > 0]
    # 先把各列归一，免得名义额的量级让方程组病态。
    gram = {
        (i, j): math.fsum(row[i] * row[j] for row in rows) / (norms[i] * norms[j])
        for i in active
        for j in active
        if i <= j
    }
    moment = {j: math.fsum(r[j] * b for r, b in zip(rows, target, strict=True)) / norms[j]
              for j in active}  # fmt: skip
    best: dict[int, float] = {}
    best_gain = 0.0
    for size in range(1, len(active) + 1):
        for subset in combinations(active, size):
            solution = _solve(
                [[gram[(min(i, j), max(i, j))] for j in subset] for i in subset],
                [moment[i] for i in subset],
            )
            if solution is None or min(solution) < 0:
                continue
            # 在该子集的最优点上，残差平方和 = ‖b‖² − gain，所以 gain 最大者即最优。
            gain = math.fsum(moment[i] * x for i, x in zip(subset, solution, strict=True))
            if gain > best_gain * (1 + _GAIN_EPS):
                best, best_gain = dict(zip(subset, solution, strict=True)), gain
    return tuple(best.get(j, 0.0) / norms[j] if norms[j] > 0 else 0.0 for j in range(width))


def _solve(matrix: list[list[float]], right: list[float]) -> list[float] | None:
    """列主元高斯消元解方阵；奇异（列之间线性相关）时为 None。"""
    size = len(right)
    work = [[*row, value] for row, value in zip(matrix, right, strict=True)]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(work[r][col]))
        if abs(work[pivot][col]) < _SINGULAR:
            return None
        work[col], work[pivot] = work[pivot], work[col]
        for row in range(col + 1, size):
            ratio = work[row][col] / work[col][col]
            work[row] = [a - ratio * b for a, b in zip(work[row], work[col], strict=True)]
    solution = [0.0] * size
    for row in reversed(range(size)):
        known = math.fsum(work[row][j] * solution[j] for j in range(row + 1, size))
        solution[row] = (work[row][size] - known) / work[row][row]
    return solution
