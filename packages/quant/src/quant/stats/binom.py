"""单侧二项检验。"""

from __future__ import annotations

import math

__all__ = ["binom_sf"]


def binom_sf(hits: int, n: int, p0: float) -> float:
    """`P(X ≥ hits)`，`X ~ Binomial(n, p0)`：检验命中率是否高于基准率 `p0` 的单侧 p 值。

    用对数伽马逐项求和，n 到几千不溢出。`hits = 0` 返回 1.0。

    Raises:
        ValueError: 不满足 `0 ≤ hits ≤ n` 或 `0 ≤ p0 ≤ 1`。
    """
    if not 0 <= hits <= n:
        raise ValueError(f"hits 必须在 [0, {n}] 内: {hits}")
    if not 0 <= p0 <= 1:
        raise ValueError(f"p0 必须在 [0, 1] 内: {p0}")
    if hits == 0 or p0 == 1:
        return 1.0
    if p0 == 0:
        return 0.0
    log_p, log_q, log_n = math.log(p0), math.log1p(-p0), math.lgamma(n + 1)
    total = math.fsum(
        math.exp(log_n - math.lgamma(k + 1) - math.lgamma(n - k + 1) + k * log_p + (n - k) * log_q)
        for k in range(hits, n + 1)
    )
    return min(1.0, total)
