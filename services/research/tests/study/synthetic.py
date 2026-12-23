"""研究测试的合成样本：已知真相的因子与收益，全部带种子。"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorValue
from quant.labels import Label
from quant.series import HOUR_MS

STEP = 4 * HOUR_MS
T0 = 1_640_995_200_000
"""2022-01-01 00:00 UTC。"""


def autoregressive(rng: random.Random, n: int, phi: float) -> list[float]:
    """一阶自回归：`phi` 越接近 1 变化越慢，像费率分位、均线距离这类因子。"""
    x, out = rng.gauss(0, 1) / math.sqrt(1 - phi * phi), []
    for _ in range(n):
        x = phi * x + rng.gauss(0, 1)
        out.append(x)
    return out


def _shock(rng: random.Random) -> float:
    """厚尾的单格收益，%：5% 的概率放大三倍。"""
    return rng.gauss(0, 1) * (3 if rng.random() < 0.05 else 1)


def overlapping_returns(rng: random.Random, n: int, steps: int) -> list[float]:
    """每格往后 `steps` 格的累计收益：相邻两格重叠 `steps − 1` 格。"""
    shocks = [_shock(rng) for _ in range(n + steps)]
    return [math.fsum(shocks[i : i + steps]) for i in range(n)]


def label(t_ms: int, ret: float, window_h: int = 24) -> Label:
    """给定收益的标签；振幅随便给一个合理值。"""
    return Label(t_ms, window_h, 100.0, ret, max(ret, 0) + 1, min(ret, 0) - 1, 1, 1)


def cell(factor_id: str, ts_ms: int, norm: float | None) -> FactorValue:
    """一个单元；`norm=None` 表示基线不足。"""
    return FactorValue(
        factor_id, 1, ts_ms, True, None if norm is None else norm, None, norm, 1.0, 100, 1.0,
        "no_data" if norm is None else None, ts_ms,
    )  # fmt: skip


def squash(values: Sequence[float]) -> list[float]:
    """压到 (−1, 1)，像标准化之后的因子值；保序，不改变秩相关。"""
    return [math.tanh(value / 3) for value in values]


def rows_of(columns: Mapping[str, Sequence[float | None]], start_ms: int = T0) -> list[PanelRow]:
    """若干因子各一列 → 逐格的面板行。"""
    n = len(next(iter(columns.values())))
    return [
        PanelRow(
            "BTC", start_ms + i * STEP, True, "factors-v1",
            tuple(cell(k, start_ms + i * STEP, column[i]) for k, column in columns.items()),
        )
        for i in range(n)
    ]  # fmt: skip
