"""成交明细折成按小时的汇总，以及从汇总里读出一个窗口的统计（P6 规格 4.4）：纯函数。

窗口起点是整点，或者落在明细里（7 天窗口总是这样），与直接用明细算的结果相同（浮点求和的次序除外）。
小时行切不开，起点落在一小时中间时按最近的整点算；画像服务总是取整点，不会走到这一步。
例外是窗口里头一毫秒就有好几笔：汇总记得它们之前的仓位、接着排，明细从窗口起点取、只能猜链头，
排出来的先后可能不同。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import groupby

from chain.domain import FOLD_HOUR_MS, FillHistory, HlFill, HlFillHour
from chain.profile.walk import (
    UNKNOWN,
    Carry,
    carried_leg,
    from_units,
    is_perp_fill,
    units,
    walk,
)

__all__ = ["Unfolded", "fold_hours", "unfold"]


@dataclass(frozen=True, slots=True)
class Unfolded:
    """汇总在一个窗口里的部分。

    Attributes:
        rounds_n, wins_n, net_pnl_usd: 在汇总里平掉的回合；跨过窗口起点的只计起点之后的盈亏。
        liq_n: 汇总里已经结束、窗口内出现过自己被强平的回合。
        carried: 标的 → 汇总结束时走到了哪里，接着走明细用。
    """

    fills_n: int
    vlm_usd: float
    maker_usd: float
    rounds_n: int
    wins_n: int
    net_pnl_usd: float
    liq_n: int
    carried: Mapping[str, Carry]


@dataclass(frozen=True, slots=True)
class _Running:
    """汇总里走到一半的回合。"""

    pnl_usd: float = 0.0
    liq: bool = False


# ---------------------------------------------------------------- 折叠


def fold_hours(history: FillHistory) -> tuple[HlFillHour, ...]:
    """把 `history.fills` 折成小时行，按 `(hour_ms, symbol)` 升序；现货成交不进汇总。

    Args:
        history: 已有的汇总，与紧接在它后面的**全部**明细；末尾必须停在整点上，否则最后一小时会分在
            两次折叠里。
    """
    perps = sorted(
        (fill for fill in history.fills if is_perp_fill(fill)),
        key=lambda f: (f.symbol, f.ts_ms, f.tid),
    )
    carried = _ends(history.hours)
    rows: list[HlFillHour] = []
    for symbol, group in groupby(perps, key=lambda f: f.symbol):
        carry = carried.get(symbol, UNKNOWN)
        for hour_ms, batch in groupby(group, key=lambda f: f.ts_ms // FOLD_HOUR_MS * FOLD_HOUR_MS):
            row, carry = _fold_one(symbol, hour_ms, tuple(batch), carry)
            rows.append(row)
    return tuple(sorted(rows, key=lambda r: (r.hour_ms, r.symbol)))


def _ends(hours: Sequence[HlFillHour]) -> dict[str, Carry]:
    """每个标的最后一行之后走到了哪里；盈亏各行自己记着，这里从 0 起。"""
    last = {row.symbol: units(row.end_position_base) for row in hours}
    return {symbol: Carry(end, carried_leg(symbol, end)) for symbol, end in last.items()}


def _fold_one(
    symbol: str, hour_ms: int, fills: tuple[HlFill, ...], carry: Carry
) -> tuple[HlFillHour, Carry]:
    walked = walk(fills, {symbol: carry})
    going, position = walked.going.get(symbol), walked.positions[symbol] or 0
    head = next((leg for leg in walked.finished if leg.carried), None)
    own = [leg for leg in walked.finished if not leg.carried]
    closed = [leg for leg in own if leg.close_ms is not None]
    row = HlFillHour(
        symbol=symbol,
        hour_ms=hour_ms,
        fills_n=len(fills),
        vlm_usd=sum(f.price * f.size_base for f in fills),
        maker_usd=sum(f.price * f.size_base for f in fills if not f.crossed),
        end_position_base=from_units(position),
        rounds_n=len(closed),
        wins_n=sum(leg.net_pnl_usd > 0 for leg in closed),
        rounds_pnl_usd=sum(leg.net_pnl_usd for leg in closed),
        rounds_liq_n=sum(leg.liq_ms is not None for leg in own),
    )
    if head is None and going is not None and going.carried:
        row = replace(
            row, head="open", head_pnl_usd=going.net_pnl_usd, head_liq=going.liq_ms is not None
        )
    elif going is not None:
        row = replace(row, tail_pnl_usd=going.net_pnl_usd, tail_liq=going.liq_ms is not None)
    if head is not None:
        row = replace(
            row, head="lost" if head.close_ms is None else "closed",
            head_pnl_usd=head.net_pnl_usd, head_liq=head.liq_ms is not None,
        )  # fmt: skip
    return row, Carry(walked.positions[symbol], carried_leg(symbol, position))


# ---------------------------------------------------------------- 展开


def unfold(hours: Sequence[HlFillHour], since_ms: int) -> Unfolded:
    """窗口 `[since_ms, 汇总结束)` 的统计。

    Args:
        hours: 同一地址，按 `(hour_ms, symbol)` 升序。窗口之前的行可以多给：只用来给起点时还开着的
            回合攒盈亏，与「短窗口的回合要算上起点之前的盈亏」是同一个口径。
    """
    first_ms = since_ms - FOLD_HOUR_MS // 2
    counted = [row for row in hours if row.hour_ms >= first_ms]
    by_symbol = sorted(hours, key=lambda r: (r.symbol, r.hour_ms))
    parts = [
        _unfold_symbol(symbol, tuple(rows), first_ms, since_ms)
        for symbol, rows in groupby(by_symbol, key=lambda r: r.symbol)
    ]
    return Unfolded(
        fills_n=sum(row.fills_n for row in counted),
        vlm_usd=sum(row.vlm_usd for row in counted),
        maker_usd=sum(row.maker_usd for row in counted),
        rounds_n=sum(row.rounds_n for row in counted) + sum(part.rounds_n for part in parts),
        wins_n=sum(row.wins_n for row in counted) + sum(part.wins_n for part in parts),
        net_pnl_usd=sum(row.rounds_pnl_usd for row in counted)
        + sum(part.net_pnl_usd for part in parts),
        liq_n=sum(row.rounds_liq_n for row in counted) + sum(part.liq_n for part in parts),
        carried={part.symbol: part.carry for part in parts},
    )


@dataclass(frozen=True, slots=True)
class _Spanning:
    """一个标的上跨小时的回合；一小时之内开平的不在里面。"""

    symbol: str
    rounds_n: int
    wins_n: int
    net_pnl_usd: float
    liq_n: int
    carry: Carry


def _unfold_symbol(
    symbol: str, rows: tuple[HlFillHour, ...], first_ms: int, since_ms: int
) -> _Spanning:
    running = _Running()
    closed: list[float] = []
    liq_n = 0
    for row in rows:
        counted = row.hour_ms >= first_ms
        if row.head is not None:
            running = _Running(
                running.pnl_usd + row.head_pnl_usd, running.liq or (counted and row.head_liq)
            )
        if row.head == "closed" and counted:
            closed.append(running.pnl_usd)
        if row.head in ("closed", "lost"):
            liq_n += running.liq
        if row.head != "open":
            running = _Running(row.tail_pnl_usd, counted and row.tail_liq)
    end = units(rows[-1].end_position_base)
    liq_ms = since_ms if running.liq else None
    return _Spanning(
        symbol=symbol,
        rounds_n=len(closed),
        wins_n=sum(pnl > 0 for pnl in closed),
        net_pnl_usd=sum(closed),
        liq_n=liq_n,
        carry=Carry(end, carried_leg(symbol, end, running.pnl_usd, liq_ms)),
    )
