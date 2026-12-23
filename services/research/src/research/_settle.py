"""费率结算间隔的推断：接口只给结算时刻，不给「当时几小时结一次」。

间隔会变（Hyperliquid 2023-06-08 从 8 小时改成 1 小时，实测），按固定值折算 8 小时等效费率会差出
数倍；少了一次结算又会让相邻间隔翻倍。规则：某次结算与前一次的间隔，只有和相邻的另一段间隔一致
时才采信；孤立的间隔视为中间缺了记录，沿用前一次的间隔。
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Final

from quant.series import HOUR_MS

__all__ = ["ALLOWED_INTERVALS_H", "settlement_intervals_h"]

ALLOWED_INTERVALS_H: Final = frozenset({1, 2, 4, 8})
"""各所永续用过的结算间隔，小时。"""


def _known(hours: int | None) -> int | None:
    return hours if hours in ALLOWED_INTERVALS_H else None


def settlement_intervals_h(ts_ms: Sequence[int]) -> tuple[int | None, ...]:
    """每次结算对应的间隔，小时；与输入等长。

    间隔按四舍五入到小时计（结算可能晚几毫秒到几十分钟）。

    Args:
        ts_ms: 结算时刻，升序、不重复。

    Returns:
        推断不出时为 None：只有一条记录；或最后一条的间隔与前面不一致、后面又没有记录可以印证
        （可能是刚改了间隔，也可能是缺了一次，等下一条记录出来才分得清）。
    """
    gaps: list[int | None] = [None]
    gaps.extend(round((after - before) / HOUR_MS) for before, after in pairwise(ts_ms))
    out: list[int | None] = []
    for index, gap in enumerate(gaps[: len(ts_ms)]):
        following = gaps[index + 1] if index + 1 < len(gaps) else None
        if gap is None:
            out.append(_known(following))
            continue
        carried = out[-1]
        if _known(gap) is not None and gap in (following, carried):
            out.append(gap)
        elif following is None:
            out.append(None)
        else:
            out.append(carried if carried is not None else _known(following))
    return tuple(out)
