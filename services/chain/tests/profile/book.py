"""造成交明细的小账本：给出每笔的方向与数量，成交前仓位由它推出来。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from chain.domain import HlFill, HlProfile, TakerSide
from chain.testing import NOW_MS, default_rules, make_fill, synthetic_address

__all__ = ["DAY", "HOUR", "MINUTE", "RULES", "A", "Book", "make_profile"]

RULES = default_rules().profiles
A = synthetic_address(0)
MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR


@dataclass(frozen=True, slots=True)
class Book:
    """一个标的上的连续成交；每次 `trade` 返回新账本。"""

    symbol: str = "BTC"
    position: float = 0.0
    fills: tuple[HlFill, ...] = ()
    first_tid: int = 1

    def trade(self, delta: float, ts_ms: int, pnl: float = 0.0, **fields: Any) -> Book:
        """成交 `delta`（正买负卖）；默认没有手续费。"""
        side: TakerSide = "buy" if delta > 0 else "sell"
        fill = make_fill(
            0, self.first_tid + len(self.fills), side, abs(delta), self.position,
            closed_pnl_usd=pnl, ts_ms=ts_ms, symbol=self.symbol, fee_usd=0.0,
        )  # fmt: skip
        fills = (*self.fills, replace(fill, **fields))
        return replace(self, position=round(self.position + delta, 9), fills=fills)

    def rounds(self, pnls: Sequence[float], *, start_ms: int, step_ms: int = HOUR) -> Book:
        """每个盈亏一个回合：开 1、平 1，间隔 `step_ms`。"""
        book = self
        for index, pnl in enumerate(pnls):
            at = start_ms + index * step_ms
            book = book.trade(1, at).trade(-1, at + step_ms // 2, pnl)
        return book


def make_profile(address: str = A, **overrides: Any) -> HlProfile:
    """一份画像；默认什么标签门槛都不到。"""
    fields: dict[str, Any] = {
        "address": address, "window_days": 30, "as_of_ms": NOW_MS, "rounds_n": 0,
        "win_rate_pct": None, "net_pnl_usd": 0.0, "vlm_usd": 0.0, "liq_n": 0, "maker_pct": None,
        "fills_n": 0, "tag": None, "rule_version": RULES.rule_version, "cursor_ms": NOW_MS,
        **overrides,
    }  # fmt: skip
    return HlProfile(**fields)
