"""逐笔走一遍成交，切出回合（规格 5.6）：纯函数，画像与按小时汇总共用。

仓位一律以成交明细自带的 `start_position_base` 为准，不自己累加：明细可能从中间开始（窗口起点之前
就有仓位、接口只保留最近 10,000 条），也可能中间缺一段（两次增量之间成交超过保留条数）。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import groupby
from types import MappingProxyType
from typing import Final

from chain.domain import HlFill, PositionSide

__all__ = [
    "UNKNOWN",
    "Carry",
    "Leg",
    "Walked",
    "carried_leg",
    "from_units",
    "is_perp_fill",
    "net_pnl_usd",
    "units",
    "walk",
]

_UNIT_DIGITS: Final = 9
"""仓位换成 1e-9 的整数单位再比较：接口的数量精度不超过 8 位小数，整数加减没有浮点误差。"""
_NON_PERP_PREFIXES: Final = ("@", "#", "+")


@dataclass(frozen=True, slots=True)
class Leg:
    """走到一半或走完的回合。

    Attributes:
        open_ms: 看不到开头为 None。
        close_ms: 还没平，或者中间断档、看不到是怎么平的，为 None。
        liq_ms: 最近一次自己被强平的成交；没有为 None。
        carried: 这个回合是从 `Carry` 接过来的，不是在这一段里第一次看见的。
    """

    symbol: str
    side: PositionSide
    open_ms: int | None
    close_ms: int | None = None
    net_pnl_usd: float = 0.0
    fills_n: int = 0
    liq_ms: int | None = None
    carried: bool = False


@dataclass(frozen=True, slots=True)
class Carry:
    """一个标的在这一段成交开始之前走到了哪里。

    Attributes:
        position: 上一笔之后的带符号仓位，整数单位；之前一笔都没见过为 None。
        leg: 还开着的回合；没有为 None。
    """

    position: int | None = None
    leg: Leg | None = None


UNKNOWN: Final = Carry()
"""之前什么都没见过。"""


@dataclass(frozen=True, slots=True)
class Walked:
    """走完一段成交的结果。

    Attributes:
        finished: 这一段里结束的回合，含断档的（`close_ms` 为 None）。
        going: 标的 → 走完之后还开着的回合。
        positions: 标的 → 最后一笔之后的仓位，整数单位。
    """

    finished: tuple[Leg, ...]
    going: Mapping[str, Leg]
    positions: Mapping[str, int | None]

    @property
    def closed(self) -> tuple[Leg, ...]:
        """看得到平仓的回合。"""
        return tuple(leg for leg in self.finished if leg.close_ms is not None)


@dataclass(frozen=True, slots=True)
class _Move:
    """一笔成交和它前后的仓位（整数单位，带符号）。"""

    fill: HlFill
    before: int
    after: int


def is_perp_fill(fill: HlFill) -> bool:
    """是不是永续成交；现货为 False，不参与画像。

    按官方文档的 `coin` 写法：现货是 `PURR/USDC` 或 `@{序号}`，结果类代币是 `#{编码}`（代币名
    `+{编码}`）；永续是裸的标的名，第三方部署的永续是 `{dex}:{标的}`，同样算永续。
    """
    return "/" not in fill.symbol and not fill.symbol.startswith(_NON_PERP_PREFIXES)


def units(value: float) -> int:
    """`repr` 还原出接口给的十进制写法，再换成整数单位。"""
    return int(Decimal(repr(value)).scaleb(_UNIT_DIGITS).to_integral_value())


def from_units(position: int) -> float:
    """整数单位换回币本位数量。"""
    return position / 10**_UNIT_DIGITS


def net_pnl_usd(fill: HlFill) -> float:
    """已实现盈亏 − 手续费；手续费缺失的按 0。"""
    return fill.closed_pnl_usd - (fill.fee_usd or 0.0)


def carried_leg(
    symbol: str, position: int, pnl_usd: float = 0.0, liq_ms: int | None = None
) -> Leg | None:
    """从上一段接过来的回合；仓位为 0 就没有。方向由仓位决定，开头不再记得。"""
    if position == 0:
        return None
    return Leg(symbol, _side(position), None, None, pnl_usd, 0, liq_ms, carried=True)


def walk(fills: Iterable[HlFill], carried: Mapping[str, Carry] = MappingProxyType({})) -> Walked:
    """按标的把成交切成回合。

    同一毫秒内按仓位首尾相接排（`tid` 是哈希，不代表先后），接不上的再按 `tid` 排序。中间缺了一段
    时：缺口之后仓位为 0 或方向相反，说明旧回合在缺口里平掉了；仍是同方向的当作同一个回合继续。

    Args:
        fills: 同一地址，顺序不限；现货与数量为 0 的不看。
        carried: 标的 → 这一段之前走到了哪里；没有列出的当作什么都没见过。
    """
    moves = [_move(fill) for fill in fills if is_perp_fill(fill)]
    ordered = sorted(
        (move for move in moves if move.before != move.after),
        key=lambda m: (m.fill.symbol, m.fill.ts_ms, m.fill.tid),
    )
    finished: list[Leg] = []
    ends = dict(carried)
    for symbol, group in groupby(ordered, key=lambda m: m.fill.symbol):
        position, current = ends.get(symbol, UNKNOWN).position, ends.get(symbol, UNKNOWN).leg
        for move in _in_position_order(group, position):
            current, done = _step(current, move)
            finished.extend(done)
            position = move.after
        ends[symbol] = Carry(position, current)
    return Walked(
        finished=tuple(finished),
        going={symbol: end.leg for symbol, end in ends.items() if end.leg is not None},
        positions={symbol: end.position for symbol, end in ends.items()},
    )


def _move(fill: HlFill) -> _Move:
    before, size = units(fill.start_position_base), units(fill.size_base)
    return _Move(fill, before, before + (size if fill.side == "buy" else -size))


def _in_position_order(moves: Iterable[_Move], position: int | None) -> list[_Move]:
    """一个标的的成交，时间升序；同一毫秒内的按仓位首尾相接。"""
    out: list[_Move] = []
    for _, group in groupby(moves, key=lambda m: m.fill.ts_ms):
        waiting = list(group)
        while waiting:
            chosen = _next_move(waiting, out[-1].after if out else position)
            waiting = [move for move in waiting if move is not chosen]
            out.append(chosen)
    return out


def _next_move(waiting: Sequence[_Move], position: int | None) -> _Move:
    """接着当前仓位的那一笔；有好几笔都接得上时，先走后面还有得接的。

    没有接得上的（第一笔，或前面缺了一段）就找链头：从这个仓位出发的比回到它的多。
    首尾成环、看不出链头时从 0 仓位开始。
    """
    if len(waiting) == 1:
        return waiting[0]
    starts = Counter(move.before for move in waiting)
    ends = Counter(move.after for move in waiting)
    options = (
        [move for move in waiting if move.before == position]
        or [move for move in waiting if starts[move.before] > ends[move.before]]
        or [move for move in waiting if move.before == 0]
        or waiting
    )
    return next((move for move in options if starts[move.after]), options[0])


def _step(current: Leg | None, move: _Move) -> tuple[Leg | None, tuple[Leg, ...]]:
    """走一笔成交；返回（进行中的回合，刚结束的回合）。

    反手的那一笔同时结束旧回合、开始新回合：已实现盈亏归旧回合，手续费按平掉与新开的数量分摊。
    """
    fill = move.fill
    lost: tuple[Leg, ...] = ()
    if current is not None and (move.before == 0 or _side(move.before) != current.side):
        lost, current = (current,), None
    if move.before == 0:
        opened = Leg(fill.symbol, _side(move.after), fill.ts_ms)
        return _add(opened, fill, net_pnl_usd(fill)), lost
    leg = current or Leg(fill.symbol, _side(move.before), None)
    if move.after == 0:
        closed = _add(leg, fill, net_pnl_usd(fill))
        return None, (*lost, replace(closed, close_ms=fill.ts_ms))
    if _side(move.after) == leg.side:
        return _add(leg, fill, net_pnl_usd(fill)), lost
    fee = fill.fee_usd or 0.0
    closing_fee = fee * abs(move.before) / abs(move.after - move.before)
    closed = _add(leg, fill, fill.closed_pnl_usd - closing_fee)
    opened = Leg(fill.symbol, _side(move.after), fill.ts_ms, None, closing_fee - fee, 1)
    return opened, (*lost, replace(closed, close_ms=fill.ts_ms))


def _side(position: int) -> PositionSide:
    return "long" if position > 0 else "short"


def _add(leg: Leg, fill: HlFill, pnl_usd: float) -> Leg:
    return replace(
        leg,
        net_pnl_usd=leg.net_pnl_usd + pnl_usd,
        fills_n=leg.fills_n + 1,
        liq_ms=fill.ts_ms if fill.liq_user == fill.address else leg.liq_ms,
    )
