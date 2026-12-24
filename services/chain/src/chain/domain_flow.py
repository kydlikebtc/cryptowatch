"""领域类型 · 群体净变化要用的两样东西（P6 规格 4.2）。经 `chain.domain` 再导出。

仓位变化只在数量变了时才有一行，时刻是**发现**的时刻；真正买卖发生在上一次查询与这一次之间的某一刻。
窗口起点落在两者之间、而上一次查询又太旧时，这笔变化算不算窗口内的就说不清，`PollGap` 记的就是它。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["PollGap", "PositionEdge"]


@dataclass(frozen=True, slots=True)
class PositionEdge:
    """一个地址在某段时间里的首末两次仓位变化（由 `hl_position_changes` 汇总，不落库）。

    Attributes:
        first_ms: 第一次变化被发现的时刻。
        first_prev, first_new: 第一次变化前后的带符号仓位；前者就是这段时间开始时手上的仓位。
        last_new: 最后一次变化之后的带符号仓位。
        n: 变化的次数。
    """

    address: str
    first_ms: int
    first_prev: float
    first_new: float
    last_new: float
    n: int


@dataclass(frozen=True, slots=True)
class PollGap:
    """一次「数量变了」的查询，与它之前那次查询相隔多久。

    Attributes:
        known_ms: 上一次成功查询的时刻。
        seen_ms: 发现变化的时刻，等于对应 `HlPositionChange.ts_ms`。
    """

    address: str
    known_ms: int
    seen_ms: int
