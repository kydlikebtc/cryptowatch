"""动向判定：成交流 + 缓存仓位 → 开 / 加 / 减 / 平 / 反手（规格 5.6）。

两条容易踩错的事实，合并与确认都按它们写：
- 接口的成交编号是买卖双方委托号的散列：同一毫秒内按编号排出来的次序与真实先后无关，所以同一毫秒的
  同向成交按「买入越买越多、卖出越卖越少」取末端仓位，再用成交合计倒推起点。
- 缓存仓位可能不准：预测与实际相差过大时，不只末端取实际值，起点也由「实际 − 成交合计」倒推，
  否则会出现「开仓 10 枚、持仓 110 枚」这种自相矛盾的事件。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Final

from chain.calc.hl._moves_keep import trimmed
from chain.calc.hl._units import HOUR_MS, SIZE_EPS, positive, show_price, show_size, usd_m
from chain.calc.hl.types import Move, MoverIdentity, MovesState
from chain.domain import (
    HlAccountState,
    HlPosition,
    HlTrackedTrade,
    HlTrade,
    MoveAction,
    PositionSide,
    TakerSide,
)
from chain.rules import ProfileRules
from chain.rules.profiles import MoveRules
from common.logging import get_logger
from contract import RecentMove, SmartEvent, addr_id, addr_short, hl_event_id

__all__ = [
    "classify_move",
    "confirm_moves",
    "initial_moves_state",
    "step_moves",
    "to_smart_events",
    "tracked_trades",
]

_log = get_logger(__name__)

_SECOND_MS: Final = 1_000
_PCT: Final = 100.0
_EVENT_TAGS: Final = ("smart", "weak")


def classify_move(prev_size: float, new_size: float) -> MoveAction:
    """由变化前后的带符号仓位判定动作：从 0 开仓、到 0 平仓、穿过 0 反手、其余加 / 减。

    绝对值小于 1e-9 视为 0（浮点残差）。

    Raises:
        ValueError: 前后相同（没有变化）。
    """
    if abs(new_size - prev_size) < SIZE_EPS:
        raise ValueError(f"仓位没有变化: {prev_size} → {new_size}")
    if abs(prev_size) < SIZE_EPS:
        return "open"
    if abs(new_size) < SIZE_EPS:
        return "close"
    if prev_size * new_size < 0:
        return "flip"
    return "add" if abs(new_size) > abs(prev_size) else "reduce"


def _signed(side: TakerSide, size: float) -> float:
    return size if side == "buy" else -size


def tracked_trades(trade: HlTrade, sizes: Mapping[str, float]) -> tuple[HlTrackedTrade, ...]:
    """一笔公开成交里被追踪的一方或双方（买方在前）；都没有被追踪为空。

    Args:
        sizes: **只含被追踪地址**：地址 → 这笔成交之前的带符号仓位（没有仓位为 0）。
            买卖双方是同一地址时仓位不变，返回空。
    """
    if trade.buyer == trade.seller:
        return ()

    def one(address: str, side: TakerSide) -> HlTrackedTrade:
        prev = sizes[address]
        return HlTrackedTrade(
            tid=trade.tid,
            address=address,
            symbol=trade.symbol,
            ts_ms=trade.ts_ms,
            side=side,
            action=classify_move(prev, prev + _signed(side, trade.size_base)),
            size_base=trade.size_base,
            price=trade.price,
            prev_size_base=prev,
        )

    parties: tuple[tuple[str, TakerSide], ...] = ((trade.buyer, "buy"), (trade.seller, "sell"))
    return tuple(one(address, side) for address, side in parties if address in sizes)


def initial_moves_state(rules: ProfileRules) -> MovesState:
    """空状态，`cursor_ms = 0`。"""
    return MovesState(rule_version=rules.rule_version, cursor_ms=0, moves=())


# ---------------------------------------------------------------- 合并


def _diff_pct(predicted: float, actual: float) -> float:
    """预测与实际相差实际值的百分之几；实际为 0 而预测不为 0 算 100。"""
    gap = abs(predicted - actual)
    if gap < SIZE_EPS:
        return 0.0
    return _PCT if abs(actual) < SIZE_EPS else gap / abs(actual) * _PCT


def _backed_out(end: float, signed: float) -> float:
    """由末端仓位与成交合计倒推起点；浮点残差归零。"""
    start = end - signed
    return 0.0 if abs(start) < SIZE_EPS else start


def _start_size(start: float, end: float, signed: float, tolerance_pct: float) -> float:
    """起点仓位：与末端在容差内对得上、且方向不矛盾就沿用，否则倒推。"""
    agrees = _diff_pct(start + signed, end) <= tolerance_pct and (end - start) * signed > 0
    return start if agrees else _backed_out(end, signed)


def _new_move(trade: HlTrackedTrade) -> Move:
    return Move(
        address=trade.address,
        first_tid=trade.tid,
        taker_dir=trade.side,
        first_ms=trade.ts_ms,
        last_ms=trade.ts_ms,
        prev_size=trade.prev_size_base,
        new_size=trade.new_size_base,
        traded_base=trade.size_base,
        traded_usd=trade.size_base * trade.price,
        last_tid=trade.tid,
    )


def _merged(move: Move, trade: HlTrackedTrade, tolerance_pct: float) -> Move:
    traded = move.traded_base + trade.size_base
    signed = _signed(move.taker_dir, traded)
    if trade.ts_ms == move.last_ms:
        furthest = max if move.taker_dir == "buy" else min
        end = furthest(move.new_size, trade.new_size_base)
        start = _backed_out(end, signed)
    else:
        end = trade.new_size_base
        start = _start_size(move.prev_size, end, signed, tolerance_pct)
    return replace(
        move,
        last_ms=trade.ts_ms,
        last_tid=trade.tid,
        prev_size=start,
        new_size=end,
        traded_base=traded,
        traded_usd=move.traded_usd + trade.size_base * trade.price,
        confirmed=False,
        leverage=None,
        entry_px=None,
        liq_px=None,
    )


def _pending(state: MovesState, trades: Sequence[HlTrackedTrade]) -> list[HlTrackedTrade]:
    """还没处理过的成交，按 `(ts_ms, tid, address)` 升序。"""
    seen = set(state.cursor_keys)
    fresh = [
        t
        for t in trades
        if t.ts_ms > state.cursor_ms
        or (t.ts_ms == state.cursor_ms and (t.tid, t.address) not in seen)
    ]
    return sorted(fresh, key=lambda t: (t.ts_ms, t.tid, t.address))


def _absorb(moves: Sequence[Move], trades: Sequence[HlTrackedTrade], cfg: MoveRules) -> list[Move]:
    """逐笔并入：能与该地址最近一个动作（`moves` 里排在最后的）合并就合并，否则新开一个。"""
    by_key = {(m.address, m.first_tid): m for m in moves}
    latest = {m.address: m for m in moves}
    for trade in trades:
        last = latest.get(trade.address)
        joins = (
            last is not None
            and last.taker_dir == trade.side
            and trade.ts_ms - last.last_ms <= cfg.merge_window_s * _SECOND_MS
        )
        move = _merged(last, trade, cfg.mismatch_pct) if last and joins else _new_move(trade)
        by_key[(move.address, move.first_tid)] = latest[move.address] = move
    return list(by_key.values())


def step_moves(
    state: MovesState,
    trades: Sequence[HlTrackedTrade],
    watch: Mapping[str, MoverIdentity],
    *,
    now_ms: int,
    window_h: float,
    rules: ProfileRules,
) -> MovesState:
    """把新成交并入动作序列；早于 `state.cursor_ms` 的跳过，所以可以安全地重复投喂。

    同一地址、同方向、与上一笔相隔不超过 `moves.merge_window_s` 的并进同一个动作（成交合并后重新
    变成未确认），否则新开一个。丢掉 `last_ms` 早于 `now_ms − window_h` 小时的动作，以及不影响任何
    输出的小额动作（见 `_moves_keep.trimmed`）。成交分几批喂入不影响结果。

    Args:
        trades: 按 `(ts_ms, tid, address)` 升序。
        watch: 有资格出事件的地址；其余地址的成交忽略。
    """
    pending = _pending(state, trades)
    cursor_ms = pending[-1].ts_ms if pending else state.cursor_ms
    keys = {(t.tid, t.address) for t in pending if t.ts_ms == cursor_ms}
    if cursor_ms == state.cursor_ms:
        keys |= set(state.cursor_keys)
    since_ms = now_ms - window_h * HOUR_MS
    moves = _absorb(state.moves, [t for t in pending if t.address in watch], rules.moves)
    return replace(
        state,
        cursor_ms=cursor_ms,
        cursor_keys=tuple(sorted(keys)),
        moves=trimmed((m for m in moves if m.last_ms >= since_ms), rules.moves),
    )


# ---------------------------------------------------------------- 确认


def _settled(move: Move, position: HlPosition | None, tolerance_pct: float) -> Move:
    """用实际仓位定下一个动作；偏差超过容差时记日志。"""
    actual = 0.0 if position is None else position.size_base
    signed = _signed(move.taker_dir, move.traded_base)
    start = _start_size(move.prev_size, actual, signed, tolerance_pct)
    diff_pct = _diff_pct(move.new_size, actual)
    if diff_pct > tolerance_pct:
        _log.warning("hl_move_mismatch", address=move.address, first_tid=move.first_tid,
                     predicted=move.new_size, actual=actual, diff_pct=round(diff_pct, 2),
                     traded=signed, prev_predicted=move.prev_size, prev_used=start)  # fmt: skip
    return replace(
        move,
        prev_size=start,
        new_size=actual,
        confirmed=True,
        leverage=None if position is None else positive(position.leverage),
        entry_px=None if position is None else positive(position.entry_price),
        liq_px=None if position is None else positive(position.liq_price),
    )


def confirm_moves(
    state: MovesState, account: HlAccountState, symbol: str, rules: ProfileRules
) -> MovesState:
    """用一次轮询结果确认该地址 `last_ms ≤ account.ts_ms` 的未确认动作。

    最近一个动作的 `new_size` 改成实际仓位并补上杠杆、整仓均价、强平价；更早的只标为已确认。
    预测与实际相差超过 `moves.mismatch_pct`% 时**以实际为准**并记日志（带两个数值），`prev_size`
    同时改为「实际 − 成交合计」，动作按它重新归类。该地址没有未确认动作时原样返回。
    """
    pending = [
        m
        for m in state.moves
        if m.address == account.address and not m.confirmed and m.last_ms <= account.ts_ms
    ]
    if not pending:
        return state
    position = next((p for p in account.positions if p.symbol == symbol), None)
    actual = 0.0 if position is None else position.size_base
    # 同一毫秒里先买后卖会留下两个「最近」的动作，先后不可考：取预测末端更接近实际的那个。
    newest = max(pending, key=lambda m: (m.last_ms, -abs(m.new_size - actual), m.first_tid))
    done = {m.first_tid: replace(m, confirmed=True) for m in pending}
    done[newest.first_tid] = _settled(newest, position, rules.moves.mismatch_pct)
    return replace(
        state,
        moves=tuple(
            done.get(m.first_tid, m) if m.address == account.address else m for m in state.moves
        ),
    )


# ---------------------------------------------------------------- 对外事件


def _side_of(move: Move) -> PositionSide:
    """动作后的持仓方向；平仓为被平掉的方向。"""
    size = move.prev_size if abs(move.new_size) < SIZE_EPS else move.new_size
    return "long" if size > 0 else "short"


def _recent(move: Move) -> RecentMove:
    return RecentMove(
        ts_ms=move.last_ms,
        action=classify_move(move.prev_size, move.new_size),
        side=_side_of(move),
        delta_btc=show_size(move.traded_base),
    )


def _event(move: Move, identity: MoverIdentity, earlier: Sequence[Move]) -> SmartEvent:
    price = move.traded_usd / move.traded_base
    position = abs(move.new_size)
    return SmartEvent(
        id=hl_event_id(move.address, move.first_tid),
        ts_ms=move.last_ms,
        addr_id=addr_id(move.address),
        addr_short=addr_short(move.address),
        tag=identity.tag,
        is_whale=identity.is_whale,
        action=classify_move(move.prev_size, move.new_size),
        side=_side_of(move),
        delta_btc=show_size(move.traded_base),
        delta_usd_m=usd_m(move.traded_usd),
        pos_btc=show_size(position),
        pos_usd_m=usd_m(position * price),
        price=show_price(price),
        leverage=move.leverage,
        entry_px=move.entry_px,
        liq_px=move.liq_px,
        confirmed=move.confirmed,
        recent=tuple(_recent(m) for m in earlier),
        d7=identity.d7,
    )


def to_smart_events(
    state: MovesState,
    watch: Mapping[str, MoverIdentity],
    *,
    now_ms: int,
    window_h: float,
    max_events: int,
    rules: ProfileRules,
) -> tuple[SmartEvent, ...]:
    """对外的动向事件：按 `ts_ms` 降序、同刻按 id 升序，至多 `max_events` 条。

    只为 `watch` 里 `smart` / `weak` 标签或鲸标记的地址出，且变动名义额 ≥ `moves.min_usd`；
    `delta_btc` 取成交数量合计（反手即旧仓与新仓之和）；`recent` 取该地址更早的动作（不论大小），
    至多 `moves.recent_max` 条。地址在这里换成 `addr_id` / `addr_short`。

    Args:
        window_h, max_events: 取 `hl_calc_v1.json` 的 `events.window_h` / `events.max_smart`。
    """
    cfg = rules.moves
    since_ms = now_ms - window_h * HOUR_MS
    history: dict[str, list[Move]] = {}
    events: list[SmartEvent] = []
    for move in state.moves:
        earlier = history.setdefault(move.address, [])
        identity = watch.get(move.address)
        if (
            identity is not None
            and (identity.is_whale or identity.tag in _EVENT_TAGS)
            and move.last_ms >= since_ms
            and move.traded_usd >= cfg.min_usd
        ):
            events.append(_event(move, identity, earlier[: -cfg.recent_max - 1 : -1]))
        earlier.append(move)
    return tuple(sorted(events, key=lambda e: (-e.ts_ms, e.id))[:max_events])
