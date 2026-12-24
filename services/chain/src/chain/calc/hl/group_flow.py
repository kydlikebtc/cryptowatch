"""群体净仓位的变化拆成两部分：自己加减仓、追踪范围变化（P6 规格 1.5、4.2）。

对窗口两头任一头在群体里的每个地址：

- 自己加减仓 = 现在的仓位 − 窗口起点的仓位（起点取仓位变动表里窗口内第一次变化之前的数量）；
- 追踪范围变化 = 计入群体的数量之差 − 自己加减仓。新纳入追踪的户带来的仓位、标签变化与鲸标记变化、
  仓位过期或降到冷层不再计入，都落在这里；说不清是窗口内还是窗口前发生的那一步变化也归在这里
  （很久才查一次的冷层，或跨过停机的两次查询之间）：宁可少算加减仓，不把旧账算成刚刚的买卖。

两部分之和恒等于群体净仓位的变化。被强平也是这个地址自己的仓位变了，算在加减仓里。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.hl._units import show_size
from chain.calc.hl.group_ledger import (
    GroupLedger,
    LedgerLimits,
    MemberSpan,
    segment_at,
    window_known,
)
from chain.domain import PositionEdge, TrackedPosition
from contract import HL_GROUPS, GroupFlow, HlGroup, TagGroup

__all__ = ["FLOW_WINDOWS_H", "NO_FLOWS", "GroupFlows", "group_flow", "with_flows"]

FLOW_WINDOWS_H: Final = (1, 24)
"""契约固定的两个窗口。"""


@dataclass(frozen=True, slots=True)
class GroupFlows:
    """两个窗口的净变化；算不出的窗口为 None，不是 0。"""

    h1: Mapping[HlGroup, GroupFlow] | None = None
    h24: Mapping[HlGroup, GroupFlow] | None = None


NO_FLOWS: Final = GroupFlows()
"""两个窗口都还算不出。"""


@dataclass(frozen=True, slots=True)
class _Path:
    """一个地址在窗口里走过的路。

    Attributes:
        seen: 窗口起点时我们以为它有多少；那时还没追踪它的，取追踪之后第一次看到的仓位。
        base: 从多少起算它自己加减仓。通常就是 `seen`；第一次变化说不清发生在起点哪一边时，
            取变化之后的数量，那一步归到追踪范围变化，不冒充加减仓。
        end: 现在的仓位，不论还计不计入群体。
        moved: 窗口内有没有说得清时刻的变化。
    """

    seen: float
    base: float
    end: float
    moved: bool


def _blind(ledger: GroupLedger, since_ms: int, limits: LedgerLimits) -> frozenset[tuple[str, int]]:
    """跨过窗口起点、又说不清发生在哪一边的变化：（地址, 发现时刻）。

    起点那一刻的上一次查询不算旧、也不在停机之前的，变化多半就在起点之后，照常算。
    """
    segment = segment_at(ledger, since_ms)
    watched_from = since_ms if segment is None else segment[0]
    return frozenset(
        (gap.address, gap.seen_ms)
        for gap in ledger.gaps
        if gap.known_ms < since_ms < gap.seen_ms
        and (since_ms - gap.known_ms > limits.late_ms or gap.known_ms < watched_from)
    )


def _path(last_seen: float, size: float | None, edge: PositionEdge | None, *, blind: bool) -> _Path:
    """`last_seen` 是登记里最后一次看到的仓位；`size` 是快照里的，不在快照里为 None。"""
    if edge is None:
        held = last_seen if size is None else size
        return _Path(held, held, held, moved=False)
    end = edge.last_new if size is None else size
    return _Path(
        edge.first_prev,
        edge.first_new if blind else edge.first_prev,
        end,
        moved=edge.n > int(blind),
    )


def _group(
    group: HlGroup, by_address: Mapping[str, Sequence[MemberSpan]], paths: Mapping[str, _Path],
    since_ms: int,
) -> GroupFlow:  # fmt: skip
    traded: list[float] = []
    enrolled: list[float] = []
    traded_n = 0
    for address, spans in by_address.items():
        mine = [span for span in spans if span.belongs(group)]
        if not mine:
            continue
        path = paths[address]
        traded_n += path.moved
        was_in = any(span.covers(since_ms) for span in mine)
        is_in = any(span.to_ms is None for span in mine)
        if not was_in and not is_in:
            continue  # 中途来过又走了：对净仓位没有影响，只计户数
        own = path.end - path.base
        counted = (path.end if is_in else 0.0) - (path.seen if was_in else 0.0)
        traded.append(own)
        enrolled.append(counted - own)
    return GroupFlow(
        traded_net_btc=show_size(math.fsum(traded)) + 0.0,  # 加 0.0：不输出 −0
        enrolled_net_btc=show_size(math.fsum(enrolled)) + 0.0,
        traded_n=traded_n,
    )


def group_flow(
    ledger: GroupLedger,
    positions: Sequence[TrackedPosition],
    edges: Sequence[PositionEdge],
    *,
    since_ms: int,
    now_ms: int,
    limits: LedgerLimits,
) -> Mapping[HlGroup, GroupFlow] | None:
    """五个群体在 `(since_ms, now_ms]` 的净变化；窗口算不出时为 None。

    Args:
        ledger: 已登记过本轮。
        positions: 本轮快照的全部仓位，**含过期的**（过期的不计入群体，但知道它没有卖出）。
        edges: 窗口内变过仓位的地址；多给的地址不影响结果。
    """
    if not window_known(ledger, since_ms, now_ms):
        return None
    by_address: dict[str, list[MemberSpan]] = {}
    for span in ledger.spans:
        if span.to_ms is None or span.to_ms > since_ms:
            by_address.setdefault(span.address, []).append(span)
    sizes = {row.position.address: row.position.size_base for row in positions}
    edge_of = {edge.address: edge for edge in edges}
    blind = _blind(ledger, since_ms, limits)

    def path(address: str) -> _Path:
        edge = edge_of.get(address)
        unclear = edge is not None and (address, edge.first_ms) in blind
        return _path(by_address[address][-1].size, sizes.get(address), edge, blind=unclear)

    paths = {address: path(address) for address in by_address}
    return {group: _group(group, by_address, paths, since_ms) for group in HL_GROUPS}


def with_flows(groups: Sequence[TagGroup], flows: GroupFlows) -> tuple[TagGroup, ...]:
    """把两个窗口的净变化填进各群体；算不出的保持 null。"""
    return tuple(
        group.model_copy(
            update={
                "flow_1h": None if flows.h1 is None else flows.h1[group.tag],
                "flow_24h": None if flows.h24 is None else flows.h24[group.tag],
            }
        )
        for group in groups
    )
