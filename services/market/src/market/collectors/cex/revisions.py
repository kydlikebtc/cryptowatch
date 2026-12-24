"""已产出分钟的修订合并：成交聚合（`trade_agg`）与强平聚合（`liq_agg`）共用的纯函数。

网络停顿之后积压的成交会一口气到达，几百上千笔都落在刚产出的那一分钟里。逐笔重发会写同样多次库、
打同样多条日志，而有用的只有最后一次。所以已产出分钟的修订先攒着，从第一笔起过一个短窗口再重发一次；
窗口不因后续的迟到成交顺延，修订最晚什么时候落库是有上界的。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

__all__ = ["NO_REVISIONS", "Revision", "Revisions", "note", "take_due"]


@dataclass(frozen=True, slots=True)
class Revision:
    """一个已产出分钟攒着的修订。

    Attributes:
        merged: 并入了多少条迟到的成交 / 强平；只因缺口判定而重发的为 0。
        due_ms: 到这一刻重发；还没经过一次 `take_due`（不知道当前时刻）时为 None。
    """

    merged: int
    due_ms: int | None = None


Revisions = Mapping[int, Revision]
"""按分钟起点索引。"""

NO_REVISIONS: Final[Revisions] = MappingProxyType({})


def note(pending: Revisions, open_ms: int, *, merged: int) -> Revisions:
    """记下一个分钟需要重发；同一分钟的多次修订并成一条，窗口仍从第一次算起。"""
    before = pending.get(open_ms, Revision(merged=0))
    return MappingProxyType(
        {**pending, open_ms: Revision(merged=before.merged + merged, due_ms=before.due_ms)}
    )


def take_due(
    pending: Revisions, now_ms: int, *, window_ms: int, keep_from: int
) -> tuple[Revisions, Revisions]:
    """分成「继续等」与「该重发」两份，后者按时间升序。

    Args:
        keep_from: 早于它的分钟即将被丢弃（时钟一次走过好几分钟），不等窗口、立即重发。
    """
    waiting: dict[int, Revision] = {}
    due: dict[int, Revision] = {}
    for open_ms, revision in sorted(pending.items()):
        latest = now_ms + window_ms
        # 对时把时钟往回拨时，旧的到期时刻会落在很久以后：最多再等一个窗口
        due_ms = latest if revision.due_ms is None else min(revision.due_ms, latest)
        timed = Revision(merged=revision.merged, due_ms=due_ms)
        target = due if now_ms >= due_ms or open_ms < keep_from else waiting
        target[open_ms] = timed
    return MappingProxyType(waiting), MappingProxyType(due)
