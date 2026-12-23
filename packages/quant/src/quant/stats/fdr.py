"""多重检验：Benjamini–Hochberg 假发现率控制。"""

from __future__ import annotations

from collections.abc import Sequence

__all__ = ["bh_adjusted", "bh_reject"]


def bh_adjusted(p_values: Sequence[float]) -> tuple[float, ...]:
    """BH 调整后的 p 值（q 值），顺序与输入一致，封顶 1，且对排序后的 p 单调。

    Raises:
        ValueError: 有 p 不在 [0, 1] 内。
    """
    bad = [p for p in p_values if not 0 <= p <= 1]
    if bad:
        raise ValueError(f"p 值必须在 [0, 1] 内: {bad[:5]}")
    total = len(p_values)
    adjusted = [1.0] * total
    smallest = 1.0
    # 从最大的 p 往回走，边走边取累积最小，保证单调。
    descending = sorted(range(total), key=p_values.__getitem__, reverse=True)
    for rank, i in zip(range(total, 0, -1), descending, strict=True):
        smallest = min(smallest, p_values[i] * total / rank)
        adjusted[i] = smallest
    return tuple(adjusted)


def bh_reject(p_values: Sequence[float], q: float) -> tuple[bool, ...]:
    """在假发现率 `q` 下拒绝哪些原假设，顺序与输入一致；空输入返回空元组。

    `p_values` 必须是**这一轮检验过的全部**假设，不能只传看起来显著的那些。

    Raises:
        ValueError: `q` 或某个 p 不在 [0, 1] 内。
    """
    if not 0 <= q <= 1:
        raise ValueError(f"q 必须在 [0, 1] 内: {q}")
    return tuple(value <= q for value in bh_adjusted(p_values))
