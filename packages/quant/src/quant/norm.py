"""标准化：把原始读数换成 [-1, 1]（P4 规格 3.2）。

基线 = 同因子同版本在开区间 `(t − window_d 天, t)` 内**正式格**的 `raw`（不含 t 自己）。
任何方法的输出都落在 [-1, 1]；算不出来返回 None 并给原因，不返回 0。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median
from typing import Final

from quant.factors.spec import BaselineSample, NormSpec, Reason
from quant.series import DAY_MS, is_official, official_slot

__all__ = [
    "NormResult",
    "linear_clip",
    "log_ratio",
    "normalize",
    "pctile_rank",
    "robust_z_score",
]

_MAD_TO_SIGMA: Final = 1.4826
"""正态分布下 MAD 换算成标准差的系数。"""


@dataclass(frozen=True, slots=True)
class NormResult:
    """标准化的结果。

    Attributes:
        norm: [-1, 1]；算不出来为 None。
        baseline_n: 实际用到的基线样本数；不用基线的方法为 0。样本不足时照实给出现有个数。
        seed_share: 基线里 `origin="seed"` 的占比，0–1；`baseline_n = 0` 时为 0。
        reason: `norm` 为 None 时必填（short_baseline / zero_dispersion），否则为 None。
    """

    norm: float | None
    baseline_n: int
    seed_share: float
    reason: Reason | None


def _unit(x: float) -> float:
    return max(-1.0, min(1.0, x))


def robust_z_score(x: float, sample: Sequence[float]) -> float | None:
    """稳健 z：`(x − 中位数) ÷ (1.4826 × MAD)`，不裁剪。

    Args:
        x: 当前值。
        sample: 基线样本，顺序无关，不含 x 自己。

    Returns:
        z；`sample` 为空或 MAD 为 0 时为 None。
    """
    if not sample:
        return None
    middle = median(sample)
    mad = median([abs(value - middle) for value in sample])
    return None if mad == 0 else (x - middle) / (_MAD_TO_SIGMA * mad)


def pctile_rank(x: float, sample: Sequence[float]) -> float | None:
    """x 在样本里的分位，0–1：`（小于 x 的个数 + 等于 x 的个数 ÷ 2）÷ n`；空样本为 None。"""
    if not sample:
        return None
    below = sum(1 for value in sample if value < x)
    equal = sum(1 for value in sample if value == x)
    return (below + equal / 2) / len(sample)


def log_ratio(x: float, cap: float) -> float | None:
    """倍数的对数刻度：`clip(ln(x) ÷ ln(cap), ±1)`。

    Args:
        x: 倍数，1 表示持平；`x ≤ 0` 没有对数，返回 None（调用方记 `zero_dispersion`）。
        cap: 封顶倍数，> 1。

    Raises:
        ValueError: `cap` 不大于 1。
    """
    if not cap > 1:
        raise ValueError(f"cap 必须大于 1: {cap}")
    return _unit(math.log(x) / math.log(cap)) if x > 0 else None


def linear_clip(x: float, scale: float) -> float:
    """`clip(x ÷ scale, ±1)`；`scale > 0`。

    Raises:
        ValueError: `scale` 不为正。
    """
    if not scale > 0:
        raise ValueError(f"scale 必须为正: {scale}")
    return _unit(x / scale)


def _baseline(
    ts_ms: int, window_d: int, history: Sequence[BaselineSample], *, same_slot: bool
) -> list[BaselineSample]:
    """落在开区间 `(t − window_d 天, t)` 内的正式格样本。逐条判断，不依赖输入已排好序。"""
    start_ms, slot = ts_ms - window_d * DAY_MS, official_slot(ts_ms)
    return [
        s
        for s in history
        if start_ms < s.ts_ms < ts_ms
        and is_official(s.ts_ms)
        and (not same_slot or official_slot(s.ts_ms) == slot)
    ]


def _against_baseline(raw: float, spec: NormSpec, used: Sequence[BaselineSample]) -> NormResult:
    n = len(used)
    seed_share = sum(1 for s in used if s.origin == "seed") / n if n else 0.0
    if n < spec.required_n:
        return NormResult(None, n, seed_share, "short_baseline")
    sample = [s.raw for s in used]
    if spec.method == "robust_z":
        z = robust_z_score(raw, sample)
        norm = None if z is None else _unit(z / spec.clip)
    else:
        rank = pctile_rank(raw, sample)
        norm = None if rank is None else 2 * rank - 1
    return NormResult(norm, n, seed_share, "zero_dispersion" if norm is None else None)


def _without_baseline(raw: float, spec: NormSpec) -> float | None:
    if spec.method == "z_given":
        return _unit(raw / spec.clip)
    if spec.method == "pct_given":
        return _unit(raw / 50 - 1)
    if spec.method == "log_ratio":
        return log_ratio(raw, spec.cap)
    if spec.method == "linear_clip" and spec.scale is not None:
        return linear_clip(raw, spec.scale)
    raise ValueError(f"{spec.method} 不做标准化")


def normalize(
    raw: float, ts_ms: int, spec: NormSpec, history: Sequence[BaselineSample]
) -> NormResult:
    """按因子的 `norm` 配置把一个原始读数标准化；`method="category"` 传进来抛 `ValueError`。

    - `robust_z`：z 裁剪到 ±clip 再除以 clip；`same_slot=true` 时基线只取
      `official_slot(样本时刻) == official_slot(ts_ms)` 的样本。MAD 为 0 → `zero_dispersion`。
    - `pctile`：`2p − 1`。
    - `z_given`：`clip(raw, ±clip) ÷ clip`；`pct_given`：`raw ÷ 50 − 1`，裁剪到 ±1。
    - `log_ratio` / `linear_clip`：见同名函数。

    Args:
        raw: 当前读数（已确认不为空），必须是有限数。
        ts_ms: 当前格时刻 t。
        spec: 标准化配置。
        history: 候选基线样本，按 `ts_ms` 升序，可以比窗口长；本函数自己按窗口与钟点筛选，
            并排除 `ts_ms ≥ t` 的样本（无未来函数的最后一道保险）与混进来的小时预览格。
            不用基线的方法忽略它。

    Returns:
        样本数 < `spec.required_n` 时 `norm=None`、`reason="short_baseline"`、`baseline_n` 照实。

    Raises:
        ValueError: `raw` 是 NaN / 无穷，或 `method="category"`。
    """
    if not math.isfinite(raw):
        raise ValueError(f"raw 必须是有限数: {raw}")
    if spec.window_d is not None:
        used = _baseline(ts_ms, spec.window_d, history, same_slot=spec.same_slot)
        return _against_baseline(raw, spec, used)
    norm = _without_baseline(raw, spec)
    return NormResult(norm, 0, 0.0, "zero_dispersion" if norm is None else None)
