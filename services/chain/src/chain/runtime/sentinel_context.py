"""给哨兵事件附上行情侧最近一轮的上下文句（P6 规格 4.3）。事件写入后不回改。"""

from __future__ import annotations

from typing import Final

from chain.marketdb import ContextReader
from chain.runtime.tuning import MINUTE_MS
from common.logging import get_logger

__all__ = ["MarketContext"]

_log = get_logger(__name__)
_AHEAD_MS: Final = MINUTE_MS
"""行情侧那一轮可以比本轮的开始时刻晚一点（本轮算 HL 块要花时间）；再晚就是时钟跳过，说不清新旧。"""


class MarketContext:
    """读一句、判过期；没有、读不到、过期都是 None，从不抛异常。"""

    def __init__(self, reader: object, max_age_ms: int) -> None:
        """`reader` 是行情库读取器；它不会读上下文句时恒为 None。"""
        self._reader = reader if isinstance(reader, ContextReader) else None
        self._max_age_ms = max_age_ms
        self._status: str | None = None

    def line(self, now_ms: int) -> str | None:
        """本轮的事件该附的那句话。"""
        try:
            note = None if self._reader is None else self._reader.sentinel_context()
        except Exception as exc:  # 附带的一句话不许拖累哨兵
            _log.exception("market_context_failed", error=type(exc).__name__)
            note = None
        age_ms = None if note is None else now_ms - note.ts_ms
        line = None if note is None or note.line is None else note.line.strip() or None
        if age_ms is None:
            status = "missing"
        elif not -_AHEAD_MS <= age_ms <= self._max_age_ms:
            status, line = "stale", None
        else:
            status = "empty" if line is None else "ok"
        if status != self._status:  # 临近清算档位时每一轮都有候选，只在变化时写日志
            _log.info(
                "market_context_status", status=status, before=self._status, now_ms=now_ms,
                age_ms=age_ms, max_age_ms=self._max_age_ms,
            )  # fmt: skip
            self._status = status
        return line
