"""比例的 Wilson 得分区间。"""

from __future__ import annotations

import math
from typing import Final

__all__ = ["Z95", "wilson_interval"]

Z95: Final = 1.959963984540054
"""双侧 95% 的标准正态分位。"""


def wilson_interval(hits: float, n: float, *, z: float = Z95) -> tuple[float, float] | None:
    """Wilson 得分区间 `(下界, 上界)`，0–1 小数。

    验收对照：(10, 20) → 30%–70%，(50, 100) → 40%–60%，(200, 400) → 45%–55%（取整后）。

    Args:
        hits: 命中数，0 ≤ hits ≤ n。按有效样本数算区间时传 `命中率 × n_eff`，所以允许小数。
        n: 样本数（或有效样本数）。
        z: 正态分位，默认双侧 95%；必须为正。

    Returns:
        区间；`n ≤ 0` 为 None（没有样本就没有区间，不返回 (0, 1)）。

    Raises:
        ValueError: `hits` 不在 [0, n] 内，或 `z` 不为正。
    """
    if not z > 0:
        raise ValueError(f"z 必须为正: {z}")
    if n <= 0:
        return None
    if not 0 <= hits <= n:
        raise ValueError(f"hits 必须在 [0, {n}] 内: {hits}")
    p, z2 = hits / n, z * z
    center = p + z2 / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    scale = 1 + z2 / n
    # 全中 / 全不中时端点理论上恰好是 1 / 0；与样本比例取一次极值，免得舍入误差越界。
    low = 0.0 if hits == 0 else min(p, (center - half) / scale)
    high = 1.0 if hits == n else max(p, (center + half) / scale)
    return low, high
