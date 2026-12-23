"""清算档的代表价位：清算地图、磁力与梯度条目共用，同一档在各处标的是同一个价。"""

from __future__ import annotations

from typing import Final

from contract import PositionSide

__all__ = ["liq_level"]

_PX_DIGITS: Final = 2


def liq_level(lo: float, width: float, price: float, side: PositionSide) -> float:
    """档 `[lo, lo + width)` 的代表价位：中点，但一定在该方向的一侧。

    空头的强平价必在现价上方、多头的必在下方。现价落在档内、又越过了中点时，中点会跑到错的一侧
    （空头清算位标在现价下方，变成「支撑」），这时取现价到档边那一段的中点。整档都在错的一侧
    说明输入与现价不是同一时刻的，照给中点，不改它的位置。
    """
    hi, mid = lo + width, lo + width / 2
    if side == "short" and mid <= price < hi:
        return round((price + hi) / 2, _PX_DIGITS)
    if side == "long" and lo < price <= mid:
        return round((lo + price) / 2, _PX_DIGITS)
    return mid
