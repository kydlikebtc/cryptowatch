"""事件研究里「相对基准的差」的显著性与多重检验（P4 规格 4.5）。

胜率的 95% 区间只回答「是不是碰巧高于一半」，组一多总有几组碰巧排除 50%；这里检验的是更要紧的一问：
事件之后的平均顺向收益，是不是真的不同于同一段行情里随便哪一格。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from statistics import variance
from typing import TYPE_CHECKING

from quant.stats.effn import overlap_n_eff
from quant.stats.fdr import bh_adjusted

if TYPE_CHECKING:  # 公开类型定义在 events.py（签名锁要求），这里只作标注，避免循环导入
    from research.study.events import EventStudy

__all__ = ["edge_test", "with_edge_fdr"]


def edge_test(
    rets: Sequence[float], n_eff: int, base: Sequence[float], window_h: int, min_n_eff: int
) -> tuple[float, float] | None:
    """两组收益的均值差 → （t，双侧 p）；样本不够或两边都没有离散度为 None。

    标准误 = √(事件收益方差 ÷ 互不重叠的事件数 + 基准收益方差 ÷ 基准有效样本数)。扎堆的事件、重叠的
    基准格都按折算后的个数算，不当成独立证据。基准里含有事件所在的格，两边略有正相关，忽略它只会让
    标准误偏大、结论偏保守。

    Args:
        rets: 事件的收益，已换成顺向口径。
        n_eff: 互不重叠的事件数。
        base: 同期全部正式格的同窗口收益，同样换成顺向口径。
    """
    base_n_eff = overlap_n_eff(len(base), window_h)
    if min(n_eff, base_n_eff) < min_n_eff or min(len(rets), len(base)) < 2:
        return None
    squared = variance(rets) / n_eff + variance(base) / base_n_eff
    if squared <= 0:
        return None
    t = (math.fsum(rets) / len(rets) - math.fsum(base) / len(base)) / math.sqrt(squared)
    return t, math.erfc(abs(t) / math.sqrt(2))


def with_edge_fdr(studies: Sequence[EventStudy], q: float) -> tuple[EventStudy, ...]:
    """同一区段里检验过的「组 × 窗口」（含三分位分表）一起做 BH；没检验的 q 为 None、恒不通过。"""
    tested = {i: s.edge_p for i, s in enumerate(studies) if s.edge_p is not None}
    adjusted = dict(zip(tested, bh_adjusted(tuple(tested.values())), strict=True))
    return tuple(
        replace(s, edge_q=adjusted[i], edge_fdr_pass=adjusted[i] <= q) if i in adjusted else s
        for i, s in enumerate(studies)
    )
