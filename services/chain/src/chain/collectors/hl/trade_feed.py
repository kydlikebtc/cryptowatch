"""成交流的去重与断线缺口（纯状态机，不碰网络与时钟）。

端口约定：每次重连后先产出一个 `StreamGap`，再继续产出成交。缺口取「断线前最后一笔成交」到
「重新订阅成功」，宁可报宽，不去猜中间到底漏没漏。

HL 在每次订阅后会先推一份最近约 30 笔成交的快照（官方文档：重连期间漏掉的数据在重连时的快照里），
所以缺口之后紧接着的是快照里没见过的那些成交：短暂断线多半一笔不丢。快照与断线前接不接得上记进日志，
排障时据此判断这次断线有没有真的丢成交。

迟到的成交（时刻早于已产出的最后一笔）照样产出、不丢弃：下游按成交量累加仓位，丢一笔比乱序更糟。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from typing import Final

from chain.domain import HlTrade, StreamGap
from common.logging import get_logger

__all__ = ["TradeFeed"]

_log = get_logger(__name__)
_SEEN_MAX: Final = 20_000
"""记住最近这么多笔的编号。快照只有几十笔，留得宽是为了容忍重发。"""


class TradeFeed:
    """一次 `trades()` 迭代的状态。去重键是 `(ts_ms, tid)`：官方文档说明 `tid` 单独不保证唯一。"""

    def __init__(self, symbol: str) -> None:
        self._symbol = symbol
        self._seen: OrderedDict[tuple[int, int], None] = OrderedDict()
        self._last_ms: int | None = None  # 最近一笔成交的时刻
        self._online_ms: int | None = None  # 第一次订阅成功的时刻
        self._offline = False
        self._after_reconnect = False
        self.emitted = 0
        self.duplicates = 0
        self.late = 0
        self.gaps = 0

    def on_online(self, at_ms: int) -> StreamGap | None:
        """订阅已生效。第一次上线没有缺口；之后每次都返回断线这段时间。"""
        if self._online_ms is None:
            self._online_ms = at_ms
            return None
        if not self._offline:
            return None
        self._offline = False
        self._after_reconnect = True
        from_ms = self._anchor_ms()
        gap = StreamGap(self._symbol, from_ms, max(from_ms, at_ms))
        self.gaps += 1
        _log.warning("hl_trades_gap", symbol=self._symbol, from_ms=gap.from_ms, to_ms=gap.to_ms)
        return gap

    def on_offline(self) -> None:
        """连接断开；从没上线过就谈不上缺口。"""
        self._offline = self._online_ms is not None

    def on_trades(self, trades: Sequence[HlTrade]) -> tuple[HlTrade, ...]:
        """一批（已升序的）成交 → 其中没产出过的。"""
        if not trades:
            return ()
        if self._after_reconnect:
            self._after_reconnect = False
            self._log_snapshot(trades)
        fresh = tuple(trade for trade in trades if self._remember(trade))
        self.duplicates += len(trades) - len(fresh)
        self.emitted += len(fresh)
        return fresh

    def _anchor_ms(self) -> int:
        """确定没漏的最后时刻：最近一笔成交；一笔都没有时是第一次上线的时刻。"""
        return self._last_ms if self._last_ms is not None else self._online_ms or 0

    def _log_snapshot(self, snapshot: Sequence[HlTrade]) -> None:
        overlap = sum((trade.ts_ms, trade.tid) in self._seen for trade in snapshot)
        last_ms, oldest_ms = self._anchor_ms(), snapshot[0].ts_ms
        _log.info(
            "hl_trades_resumed",
            symbol=self._symbol,
            bridged=overlap > 0 or oldest_ms < last_ms,
            snapshot=len(snapshot),
            overlap=overlap,
            last_ms=last_ms,
            oldest_ms=oldest_ms,
        )

    def _remember(self, trade: HlTrade) -> bool:
        key = (trade.ts_ms, trade.tid)
        if key in self._seen:
            return False
        self._seen[key] = None
        if len(self._seen) > _SEEN_MAX:
            self._seen.popitem(last=False)
        if self._last_ms is not None and trade.ts_ms < self._last_ms:
            self.late += 1
        self._last_ms = max(self._last_ms or 0, trade.ts_ms)
        return True
