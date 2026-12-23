"""动作序列的次序与保留范围：状态每分钟都要落库，只背还用得上的动作。"""

from __future__ import annotations

from collections.abc import Iterable

from chain.calc.hl.types import Move
from chain.rules.profiles import MoveRules

__all__ = ["move_order", "trimmed"]


def move_order(move: Move) -> tuple[int, int, str, int]:
    """处理次序：同一地址的最近一个动作总是排在最后，与成交分几批喂入无关。"""
    return move.last_ms, move.last_tid, move.address, move.first_tid


def trimmed(moves: Iterable[Move], rules: MoveRules) -> tuple[Move, ...]:
    """按 `move_order` 排好并去掉用不上的动作。

    留下的是：到了出事件门槛的、紧挨在它前面的 `recent_max` 条（事件的「近几次动作」，不论大小）、
    每个地址最近的 `recent_max + 1` 条（之后还可能并入成交或成为下一个事件的前文），以及还没确认的
    （确认时要靠它们判断实际仓位属于哪一个动作）。其余的不影响任何输出。
    """
    ordered = sorted(moves, key=move_order)
    by_address: dict[str, list[int]] = {}
    for index, move in enumerate(ordered):
        by_address.setdefault(move.address, []).append(index)
    kept: set[int] = set()
    for mine in by_address.values():
        kept.update(mine[-rules.recent_max - 1 :])
        for place, index in enumerate(mine):
            if ordered[index].traded_usd >= rules.min_usd:
                kept.update(mine[max(0, place - rules.recent_max) : place + 1])
            elif not ordered[index].confirmed:
                kept.add(index)
    return tuple(move for index, move in enumerate(ordered) if index in kept)
