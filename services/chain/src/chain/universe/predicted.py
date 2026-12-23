"""被追踪地址的预测仓位：最近一次轮询 + 之后的成交（规格 5.6 的「成交流 + 缓存仓位」）。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Final

from chain.domain import HlTrade

__all__ = ["PredictedSizes"]

_REPLAY_MS: Final = 120_000
"""留多久的成交用来在轮询结果之上重放；远大于一次请求的耗时即可。"""


@dataclass(slots=True)
class _Track:
    """一个地址的预测状态。

    Attributes:
        base_ms: 最近一次轮询的服务端时刻。
        size: 当前预测仓位。
        before_poll: 最近一次轮询覆盖之前的预测值；晚到的成交（时刻不晚于 `base_ms`）接着它往下推。
            刚开始追踪、还没有更早的预测时为 None，此时从轮询结果倒推。
        recent: 近两分钟的 (时刻, 带符号数量)，新的轮询结果到了之后把更晚的重放一遍。
    """

    base_ms: int
    size: float
    before_poll: float | None = None
    last_trade_ms: int = 0
    recent: deque[tuple[int, float]] = field(default_factory=deque)

    def apply(self, ts_ms: int, delta: float) -> float:
        """并入一笔成交，返回成交之前的仓位。"""
        self.last_trade_ms = max(self.last_trade_ms, ts_ms)
        if ts_ms <= self.base_ms:
            # 轮询结果里已经算进去了，只是推送来得晚：当前预测值不变。
            if self.before_poll is None:
                return self.size - delta
            before, self.before_poll = self.before_poll, self.before_poll + delta
            return before
        self.recent.append((ts_ms, delta))
        while self.recent[0][0] < ts_ms - _REPLAY_MS:
            self.recent.popleft()
        before, self.size = self.size, self.size + delta
        return before

    def rebase(self, ts_ms: int, size: float) -> None:
        """用一次轮询结果校准；比它更晚的成交重新加上。"""
        self.before_poll = self.size
        self.recent = deque((ts, delta) for ts, delta in self.recent if ts > ts_ms)
        self.size = size + sum(delta for _, delta in self.recent)
        self.base_ms = ts_ms


class PredictedSizes:
    """只收被追踪（不在冷层、且轮询成功过）的地址。"""

    def __init__(self) -> None:
        self._tracks: dict[str, _Track] = {}

    def rebase(self, address: str, ts_ms: int, size: float) -> None:
        """一次轮询的结果；第一次见到的地址从这里开始追踪。"""
        track = self._tracks.get(address)
        if track is None:
            self._tracks[address] = _Track(ts_ms, size)
        else:
            track.rebase(ts_ms, size)

    def drop(self, address: str) -> None:
        """不再追踪。"""
        self._tracks.pop(address, None)

    def apply(self, trade: HlTrade) -> dict[str, float]:
        """并入一笔成交，返回其中被追踪的一方或双方在**成交之前**的带符号仓位（买方在前）。

        买卖双方是同一地址时仓位不变。
        """
        if trade.buyer == trade.seller:
            track = self._tracks.get(trade.buyer)
            return {} if track is None else {trade.buyer: track.size}
        out: dict[str, float] = {}
        for address, delta in ((trade.buyer, trade.size_base), (trade.seller, -trade.size_base)):
            track = self._tracks.get(address)
            if track is not None:
                out[address] = track.apply(trade.ts_ms, delta)
        return out

    def is_settled(self, address: str) -> bool:
        """最近一次轮询是否已经不早于该地址的最后一笔成交（不必再为它重拉）。"""
        track = self._tracks.get(address)
        return track is not None and track.base_ms >= track.last_trade_ms

    def __contains__(self, address: object) -> bool:
        return address in self._tracks

    def __len__(self) -> int:
        return len(self._tracks)
