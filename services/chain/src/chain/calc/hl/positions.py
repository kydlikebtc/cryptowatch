"""一次轮询的落地：最新状态与仓位变化（规格 5.4）。"""

from __future__ import annotations

from chain.calc.hl._units import SIZE_EPS
from chain.domain import ChangeCause, HlAccountState, HlPositionChange, HlPositionCur

__all__ = ["diff_position", "to_position_cur"]


def to_position_cur(state: HlAccountState, symbol: str) -> HlPositionCur:
    """账户状态 → `hl_positions_cur` 的一行；该标的没有仓位时 `position` 为 None。"""
    return HlPositionCur(
        address=state.address,
        symbol=symbol,
        ts_ms=state.ts_ms,
        position=next((p for p in state.positions if p.symbol == symbol), None),
        account_value_usd=state.account_value_usd,
        total_ntl_usd=state.total_ntl_usd,
        maint_margin_usd=state.maint_margin_usd,
        withdrawable_usd=state.withdrawable_usd,
        n_positions=state.n_positions,
    )


def diff_position(
    prev: HlPositionCur | None, cur: HlPositionCur, *, mark_price: float, cause: ChangeCause
) -> HlPositionChange | None:
    """两次状态之间的仓位变化；数量没变（相差不超过 1e-9）为 None。

    `prev` 为 None（第一次见到该地址）时没有「变化」可言，返回 None——否则启动时的首轮普查会被
    当成几千笔加仓。
    """
    if prev is None or abs(cur.size_base - prev.size_base) <= SIZE_EPS:
        return None
    position = cur.position
    return HlPositionChange(
        ts_ms=cur.ts_ms,
        address=cur.address,
        symbol=cur.symbol,
        prev_size=prev.size_base,
        new_size=cur.size_base,
        entry_price=None if position is None else position.entry_price,
        liq_price=None if position is None else position.liq_price,
        mark_price=mark_price,
        account_value_usd=cur.account_value_usd,
        cause=cause,
    )
