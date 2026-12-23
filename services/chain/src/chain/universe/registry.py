"""地址登记表：内存为权威，附带到期索引与名义额排名（规格 5.2–5.4）。"""

from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right, insort
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Final

from chain.domain import HL_TIERS, HlAddress, HlLeaderRow, HlPositionCur, HlTier
from chain.rules import HlUniverseRules
from chain.universe.plan import assign_tiers, is_forced_hot

__all__ = ["Registry"]

_MS: Final = 1000
_ORDER: Final[dict[HlTier, int]] = {tier: i for i, tier in enumerate(HL_TIERS)}


class Registry:
    """一行一个地址；每次改动都换新的行对象。

    到期索引：每行按「上次轮询 + 层间隔」进堆，过时的堆条目取出时再核对丢弃，所以每一拍只碰
    到期的行，不用扫几万个冷层地址。
    """

    def __init__(self, rules: HlUniverseRules) -> None:
        self._rules = rules
        self._rows: dict[str, HlAddress] = {}
        self._positions: dict[str, HlPositionCur] = {}
        self._dirty: set[str] = set()
        self._heap: list[tuple[int, str]] = []
        self._ready: set[str] = set()
        self._ranked: list[float] = []

    # ------------------------------------------------------------ 读写
    def get(self, address: str) -> HlAddress | None:
        """登记行；不认识为 None。"""
        return self._rows.get(address)

    def position(self, address: str) -> HlPositionCur | None:
        """最近一次成功轮询的状态。"""
        return self._positions.get(address)

    def __contains__(self, address: object) -> bool:
        return address in self._rows

    def __iter__(self) -> Iterator[HlAddress]:
        return iter(self._rows.values())

    def __len__(self) -> int:
        return len(self._rows)

    def load(self, rows: Iterable[HlAddress], positions: Iterable[HlPositionCur]) -> None:
        """启动时从库里恢复；恢复的行不算改动。"""
        for row in rows:
            self.put(row)
        self._positions.update((cur.address, cur) for cur in positions)
        self._dirty.clear()

    def put(self, row: HlAddress) -> None:
        """写入 / 覆盖一行，并更新排名、到期索引与待落库标记。"""
        old = self._rows.get(row.address)
        if row == old:
            return
        self._rows[row.address] = row
        self._dirty.add(row.address)
        self._rerank(old, row)
        due_ms = self._due_ms(row)
        if due_ms is not None and (old is None or due_ms != self._due_ms(old)):
            heapq.heappush(self._heap, (due_ms, row.address))

    def put_position(self, cur: HlPositionCur) -> None:
        """记下最近一次成功轮询的状态。"""
        self._positions[cur.address] = cur

    def take_dirty(self) -> tuple[HlAddress, ...]:
        """取走改过、还没落库的行，按地址升序。"""
        rows = tuple(self._rows[address] for address in sorted(self._dirty))
        self._dirty.clear()
        return rows

    def mark_dirty(self, rows: Iterable[HlAddress]) -> None:
        """落库失败时放回去，下次再写（以届时的最新行为准）。"""
        self._dirty.update(row.address for row in rows)

    # ------------------------------------------------------------ 调度
    def due_rows(self, now_ms: int) -> tuple[HlAddress, ...]:
        """到了轮询时间的行，顺序不保证（`plan` 自己排）。

        从未轮询过的冷层地址不在这里：它们在普查队列里排队。
        """
        while self._heap and self._heap[0][0] <= now_ms:
            self._ready.add(heapq.heappop(self._heap)[1])
        stale = [a for a in self._ready if not self._is_due(self._rows[a], now_ms)]
        self._ready.difference_update(stale)
        return tuple(self._rows[address] for address in self._ready)

    def settle(self, row: HlAddress, admit_usd: float) -> HlAddress:
        """写入一行刚拿到名义额的地址，够格的立即升层（降层等定期重排），返回最终的行。"""
        self.put(row)
        tier = self._promoted_tier(row, admit_usd)
        if tier == row.tier:
            return row
        promoted = replace(row, tier=tier)
        self.put(promoted)
        return promoted

    def _promoted_tier(self, row: HlAddress, admit_usd: float) -> HlTier:
        if is_forced_hot(row):
            return "hot"
        notional = row.btc_ntl_usd or 0.0
        if notional < admit_usd:
            return row.tier
        tiers = self._rules.tiers
        ahead = len(self._ranked) - bisect_right(self._ranked, notional)
        target: HlTier = "hot"
        if ahead >= tiers.hot_n:
            target = "warm" if ahead < tiers.hot_n + tiers.warm_n else "tail"
        return target if _ORDER[target] < _ORDER[row.tier] else row.tier

    def retier(self, now_ms: int) -> tuple[tuple[HlAddress, HlAddress], ...]:
        """整表重排，返回 (旧行, 新行)。"""
        moved = assign_tiers(tuple(self._rows.values()), now_ms, self._rules)
        pairs = tuple((self._rows[row.address], row) for row in moved)
        for row in moved:
            self.put(row)
        return pairs

    def tier_counts(self) -> tuple[tuple[HlTier, int], ...]:
        """各层地址数，四层齐全。"""
        counts = dict.fromkeys(HL_TIERS, 0)
        for row in self._rows.values():
            counts[row.tier] += 1
        return tuple(counts.items())

    def merge_months(self, rows: Iterable[HlLeaderRow]) -> None:
        """用一份新的排行榜更新已知地址的近月表现；不在榜的清空。"""
        month_of = {row.address: row.month for row in rows}
        for known in tuple(self._rows.values()):
            month = month_of.get(known.address)
            self.put(
                replace(
                    known,
                    month_pnl_usd=None if month is None else month.pnl_usd,
                    month_roi_pct=None if month is None else month.roi_pct,
                    month_vlm_usd=None if month is None else month.vlm_usd,
                )
            )

    def add_new(self, rows: Iterable[HlAddress]) -> tuple[str, ...]:
        """登记还不认识的地址，已认识的原样保留；返回新登记的，保持给定顺序。"""
        fresh = [row for row in rows if row.address not in self._rows]
        for row in fresh:
            self.put(row)
        return tuple(dict.fromkeys(row.address for row in fresh))

    def sync_pinned(self, pinned: Iterable[str], now_ms: int) -> None:
        """让置顶标记与规则文件一致：新的登记为 `manual`、直接进热层；撤下的取消标记。"""
        wanted = frozenset(pinned)
        for address in sorted(wanted):
            row = self._rows.get(address) or HlAddress(address, "manual", now_ms, "hot")
            self.put(replace(row, pinned=True, tier="hot"))
        for row in [r for r in self._rows.values() if r.pinned and r.address not in wanted]:
            self.put(replace(row, pinned=False))

    # ------------------------------------------------------------ 内部
    def _due_ms(self, row: HlAddress) -> int | None:
        if row.last_polled_ms is None:
            return None if row.tier == "cold" else 0
        due_ms = row.last_polled_ms + round(self._rules.tiers.interval_s(row.tier) * _MS)
        return max(due_ms, row.suspended_until_ms or 0)

    def _is_due(self, row: HlAddress, now_ms: int) -> bool:
        due_ms = self._due_ms(row)
        return due_ms is not None and due_ms <= now_ms

    def _rerank(self, old: HlAddress | None, new: HlAddress) -> None:
        before = self._rank_value(old)
        after = self._rank_value(new)
        if before == after:
            return
        if before is not None:
            del self._ranked[bisect_left(self._ranked, before)]
        if after is not None:
            insort(self._ranked, after)

    def _rank_value(self, row: HlAddress | None) -> float | None:
        notional = None if row is None else row.btc_ntl_usd
        return notional if notional and notional >= self._rules.tiers.min_usd else None
