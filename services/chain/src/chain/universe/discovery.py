"""成交流上的两个有界内存结构：发现新地址、成交触发的去抖（规格 5.2 / 5.1）。"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Container
from dataclasses import dataclass, field
from typing import Final

from chain.domain import HlTrade
from chain.rules.hl_universe import EventRules, ProbeRules

__all__ = ["EventDebouncer", "TradeDiscovery"]

_MINUTE_MS: Final = 60_000


@dataclass(slots=True)
class _Seen:
    """一个未知地址在滚动窗口内的成交；报过之后不再累计。"""

    trades: deque[tuple[int, float]] = field(default_factory=deque)
    total_usd: float = 0.0
    reported: bool = False

    def add(self, ts_ms: int, usd: float, window_ms: int) -> float:
        self.trades.append((ts_ms, usd))
        self.total_usd += usd
        while self.trades[0][0] <= ts_ms - window_ms:
            self.total_usd -= self.trades.popleft()[1]
        return self.total_usd


class TradeDiscovery:
    """未知地址的滚动累计成交额。只放内存（有界 LRU），不落库。"""

    def __init__(self, rules: ProbeRules) -> None:
        self._rules = rules
        self._window_ms = rules.window_min * _MINUTE_MS
        self._seen: OrderedDict[str, _Seen] = OrderedDict()

    def observe(self, trade: HlTrade, known: Container[str]) -> tuple[str, ...]:
        """喂一笔成交，返回**这一笔之后刚达到门槛**的未知地址（0–2 个，买方在前）。

        单笔 ≥ `single_usd` 或近 `window_min` 分钟累计 ≥ `cum_usd` 即达到；同一地址只返回一次。

        Args:
            known: 已在登记表里的地址，直接跳过。
        """
        usd = trade.price * trade.size_base
        parties = dict.fromkeys((trade.buyer, trade.seller))
        return tuple(
            address
            for address in parties
            if address not in known and self._reaches(address, trade.ts_ms, usd)
        )

    def forget(self, address: str) -> None:
        """忘掉一个地址，之后重新累计。探测有了结果（或失败）之后调用，否则它不会再被报出来。"""
        self._seen.pop(address, None)

    def __len__(self) -> int:
        """正在记着多少个地址；不超过 `lru_max`。"""
        return len(self._seen)

    def _reaches(self, address: str, ts_ms: int, usd: float) -> bool:
        seen = self._seen.setdefault(address, _Seen())
        self._seen.move_to_end(address)
        if len(self._seen) > self._rules.lru_max:
            self._seen.popitem(last=False)
        if seen.reported:
            return False
        total = seen.add(ts_ms, usd, self._window_ms)
        if usd < self._rules.single_usd and total < self._rules.cum_usd:
            return False
        seen.reported = True
        seen.trades.clear()
        return True


class EventDebouncer:
    """成交触发的刷新：同一地址在 `debounce_s` 秒内的多次成交只触发一次。"""

    def __init__(self, rules: EventRules) -> None:
        self._delay_ms = round(rules.debounce_s * 1000)
        self._max_per_min = rules.max_per_min
        self._first_ms: dict[str, int] = {}
        self._fired: deque[int] = deque()

    def touch(self, address: str, now_ms: int) -> None:
        """记下一次成交；从**第一次**成交起计时，期间再有成交不延后（避免一直不触发）。"""
        self._first_ms.setdefault(address, now_ms)

    def pop_due(self, now_ms: int) -> tuple[tuple[str, ...], int]:
        """`(到期的地址, 因超过每分钟上限丢弃的个数)`；到期的按触发先后排列并移出队列。"""
        due: list[str] = []
        for address, first_ms in self._first_ms.items():  # 插入顺序即触发先后
            if first_ms + self._delay_ms > now_ms:
                break
            due.append(address)
        for address in due:
            del self._first_ms[address]
        while self._fired and self._fired[0] <= now_ms - _MINUTE_MS:
            self._fired.popleft()
        room = max(0, self._max_per_min - len(self._fired))
        fired = due[:room]
        self._fired.extend([now_ms] * len(fired))
        return tuple(fired), len(due) - len(fired)
