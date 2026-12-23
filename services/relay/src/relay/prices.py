"""实时价的内存状态（P1 规格第 4 节）：每个标的只留最新一条，不落盘，重启后为空。

写入口与公开应用共享同一个 `PriceBoard`。所有方法只在事件循环线程里调用；
读路径拿到的是不可变的 `PriceTick`，内部字典只会被整体替换。
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import Final

from contract import PriceTick

__all__ = ["PRICE_BLOCK", "PriceBoard", "PriceBoardFullError", "PriceUpdate"]

# 签名用的 block 名（与发布器 `publish.PRICE_BLOCK` 一致）；它不是契约注册表里的块。
PRICE_BLOCK: Final = "price"


class PriceBoardFullError(Exception):
    """标的数量已达上限，新标的不再接收（内存有界）。"""


class PriceUpdate(StrEnum):
    ACCEPTED = "accepted"  # 成为该标的的最新价
    DUPLICATE = "duplicate"  # 与当前最新价完全相同（原样重发）
    STALE = "stale"  # 行情时刻比当前最新价更早（乱序到达）


class PriceBoard:
    def __init__(self, *, max_symbols: int) -> None:
        if max_symbols <= 0:
            raise ValueError("max_symbols 必须为正")
        self._max = max_symbols
        self._ticks: MappingProxyType[str, PriceTick] = MappingProxyType({})
        self._accepted_since_summary = 0
        self._last_summary_ms: int | None = None

    def __len__(self) -> int:
        return len(self._ticks)

    def get(self, symbol: str) -> PriceTick | None:
        return self._ticks.get(symbol)

    def snapshot(self) -> tuple[PriceTick, ...]:
        """当前全部最新价，按标的排序。"""
        return tuple(self._ticks[symbol] for symbol in sorted(self._ticks))

    def offer(self, tick: PriceTick) -> PriceUpdate:
        """尝试把 `tick` 记为最新价。

        行情时刻相同而价格不同时以后到的为准；更早的一律忽略，所以旧请求无法把价格改回去。

        Raises:
            PriceBoardFullError: 这是一个新标的，而标的数量已达上限。
        """
        current = self._ticks.get(tick.symbol)
        if current is None and len(self._ticks) >= self._max:
            raise PriceBoardFullError(f"标的数量已达上限 {self._max}")
        if current is not None:
            if current == tick:
                return PriceUpdate.DUPLICATE
            if tick.ts_ms < current.ts_ms:
                return PriceUpdate.STALE
        self._ticks = MappingProxyType({**self._ticks, tick.symbol: tick})
        self._accepted_since_summary += 1
        return PriceUpdate.ACCEPTED

    def take_summary(self, *, now_ms: int, interval_ms: int) -> int | None:
        """到了该打汇总日志的时候返回「上次汇总以来接受了多少条」并清零，否则返回 None。

        实时价每秒一条，逐条打 info 太吵；写入口用它每隔一段时间记一条汇总。
        """
        if self._accepted_since_summary == 0:
            return None
        if self._last_summary_ms is not None and now_ms - self._last_summary_ms < interval_ms:
            return None
        accepted = self._accepted_since_summary
        self._accepted_since_summary = 0
        self._last_summary_ms = now_ms
        return accepted
