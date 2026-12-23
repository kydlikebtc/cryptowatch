"""破位确认位、目标位与量能分档（规格 3.2）：箱体、破位、梯度图三个计算器共用的纯公式。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from contract import VolTag
from market.rules.structure_model import BreakoutRules

__all__ = ["BreakoutLevels", "breakout_levels", "vol_tag"]


@dataclass(frozen=True, slots=True)
class BreakoutLevels:
    """某个方向的破位确认位与两个目标位，美元。"""

    brk_px: float
    tp1: float
    tp2: float


def breakout_levels(
    high: float, low: float, direction: Literal[1, -1], rules: BreakoutRules
) -> BreakoutLevels:
    """箱体 `[low, high]` 在 `direction` 方向上的破位确认位与目标位。

    箱宽 w = high − low。向上：`brk = high + confirm_w·w`、`tp1 = high + tp1_w·w`、
    `tp2 = high + tp2_w·w`；向下：从 `low` 往下减同样的倍数（系数已验证：0.25 / 0.75 / 1.15）。

    Raises:
        ValueError: `high ≤ low`。
    """
    if high <= low:
        raise ValueError(f"箱体上沿必须高于下沿: high={high}, low={low}")
    width = high - low
    edge = high if direction == 1 else low
    return BreakoutLevels(
        brk_px=edge + direction * rules.confirm_w * width,
        tp1=edge + direction * rules.tp1_w * width,
        tp2=edge + direction * rules.tp2_w * width,
    )


def vol_tag(vol_rel: float | None, rules: BreakoutRules) -> VolTag | None:
    """量能分档：`< vol_warm` 为 thin（缩量，先按假）、`> vol_hot` 为 hot、其间（含两端）为 warm。

    `vol_rel` 为 None（基线不足）时返回 None。
    """
    if vol_rel is None:
        return None
    if vol_rel < rules.vol_warm:
        return "thin"
    return "hot" if vol_rel > rules.vol_hot else "warm"
